"""Analytics page: the sensor-data explorer (period, sensor and quality filters; charts, per-sensor summary,
readings table, CSV), flight telemetry, alerts, irrigation advice and ratings."""
import csv
import io
from datetime import datetime, timedelta, timezone

from flask import Response, abort, request
from flask_login import current_user

from app import db
from app.analytics import ALERT_TITLES, irrigation_advisory
from app.api import body, bp, cfg, limit, ok, owned
from app.models import (
    UAV,
    Alert,
    Feedback,
    FlightLog,
    Sensor,
    SensorReading,
    TelemetryRecord,
    iso,
    utcnow,
)
from app.schemas import AlertFeedback, AlertsFeedback, AlertsReopen, Rating

def hours_arg(default, maximum):
    return max(1, min(request.args.get('hours', default, type=int), maximum))


@bp.get('/analytics/telemetry-series')
def analytics_telemetry():
    q = TelemetryRecord.query
    flight_log_id = request.args.get('flight_log_id', type=int)
    if flight_log_id:
        fl = db.get_or_404(FlightLog, flight_log_id)
        owned(UAV, fl.uav_id)
        q = q.filter(TelemetryRecord.uav_id == fl.uav_id, TelemetryRecord.recorded_at >= fl.start_time)
        if fl.end_time:
            q = q.filter(TelemetryRecord.recorded_at <= fl.end_time)
        rows = q.order_by(TelemetryRecord.recorded_at).all()
    else:
        uav = owned(UAV, request.args.get('uav_id', type=int))
        # flights that ended in a failure are flagged 'interrupted' and left out of live views
        rows = q.filter(TelemetryRecord.uav_id == uav.id, TelemetryRecord.status != 'interrupted',
                        TelemetryRecord.recorded_at >= utcnow() - timedelta(hours=hours_arg(2, 168))) \
            .order_by(TelemetryRecord.recorded_at.desc()).limit(500).all()[::-1]
    return ok(series=[{'ts': r.to_dict()['recorded_at'], 'altitude': r.altitude, 'battery_level': r.battery_level,
                       'groundspeed': r.groundspeed, 'mode': r.mode, 'armed': r.armed} for r in rows])


@bp.get('/analytics/flights')
def analytics_flights():
    rows = FlightLog.query.join(UAV).filter(UAV.user_id == current_user.id).order_by(FlightLog.start_time.desc()) \
        .limit(limit(50, 200)).all()
    return ok(flights=[f.to_dict() | {'uav_name': f.uav.name, 'mission_name': f.mission.name if f.mission else 'Manual flight'}
                       for f in rows])


QUALITIES = {'valid': ('good', 'suspect'), 'good': ('good',), 'all': None}   # quality filter -> stored qualities
FIELDS = ('temperature', 'humidity', 'pressure')
MAX_POINTS = 800   # chart points per sensor; a longer selection is averaged into the smallest bucket that fits
BUCKETS = (1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400)   # seconds (the nodes sample every 15 min)


def ts_arg(name):
    """An ISO-8601 time argument (with or without a UTC offset) as naive UTC, or None."""
    value = request.args.get(name)
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        abort(400, description='%s: not an ISO-8601 time' % name)
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def filtered(q, quality='valid'):
    """The selection every sensor-data view shares: from/to (or hours back from now), sensor_id, quality
    (valid = good + suspect, good, all), flagged=1 and flight_log_id (readings collected during that flight)."""
    q = q.join(Sensor, Sensor.id == SensorReading.sensor_id).filter(Sensor.user_id == current_user.id)
    flight_log_id = request.args.get('flight_log_id', type=int)
    if flight_log_id:
        fl = db.get_or_404(FlightLog, flight_log_id)
        owned(UAV, fl.uav_id)
        q = q.filter(SensorReading.collected_at >= fl.start_time)
        if fl.end_time:
            q = q.filter(SensorReading.collected_at <= fl.end_time)
    start, end = ts_arg('from'), ts_arg('to')
    hours = request.args.get('hours', type=int)
    if hours and not start:
        start = utcnow() - timedelta(hours=max(1, hours))
    if start:
        q = q.filter(SensorReading.recorded_at >= start)
    if end:
        q = q.filter(SensorReading.recorded_at < end)
    sensor_id = request.args.get('sensor_id', type=int)
    if sensor_id:
        q = q.filter(SensorReading.sensor_id == sensor_id)
    quality = request.args.get('quality', quality)
    if quality not in QUALITIES:
        abort(400, description='quality: one of %s' % ', '.join(QUALITIES))
    if QUALITIES[quality]:
        q = q.filter(SensorReading.quality.in_(QUALITIES[quality]))
    if request.args.get('flagged') in ('1', 'true'):
        q = q.filter(SensorReading.flags.isnot(None))
    return q


def sensor_names():
    return {s.id: s.name for s in Sensor.query.filter_by(user_id=current_user.id)}


def flagged_fields(flags):
    return [f for f in FIELDS if flags and f in flags]


def chart_points(rows, bucket):
    """Readings of one sensor as chart points: each reading, or the mean of each bucket (n readings, any flag kept)."""
    if not bucket:
        return [{'ts': iso(r.recorded_at), 'n': 1, 'flagged': flagged_fields(r.flags),
                 **{f: getattr(r, f) for f in FIELDS}} for r in rows]
    groups = {}
    for r in rows:
        groups.setdefault(int(r.recorded_at.replace(tzinfo=timezone.utc).timestamp()) // bucket, []).append(r)
    out = []
    for key in sorted(groups):
        rs = groups[key]
        values = {f: [getattr(r, f) for r in rs if getattr(r, f) is not None] for f in FIELDS}
        mid = datetime.fromtimestamp(key * bucket + bucket / 2, timezone.utc).replace(tzinfo=None)
        out.append({'ts': iso(mid), 'n': len(rs), 'flagged': sorted({f for r in rs for f in flagged_fields(r.flags)}),
                    **{f: round(sum(v) / len(v), 2) if v else None for f, v in values.items()}})
    return out


def summary(sensor_id, name, rows):
    def stats(f):
        v = [getattr(r, f) for r in rows if getattr(r, f) is not None]
        return {'min': min(v), 'avg': round(sum(v) / len(v), 2), 'max': max(v)} if v else None
    return {'sensor_id': sensor_id, 'sensor': name, 'readings': len(rows), 'flagged': sum(bool(r.flags) for r in rows),
            'first': iso(rows[0].recorded_at), 'last': iso(rows[-1].recorded_at), **{f: stats(f) for f in FIELDS}}


@bp.get('/analytics/data-range')
def analytics_data_range():
    """First and last reading in the data storage and how many there are (bounds of the period filter)."""
    first, last, total = filtered(db.session.query(
        db.func.min(SensorReading.recorded_at), db.func.max(SensorReading.recorded_at), db.func.count(SensorReading.id)),
        quality='all').one()
    return ok(first=iso(first), last=iso(last), total=total)


@bp.get('/analytics/sensor-data')
def analytics_sensor_data():
    """Chart series (one per sensor; averaged into buckets when the selection is long) and a summary per sensor."""
    rows = filtered(db.session.query(SensorReading.sensor_id, SensorReading.recorded_at, SensorReading.flags,
                                     *(getattr(SensorReading, f) for f in FIELDS))) \
        .order_by(SensorReading.recorded_at, SensorReading.id).all()
    names, per_sensor = sensor_names(), {}
    for r in rows:
        per_sensor.setdefault(r.sensor_id, []).append(r)
    span = (rows[-1].recorded_at - rows[0].recorded_at).total_seconds() if rows else 0
    bucket = 0
    if max((len(v) for v in per_sensor.values()), default=0) > MAX_POINTS:
        bucket = next((b for b in BUCKETS if span / b <= MAX_POINTS), BUCKETS[-1])
    order = sorted(per_sensor, key=lambda sid: (names.get(sid) or '', sid))
    return ok(total_readings=len(rows), bucket_s=bucket,
              first=iso(rows[0].recorded_at) if rows else None, last=iso(rows[-1].recorded_at) if rows else None,
              series=[{'sensor_id': sid, 'sensor': names.get(sid), 'points': chart_points(per_sensor[sid], bucket)}
                      for sid in order],
              summary=[summary(sid, names.get(sid), per_sensor[sid]) for sid in order])


@bp.get('/analytics/readings')
def analytics_reading_rows():
    """The selected readings, one page at a time (newest first, or order=asc)."""
    q = filtered(SensorReading.query)
    total = q.count()
    per_page = max(10, min(request.args.get('per_page', 50, type=int), 500))
    pages = max(1, -(-total // per_page))
    page = max(1, min(request.args.get('page', 1, type=int), pages))
    order = (SensorReading.recorded_at.asc(), SensorReading.id.asc()) if request.args.get('order') == 'asc' \
        else (SensorReading.recorded_at.desc(), SensorReading.id.desc())
    rows = q.order_by(*order).offset((page - 1) * per_page).limit(per_page).all()
    names = sensor_names()
    return ok(readings=[r.to_dict() | {'sensor_name': names.get(r.sensor_id)} for r in rows],
              total=total, page=page, pages=pages, per_page=per_page)


@bp.get('/analytics/latest')
def analytics_latest():
    """The newest valid reading of every sensor (the field as it is now)."""
    newest = db.session.query(db.func.max(SensorReading.id)).join(Sensor).filter(
        Sensor.user_id == current_user.id, SensorReading.quality != 'invalid').group_by(SensorReading.sensor_id)
    names = sensor_names()
    rows = SensorReading.query.filter(SensorReading.id.in_(newest)).all()
    return ok(latest_readings=sorted((r.to_dict() | {'sensor_name': names.get(r.sensor_id)} for r in rows),
                                     key=lambda r: r['sensor_name'] or ''))


@bp.get('/analytics/export.csv')
def export_csv():
    """The selected readings as CSV (same filters as the page; every quality unless quality= is given)."""
    rows = filtered(SensorReading.query, quality='all').order_by(SensorReading.recorded_at, SensorReading.id).all()
    sensors = {s.id: s for s in Sensor.query.filter_by(user_id=current_user.id)}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['sensor', 'node_id', 'latitude', 'longitude', 'recorded_at_utc', 'collected_at_utc', 'temperature_c',
                'humidity_rh', 'pressure_hpa', 'quality', 'flags'])
    for r in rows:
        s, d = sensors[r.sensor_id], r.to_dict()
        w.writerow([s.name, s.node_id, s.latitude, s.longitude, d['recorded_at'] or '', d['collected_at'] or '',
                    r.temperature, r.humidity, r.pressure, r.quality, r.flags or ''])
    return Response(out.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=agridrone-readings.csv'})


@bp.get('/analytics/advisory')
def analytics_advisory():
    return ok(irrigation=irrigation_advisory(current_user.id, cfg()))


def alerts_query(by_kind=True):
    """The account's alerts in the selection: from/to (when the reading that raised them was taken), hours (back from
    now), flight_log_id (dated within the readings that flight collected, its nodes' backlog), sensor_id, kind, open=1."""
    q = Alert.query.filter_by(user_id=current_user.id)
    if request.args.get('open') in ('1', 'true'):
        q = q.filter(Alert.feedback.is_(None))
    start, end = ts_arg('from'), ts_arg('to')
    hours = request.args.get('hours', type=int)
    if hours and not start:
        start = utcnow() - timedelta(hours=max(1, hours))
    if request.args.get('flight_log_id', type=int):
        first, last = filtered(db.session.query(db.func.min(SensorReading.recorded_at),
                                                db.func.max(SensorReading.recorded_at)), quality='all').one()
        if first is None:
            return q.filter(db.false())
        start, end = first, last + timedelta(microseconds=1)
    if start:
        q = q.filter(Alert.created_at >= start)
    if end:
        q = q.filter(Alert.created_at < end)
    if request.args.get('sensor_id', type=int):
        q = q.filter(Alert.sensor_id == request.args.get('sensor_id', type=int))
    if by_kind and request.args.get('kind'):
        q = q.filter(Alert.kind == request.args['kind'])
    return q


def review(q, feedback):
    """Set (or with None, clear) the review of the alerts of q; returns how many changed."""
    ids = [a.id for a in q.with_entities(Alert.id)]
    if ids:
        Alert.query.filter(Alert.id.in_(ids)).update({'feedback': feedback, 'feedback_at': utcnow() if feedback else None},
                                                      synchronize_session=False)
    db.session.commit()
    return len(ids)


@bp.get('/alerts')
def list_alerts():
    """Alerts in the selection (see alerts_query), newest first, with the total and open counts."""
    q = alerts_query()
    names = sensor_names()
    # every kind of the selection with its title and count (the kind filter itself left out)
    counts = alerts_query(by_kind=False).with_entities(Alert.kind, db.func.count(Alert.id)).group_by(Alert.kind)
    kinds = [{'kind': k, 'title': ALERT_TITLES.get(k, k), 'count': n}
             for k, n in counts.order_by(db.func.count(Alert.id).desc())]
    return ok(total=q.count(), open=q.filter(Alert.feedback.is_(None)).count(), kinds=kinds,
              alerts=[a.to_dict() | {'sensor_name': names.get(a.sensor_id), 'title': ALERT_TITLES.get(a.kind, a.kind)}
                      for a in q.order_by(Alert.created_at.desc()).limit(limit(50, 2000))])


@bp.post('/alerts/feedback')
def alerts_feedback_all():
    """Confirm, or mark as false alarms, the alerts awaiting review: those of `ids`, or every one of the selection
    (see alerts_query). Alerts already reviewed keep their answer."""
    data = body(AlertsFeedback)
    q = Alert.query.filter_by(user_id=current_user.id) if data.ids is not None else alerts_query()
    if data.ids is not None:
        q = q.filter(Alert.id.in_(data.ids))
    return ok(updated=review(q.filter(Alert.feedback.is_(None)), data.feedback), feedback=data.feedback)


@bp.post('/alerts/reopen')
def alerts_reopen():
    """Undo reviews: the alerts of `ids`, or every reviewed alert of the selection, await review again."""
    data = body(AlertsReopen)
    q = Alert.query.filter_by(user_id=current_user.id) if data.ids is not None else alerts_query()
    if data.ids is not None:
        q = q.filter(Alert.id.in_(data.ids))
    return ok(updated=review(q.filter(Alert.feedback.isnot(None)), None))


@bp.post('/alerts/<int:alert_id>/feedback')
def alert_feedback(alert_id):
    """Operator confirms an alert or marks it a false alarm (alert-accuracy KPI)."""
    alert = owned(Alert, alert_id)
    alert.feedback, alert.feedback_at = body(AlertFeedback).feedback, utcnow()
    db.session.commit()
    return ok(alert=alert.to_dict())


@bp.post('/feedback')
def rate():
    data = body(Rating)
    db.session.add(Feedback(user_id=current_user.id, rating=data.rating, page=data.page, comment=data.comment))
    db.session.commit()
    return ok(201)
