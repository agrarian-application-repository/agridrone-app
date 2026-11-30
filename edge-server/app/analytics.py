"""Edge processing: validation, anomaly detection, agronomic alerts and irrigation advice.

Pure functions first (unit-tested); `store_readings` applies them while a batch
from the field is ingested, so results are ready the moment data arrives.
"""
import math
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from statistics import mean, median, pstdev

from app import db
from app.models import Alert, Sensor, SensorReading, notify, utcnow

FIELDS = ('temperature', 'humidity', 'pressure')
# BME280 noise floor: a 3-sigma test on a flat baseline would otherwise flag sensor noise
MIN_STD = {'temperature': 0.5, 'humidity': 2.0, 'pressure': 0.5}   # floor of the 3-sigma step test (sensor resolution, gusts)
ANOMALY_WINDOW_MIN = 60   # older than this, the last good reading is no reference: a lasting change is real
SYNCED_AFTER = 1704067200  # node timestamps before 2024 come from an unsynced clock
# single-cell LiPo open-circuit voltage -> state of charge
LIPO_MV = [(3300, 0), (3600, 10), (3700, 30), (3800, 55), (3900, 72), (4000, 84), (4100, 93), (4200, 100)]


def limits(cfg):
    """Plausibility filter (M6): readings outside are 'invalid' and excluded from analytics."""
    return {'temperature': (cfg['VALID_TEMP_MIN'], cfg['VALID_TEMP_MAX']), 'humidity': (0.0, 100.0),
            'pressure': (cfg['VALID_PRES_MIN'], cfg['VALID_PRES_MAX'])}


def assess(values, prev, history, cfg):
    """Quality of one reading -> (quality, flags).

    values: {field: value}; prev: previous good reading {field: value, 'dt_min': minutes} or None;
    history: {field: [good values from the last 24 h, oldest first]} for the 3-sigma test (M8).

    The 3-sigma test looks at the change since the last good reading against the node's own changes over the last
    24 h, not at the level: weather fronts, heat waves and humid nights move the level for hours, which a level test
    on a 24 h window flags as anomalies, while a faulty reading jumps away from its neighbours.
    """
    lim = limits(cfg)
    # largest plausible change in 30 min; humidity is relaxed for dew burn-off (M7)
    max_step = {'temperature': cfg['SPIKE_TEMP_C'], 'humidity': cfg['SPIKE_HUM_PCT'], 'pressure': cfg['SPIKE_PRES_HPA']}
    flags = []
    for f in FIELDS:
        v = values.get(f)
        if v is None:
            flags.append('missing:' + f)
            continue
        lo, hi = lim[f]
        if not lo <= v <= hi:
            flags.append('range:' + f)
            continue
        if prev and prev.get(f) is not None and prev['dt_min'] <= 30 and abs(v - prev[f]) > max_step[f]:
            flags.append('spike:' + f)
        hist = history.get(f) or []
        if (prev and prev.get(f) is not None and prev['dt_min'] <= ANOMALY_WINDOW_MIN
                and len(hist) >= cfg['SIGMA_MIN_SAMPLES']
                and abs(v - prev[f]) > 3 * max(pstdev([b - a for a, b in pairwise(hist)]), MIN_STD[f])):
            flags.append('anomaly:' + f)
    if any(x.startswith(('missing', 'range')) for x in flags):
        return 'invalid', flags
    return ('suspect' if flags else 'good'), flags


def battery_percent(mv):
    if not mv or mv < 2500:
        return None  # not measured on this node
    for (v0, p0), (v1, p1) in pairwise(LIPO_MV):
        if mv <= v1:
            return max(0, round(p0 + (p1 - p0) * (mv - v0) / (v1 - v0)))
    return 100


def vpd_kpa(t, rh):
    """Vapour pressure deficit (FAO-56 eq. 11)."""
    return 0.6108 * math.exp(17.27 * t / (t + 237.3)) * (1 - rh / 100)


def extraterrestrial_radiation(lat, doy):
    """Ra in MJ m-2 day-1 (FAO-56 eq. 21)."""
    phi = math.radians(lat)
    dr = 1 + 0.033 * math.cos(2 * math.pi * doy / 365)
    decl = 0.409 * math.sin(2 * math.pi * doy / 365 - 1.39)
    ws = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(decl))))
    return 24 * 60 / math.pi * 0.0820 * dr * (
        ws * math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.sin(ws))


def et0_hargreaves(tmin, tmax, lat, doy):
    """Reference evapotranspiration in mm/day from air temperature only (FAO-56 eq. 52)."""
    return max(0.0, 0.0023 * ((tmin + tmax) / 2 + 17.8) * math.sqrt(max(0.0, tmax - tmin))
               * 0.408 * extraterrestrial_radiation(lat, doy))


def agronomic_alerts(cur, recent, cfg):
    """Conditions needing intervention -> [(kind, severity, message, value, recommendation)].

    cur: {field: value}; recent: earlier good readings of the same node, oldest first,
    each {field: value, 'age_h': hours before cur}.
    """
    t, h, p = cur.get('temperature'), cur.get('humidity'), cur.get('pressure')
    out = []
    if t is not None:
        if t <= cfg['FROST_CRITICAL_C']:
            out.append(('frost', 'critical', 'Frost: %.1f °C' % t, t,
                        'Protect frost-sensitive crops now (covers, frost-protection irrigation).'))
        elif t <= cfg['FROST_WARNING_C']:
            out.append(('frost', 'warning', 'Frost risk: %.1f °C' % t, t, 'Prepare frost protection for tonight.'))
        if t >= cfg['HEAT_C']:
            out.append(('heat', 'warning', 'Heat stress: %.1f °C' % t, t,
                        'Irrigate early in the morning and avoid spraying in the heat of the day.'))
    if t is not None and h is not None:
        def humid(rh, temp):
            return rh >= cfg['DISEASE_RH_PCT'] and cfg['DISEASE_TEMP_MIN_C'] <= temp <= cfg['DISEASE_TEMP_MAX_C']
        wet = [r for r in recent[-2:] if humid(r.get('humidity') or 0, r.get('temperature') or -99)]
        if humid(h, t) and len(wet) == 2:
            out.append(('disease', 'warning', 'Fungal disease risk: RH ≥ %.0f %% at %.0f °C for 3 readings'
                        % (cfg['DISEASE_RH_PCT'], t), h,
                        'Inspect leaves for mildew/blight; plan preventive treatment per local advice.'))
        vpd = vpd_kpa(t, h)
        if vpd >= cfg['VPD_ALERT_KPA']:
            out.append(('vpd', 'warning', 'High evaporative demand: VPD %.1f kPa' % vpd, round(vpd, 2),
                        'Crop water stress likely; check soil moisture and irrigate.'))
    if p is not None:
        past = [r for r in recent if 2.5 <= r['age_h'] <= 3.5 and r.get('pressure') is not None]
        if past and past[0]['pressure'] - p >= cfg['STORM_DROP_HPA']:
            drop = past[0]['pressure'] - p
            out.append(('storm', 'warning', 'Pressure fell %.1f hPa in 3 h' % drop, round(drop, 1),
                        'Unsettled weather likely: postpone spraying, secure equipment.'))
    return out


def drift(own, others, threshold):
    """Spatial consistency: a node whose recent mean is far from the field median is drifting."""
    if len(others) < 2:
        return None
    dev = own - median(others)
    return dev if abs(dev) >= threshold else None


# ── database glue ──────────────────────────────────────────────
ALERT_TITLES = {'frost': 'Frost', 'heat': 'Heat stress', 'disease': 'Disease risk', 'vpd': 'Water stress',
                'storm': 'Weather change', 'anomaly': 'Anomalous reading', 'drift': 'Sensor drift',
                'battery': 'Low battery', 'sensor_fault': 'Sensor fault', 'no_response': 'Node not responding'}
LEVELS = {'critical': 'error', 'warning': 'warning', 'info': 'info'}


def raise_alert(user_id, sensor, kind, severity, message, value, recommendation, cooldown_h, at=None):
    """Create an alert + notification unless the same one fired within cooldown_h before `at`.

    `at` is when the condition was observed (a reading's time): a backlog the drone collects days later carries
    its own times, so its alerts are dated and de-duplicated by them. Default: now.
    """
    at = at or utcnow()
    if Alert.query.filter(Alert.user_id == user_id, Alert.sensor_id == (sensor.id if sensor else None),
                          Alert.kind == kind, Alert.created_at > at - timedelta(hours=cooldown_h),
                          Alert.created_at <= at).first():
        return None
    alert = Alert(user_id=user_id, sensor_id=sensor.id if sensor else None, kind=kind, severity=severity,
                  message=message, value=value, recommendation=recommendation, created_at=at)
    db.session.add(alert)
    name = sensor.name if sensor else 'Field'
    notify(user_id, '%s: %s' % (ALERT_TITLES.get(kind, kind), name),
           message + ('. ' + recommendation if recommendation else ''),
           LEVELS.get(severity, 'info'), 'analytics', 'alert:%s' % kind)
    return alert


def _good(sensor_id, since):
    return (SensorReading.query.filter(SensorReading.sensor_id == sensor_id, SensorReading.recorded_at >= since,
                                       SensorReading.quality != 'invalid')
            .order_by(SensorReading.recorded_at).all())


def store_readings(sensor, uav_id, recs, collected_at, cfg):
    """Validate, flag and store [[ts, temp, hum, pres], ...] from one node; raise alerts.

    Returns (stored, skipped_duplicates, alerts_raised).
    """
    cooldown = cfg['ALERT_COOLDOWN_H']
    rows = []
    for ts, t, h, p in sorted(recs, key=lambda r: r[0] or 0):
        sampled = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) if (ts or 0) >= SYNCED_AFTER else None
        if sampled and SensorReading.query.filter_by(sensor_id=sensor.id, sampled_at=sampled).first():
            continue  # node re-sent a batch whose ACK was lost
        rows.append((sampled or collected_at, sampled, {'temperature': t, 'humidity': h, 'pressure': p}))
    if not rows:
        return 0, len(recs), 0
    window_start = min(r[0] for r in rows) - timedelta(hours=24)
    history = _good(sensor.id, window_start)
    alerts = 0
    for recorded, sampled, values in rows:
        past = [r for r in history if recorded - timedelta(hours=24) <= r.recorded_at < recorded]
        # step test against the last good reading: the reading after a spike must not look like a spike itself
        prev = next((r for r in reversed(past) if r.quality == 'good'), None)
        prev_d = ({f: getattr(prev, f) for f in FIELDS} | {'dt_min': (recorded - prev.recorded_at).total_seconds() / 60}
                  if prev else None)
        hist = {f: [getattr(r, f) for r in past if getattr(r, f) is not None and r.quality == 'good'] for f in FIELDS}
        quality, flags = assess(values, prev_d, hist, cfg)
        reading = SensorReading(sensor_id=sensor.id, uav_id=uav_id, quality=quality, flags=','.join(flags) or None,
                                recorded_at=recorded, sampled_at=sampled, collected_at=collected_at, **values)
        db.session.add(reading)
        if quality != 'invalid':
            history.append(reading)
        if all(values[f] is None for f in FIELDS):
            alerts += bool(raise_alert(sensor.user_id, sensor, 'sensor_fault', 'critical', 'BME280 not responding', None,
                                       'Check the I2C wiring (SDA D/4, SCL C/5) and the sensor', cooldown, recorded))
        elif any(f.startswith('anomaly') for f in flags):
            alerts += bool(raise_alert(sensor.user_id, sensor, 'anomaly', 'info',
                                       'Reading outside the 24 h baseline (3σ): ' + ', '.join(flags), None, None, cooldown,
                                       recorded))
        if quality == 'good':
            recent = [{f: getattr(r, f) for f in FIELDS} | {'age_h': (recorded - r.recorded_at).total_seconds() / 3600}
                      for r in past if r.quality == 'good' and recorded - r.recorded_at <= timedelta(hours=6)]
            for kind, severity, message, value, rec in agronomic_alerts(values, recent, cfg):
                alerts += bool(raise_alert(sensor.user_id, sensor, kind, severity, message, value, rec, cooldown, recorded))
    return len(rows), len(recs) - len(rows), alerts


def check_drift(user_id, cfg):
    """Flag nodes whose recent mean temperature departs from the rest of the field."""
    since = utcnow() - timedelta(hours=cfg['DRIFT_WINDOW_H'])
    means = dict(db.session.query(SensorReading.sensor_id, db.func.avg(SensorReading.temperature))
                 .join(Sensor).filter(Sensor.user_id == user_id, SensorReading.recorded_at >= since,
                                      SensorReading.quality == 'good')
                 .group_by(SensorReading.sensor_id).all())
    raised = 0
    for sid, own in means.items():
        dev = drift(own, [m for s, m in means.items() if s != sid], cfg['DRIFT_C'])
        if dev is not None:
            sensor = db.session.get(Sensor, sid)
            raised += bool(raise_alert(user_id, sensor, 'drift', 'warning',
                                       '%s reads %+.1f °C away from the field median' % (sensor.name, dev), round(dev, 1),
                                       'Check the node placement (direct sun, enclosure) or its calibration.',
                                       cfg['DRIFT_COOLDOWN_H']))
    return raised


def irrigation_advisory(user_id, cfg):
    """Daily ETc from the field's air temperatures (Hargreaves) plus the current VPD."""
    kc = cfg['CROP_KC']
    since = utcnow() - timedelta(hours=24)
    rows = (db.session.query(SensorReading.temperature, SensorReading.humidity, Sensor.latitude)
            .join(Sensor).filter(Sensor.user_id == user_id, SensorReading.recorded_at >= since,
                                 SensorReading.quality == 'good', SensorReading.temperature.isnot(None)).all())
    if len(rows) < 3:
        return None
    temps = [r[0] for r in rows]
    hums = [r[1] for r in rows if r[1] is not None]
    lat = mean(r[2] for r in rows)
    tmin, tmax = min(temps), max(temps)
    et0 = et0_hargreaves(tmin, tmax, lat, utcnow().timetuple().tm_yday)
    etc = kc * et0
    vpd = vpd_kpa(mean(temps), mean(hums)) if hums else None
    if etc >= cfg['IRRIGATION_HIGH_MM'] or (vpd or 0) >= cfg['VPD_ALERT_KPA']:
        advice = 'High crop water demand: apply about %.1f mm within 24 h (early morning).' % etc
    elif etc >= cfg['IRRIGATION_MODERATE_MM']:
        advice = 'Moderate demand: replace about %.1f mm/day of evapotranspiration.' % etc
    else:
        advice = 'Low demand: irrigation can be postponed.'
    return {'et0_mm_day': round(et0, 2), 'etc_mm_day': round(etc, 2), 'kc': kc, 'tmin': round(tmin, 1),
            'tmax': round(tmax, 1), 'vpd_kpa': round(vpd, 2) if vpd is not None else None,
            'samples': len(rows), 'advice': advice, 'method': 'FAO-56 Hargreaves (air temperature only)'}
