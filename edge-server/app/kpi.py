"""Operational KPIs (proposal §5.4 / M1 report §4) computed from what the system records.

Reported by `flask --app run.py kpi` and GET /api/v1/edge/kpi. The application response time is measured from the
client side, so it is not computed here.
"""
from datetime import timedelta
from itertools import pairwise
from statistics import mean, median

from app import db
from app.missions import PREFLIGHT_REFUSED
from app.models import (
    Alert,
    ComponentStatus,
    Feedback,
    FlightLog,
    Heartbeat,
    Mission,
    Sensor,
    SensorReading,
    UplinkBatch,
    WakeSession,
    utcnow,
)

LATE_PACKET_S = 30   # a DATA packet can reach the Pi 5 shortly after its session ended (the bridge still forwards it)


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def p95(values):
    if not values:
        return None
    vals = sorted(values)
    return vals[min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))]


def kpi(key, name, target, value, unit, met, detail='', samples=None):
    status = 'no_data' if value is None else ('met' if met(value) else 'not_met')
    return {'key': key, 'name': name, 'target': target, 'value': value, 'unit': unit, 'status': status,
            'detail': detail, 'samples': samples}


def node_current_ma(cfg, sessions_per_day, session_s, packets_per_day, samples_per_day):
    """Average current of a ground node: sleep + RX duty cycle + awake time + transmissions (power budget in .env)."""
    awake_s = sessions_per_day * session_s + samples_per_day * cfg['NODE_SAMPLE_S']
    return (cfg['NODE_SLEEP_MA'] + cfg['NODE_RX_MA'] * cfg['NODE_RX_DUTY']
            + (cfg['NODE_ACTIVE_MA'] * awake_s + cfg['NODE_TX_MA'] * packets_per_day * cfg['NODE_TX_S']) / 86400)


def battery_projection(cfg, since, own):
    """Projected battery life (months) per node: the power budget (.env) with the node's measured sampling interval
    and wake-session length, and NODE_VISITS_PER_DAY drone visits (the operating plan)."""
    out = []
    for sensor in own(Sensor.query, Sensor.user_id).all():
        sessions = WakeSession.query.filter(WakeSession.sensor_id == sensor.id, WakeSession.finished_at >= since,
                                            WakeSession.started_at.isnot(None), WakeSession.status == 'ok').all()
        stamps = [r[0] for r in db.session.query(SensorReading.sampled_at).filter(
            SensorReading.sensor_id == sensor.id, SensorReading.sampled_at >= since).order_by(SensorReading.sampled_at)]
        gaps = [(b - a).total_seconds() for a, b in pairwise(stamps) if b > a]
        if not sessions or not gaps:
            continue
        session_s = mean((s.finished_at - s.started_at).total_seconds() for s in sessions)
        packets = mean(1 + (s.records or 0) // 20 for s in sessions)   # 20 records per DATA packet
        visits = cfg['NODE_VISITS_PER_DAY']
        ma = node_current_ma(cfg, visits, session_s, visits * packets, 86400 / median(gaps))
        out.append({'sensor': sensor.name, 'avg_current_ma': round(ma, 3), 'sample_interval_s': round(median(gaps)),
                    'months': round(cfg['NODE_BATTERY_MAH'] / ma / 730, 1), 'mah_for_10_months': round(ma * 730 * 10)})
    return out


def compute(cfg, user_id=None, days=30):
    since = utcnow() - timedelta(days=days)
    own = (lambda q, col: q.filter(col == user_id)) if user_id else (lambda q, col: q)
    out = []

    # 1-2. sensor activation & data transfer (WakeSession = one drone visit to one node)
    sessions = own(WakeSession.query.join(Sensor, isouter=True), Sensor.user_id).filter(
        WakeSession.finished_at >= since).all()
    answered = [s for s in sessions if s.status in ('ok', 'partial')]
    complete = [s for s in answered if s.status == 'ok']
    out.append(kpi('sensor_activation', 'Sensor data collection success (activations)', '> 95 %',
                   pct(len(answered), len(sessions)), '%', lambda v: v > 95,
                   '%d of %d wake sessions answered' % (len(answered), len(sessions)), len(sessions)))
    out.append(kpi('sensor_transfer', 'Sensor data transfer success', '> 95 %', pct(len(complete), len(answered)), '%',
                   lambda v: v > 95, '%d of %d answered sessions delivered the full backlog' % (len(complete), len(answered)),
                   len(answered)))

    # 3. UAV flight reliability: flights finished without manual intervention. A take-off the pre-flight checks
    #    refused (no GPS, too little battery for the route) is the safety check working, not a flight.
    missions = own(Mission.query, Mission.user_id).filter(Mission.start_time >= since,
                                                         Mission.status.in_(('completed', 'failed', 'aborted'))).all()
    flights = [m for m in missions if not (m.failure_reason or '').startswith(PREFLIGHT_REFUSED)]
    clean = [m for m in flights if m.status == 'completed' and not m.interventions]
    out.append(kpi('uav_reliability', 'UAV flight reliability', '> 90 %', pct(len(clean), len(flights)), '%',
                   lambda v: v > 90, '%d of %d flights completed without intervention; %d take-offs refused by the '
                   'pre-flight checks' % (len(clean), len(flights), len(missions) - len(flights)), len(flights)))

    # 4. satellite transmission: delivered uplink batches vs sequence numbers used
    sent = received = 0
    for _mw, _epoch, lo, hi, n in db.session.query(
            UplinkBatch.middleware, UplinkBatch.epoch, db.func.min(UplinkBatch.seq), db.func.max(UplinkBatch.seq),
            db.func.count(db.distinct(UplinkBatch.seq))).filter(UplinkBatch.received_at >= since).group_by(
            UplinkBatch.middleware, UplinkBatch.epoch):
        sent += hi - lo + 1
        received += n
    out.append(kpi('satellite_delivery', 'Satellite transmission success', '> 80 %', pct(received, sent), '%',
                   lambda v: v > 80, '%d of %d batch transmissions arrived (first-attempt delivery)' % (received, sent), sent))

    # 5. system uptime: minutes the base station reached the edge, since it first appeared
    rows = db.session.query(Heartbeat.component, db.func.count(), db.func.min(Heartbeat.minute)).filter(
        Heartbeat.minute >= since, Heartbeat.component.like('middleware:%')).group_by(Heartbeat.component).all()
    ups = []
    for _comp, minutes, first in rows:
        span = max(1, int((utcnow() - first).total_seconds() // 60))
        ups.append(min(100.0, round(100.0 * minutes / span, 2)))
    out.append(kpi('uptime', 'System uptime (middleware <-> edge)', '> 99.5 %', min(ups) if ups else None, '%',
                   lambda v: v > 99.5, ', '.join('%s %.2f %%' % (c, u) for (c, _, _), u in zip(rows, ups, strict=True)), len(ups)))

    # 6. sensor battery life: power budget (.env) x each node's measured activity
    nodes = battery_projection(cfg, since, own)
    worst = min(nodes, key=lambda n: n['months']) if nodes else None
    out.append(kpi('battery_life', 'Sensor battery life (projected)', '> 10 months', worst['months'] if worst else None,
                   'months', lambda v: v > 10,
                   '%d mAh pack, worst node %s draws %.2f mA on average (%d mAh needed for 10 months)' % (
                       cfg['NODE_BATTERY_MAH'], worst['sensor'], worst['avg_current_ma'], worst['mah_for_10_months'])
                   if worst else 'needs wake sessions and samples with node timestamps', len(nodes)))

    # 7. coverage per mission
    flown = [m for m in missions if m.status == 'completed']
    cov = [m.coverage_area_ha for m in flown if m.coverage_area_ha]
    out.append(kpi('coverage', 'UAV coverage area per mission', '> 5 ha', round(sum(cov) / len(cov), 2) if cov else None,
                   'ha', lambda v: v > 5, 'mean of %d completed missions' % len(cov), len(cov)))

    # 8. latency field collection -> available on the edge, for the readings a drone collected in a LoRa wake session
    #    (readings loaded into the data storage by other means have no session and were never on the field link)
    in_session = db.session.query(WakeSession.id).filter(
        WakeSession.sensor_id == SensorReading.sensor_id, WakeSession.started_at <= SensorReading.collected_at,
        WakeSession.finished_at >= SensorReading.collected_at - timedelta(seconds=LATE_PACKET_S)).exists()
    lat = [(i - c).total_seconds() / 60 for c, i in own(
        db.session.query(SensorReading.collected_at, SensorReading.ingested_at).join(Sensor), Sensor.user_id).filter(
        SensorReading.ingested_at >= since, SensorReading.collected_at.isnot(None), in_session).all()]
    out.append(kpi('latency', 'Data transmission latency (p95)', '< 30 min', round(p95(lat), 2) if lat else None, 'min',
                   lambda v: v < 30, 'median %.2f min over %d readings' % (median(lat), len(lat)) if lat else '', len(lat)))

    # 9. edge processing time per batch
    proc = [r[0] for r in db.session.query(UplinkBatch.processing_ms).filter(
        UplinkBatch.received_at >= since, UplinkBatch.processing_ms.isnot(None)).all()]
    out.append(kpi('edge_processing', 'Edge processing time per batch (p95)', '< 5 min',
                   round(p95(proc) / 1000, 3) if proc else None, 's', lambda v: v < 300,
                   'validation + anomaly detection + alerts, %d batches' % len(proc), len(proc)))

    # 11. data visualisation clarity (user ratings)
    ratings = [r[0] for r in db.session.query(Feedback.rating).filter(Feedback.created_at >= since).all()]
    out.append(kpi('visualization', 'Data visualisation clarity (user rating)', '> 4.3 / 5',
                   round(sum(ratings) / len(ratings), 2) if ratings else None, '/5', lambda v: v > 4.3,
                   '%d ratings' % len(ratings), len(ratings)))

    # 12. alert accuracy: the alerts users reviewed in the period (Confirm / False alarm), whenever they were raised
    judged = own(Alert.query, Alert.user_id).filter(Alert.feedback.isnot(None), Alert.feedback_at >= since).all()
    valid = sum(a.feedback == 'valid' for a in judged)
    out.append(kpi('alert_accuracy', 'Alert accuracy', '> 90 %', pct(valid, len(judged)), '%', lambda v: v > 90,
                   '%d of %d alerts reviewed in the period confirmed' % (valid, len(judged)), len(judged)))

    # extra: mission scenario criteria and satellite payload compression
    logs = FlightLog.query.filter(FlightLog.mission_id.in_([m.id for m in flown])).all() if flown else []
    wp = [(m.sensors_ok or 0, m.sensors_targeted or 0) for m in flown if m.sensors_targeted]
    out.append(kpi('waypoint_coverage', 'Planned sensors collected per mission', '>= 95 %',
                   pct(sum(a for a, _ in wp), sum(b for _, b in wp)), '%', lambda v: v >= 95,
                   'scenario 2 criterion', len(wp)))
    ends = [f.battery_end for f in logs if f.battery_end is not None]
    out.append(kpi('battery_return', 'Lowest UAV battery at landing', '>= 15 %', min(ends) if ends else None, '%',
                   lambda v: v >= 15, 'scenario 2 criterion over %d flights' % len(ends), len(ends)))
    comp = [s.to_dict()['status'].get('compression') for s in ComponentStatus.query.filter(
        ComponentStatus.component.like('middleware:%')).all()]
    comp = [c for c in comp if c is not None]
    out.append(kpi('compression', 'Satellite payload compression', '> 60 %', round(100 * comp[0], 1) if comp else None,
                   '%', lambda v: v > 60, 'msgpack + zlib vs JSON, reported by the middleware', len(comp)))
    for key, name, target in (('irrigation', 'Irrigation efficiency', '> 15 % water saved'),
                              ('yield', 'Yield improvement', '> 10 %')):
        out.append({'key': key, 'name': name, 'target': target, 'value': None, 'unit': '', 'status': 'field_trial',
                    'detail': 'measured in the M10 field trial against control plots', 'samples': None})
    return out

