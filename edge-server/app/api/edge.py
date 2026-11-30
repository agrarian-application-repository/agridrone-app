"""Machine API used by the base-station middleware over the satellite link: /api/v1/edge/...

All calls carry X-Proxy-Token. Ingest is idempotent (event ids), so the
middleware can retry a batch after a satellite dropout without duplicates.
"""
import hmac
import json
import re
import struct
import time
import zlib
from datetime import datetime, timedelta, timezone

import msgpack
import psutil
from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import IntegrityError

from app import csrf, db, kpi
from app.analytics import (
    battery_percent,
    check_drift,
    irrigation_advisory,
    raise_alert,
    store_readings,
)
from app.models import (
    UAV,
    Alert,
    Command,
    ComponentStatus,
    Heartbeat,
    ProcessedEvent,
    Sensor,
    SensorReading,
    UplinkBatch,
    User,
    WakeSession,
    iso,
    utcnow,
)

edge_bp = Blueprint('edge', __name__)
csrf.exempt(edge_bp)
NODE_ID = re.compile(r'^[A-Za-z0-9_.-]{1,16}$')
STARTED = time.time()
# Preset deflate dictionary of the middleware's uplink (same words, same order: see middleware/relay/app.py)
ZDICTS = {'agd1': b''.join(msgpack.packb(w) for w in (
    'id', 'type', 'readings', 'session', 'uav', 'node', 'sensor_', 'sid', 'seq', 'collected_at', 'rssi', 'snr',
    'batt_mv', 'recs', 'request_id', 'started_at', 'finished_at', 'status', 'ok', 'partial', 'no_response',
    'attempts', 'records', 'middleware', 'epoch', 'sent_at', 'events', 'base-'))}
REC = struct.Struct('<IhHH')   # readings in the LoRa record format: ts, temp 0.01 C, hum 0.01 %, pres 0.1 hPa


def unpack_records(raw):
    return [[ts, None if t == -32768 else t / 100, None if h == 0xFFFF else h / 100, None if p == 0xFFFF else p / 10]
            for ts, t, h, p in REC.iter_unpack(raw)]


def _ts(value):
    return datetime.fromtimestamp(float(value), timezone.utc).replace(tzinfo=None) if value else None


@edge_bp.before_request
def authorize():
    if not hmac.compare_digest(request.headers.get('X-Proxy-Token', ''), current_app.config['PROXY_API_TOKEN']):
        return jsonify(success=False, error='Unauthorized'), 403


def beat(component, status=None):
    """Mark `component` alive for the current minute (uptime KPI) and keep its latest status."""
    minute = utcnow().replace(second=0, microsecond=0)
    try:
        with db.session.begin_nested():
            db.session.add(Heartbeat(component=component, minute=minute))
    except IntegrityError:
        pass  # already seen this minute
    if status is not None:
        row = db.session.get(ComponentStatus, component) or ComponentStatus(component=component)
        row.updated_at, row.status_json = utcnow(), json.dumps(status, default=str)
        db.session.merge(row)


# ── ingest ──────────────────────────────────────────────────────
def _decode_body():
    raw = request.get_data()
    if request.headers.get('Content-Encoding') == 'deflate':
        z = zlib.decompressobj(zdict=ZDICTS[request.headers['X-Zlib-Dict']]) if request.headers.get('X-Zlib-Dict') \
            else zlib.decompressobj()
        raw = z.decompress(raw) + z.flush()
    if 'msgpack' in (request.content_type or ''):
        body = msgpack.unpackb(raw)
        for ev in body.get('events') or []:
            if isinstance(ev, dict) and isinstance(ev.get('id'), bytes):
                ev['id'] = ev['id'].hex()   # the middleware sends event ids as raw bytes
            if isinstance(ev, dict) and isinstance(ev.get('recs'), bytes):
                ev['recs'] = unpack_records(ev['recs'])
        return body
    return json.loads(raw or b'{}')


def _uav_for(sysid):
    return UAV.query.filter_by(mavlink_sysid=sysid).order_by(UAV.id).first() if sysid is not None else None


def _sensor_for(node, uav):
    q = Sensor.query.filter_by(node_id=node)
    sensor = q.filter_by(user_id=uav.user_id).first() if uav else q.first()   # never another account's sensor
    if sensor is None:  # unknown node: register it where the drone heard it
        owner_id = uav.user_id if uav else (db.session.query(db.func.min(User.id)).scalar())
        if owner_id is None:
            return None
        sensor = Sensor(name=node, node_id=node, sensor_type='bme280', field_zone='auto-registered',
                        latitude=(uav.latitude if uav and uav.latitude else 0.0),
                        longitude=(uav.longitude if uav and uav.longitude else 0.0), user_id=owner_id)
        db.session.add(sensor)
        db.session.flush()
    return sensor


def handle_readings(ev, cfg):
    node = str(ev.get('node', ''))
    if not NODE_ID.match(node):
        return 0
    uav = _uav_for(ev.get('uav'))
    sensor = _sensor_for(node, uav)
    if sensor is None:
        return 0
    collected = _ts(ev.get('collected_at')) or utcnow()
    recs = [r for r in ev.get('recs') or [] if isinstance(r, (list, tuple)) and len(r) == 4]
    stored, _, _ = store_readings(sensor, uav.id if uav else None, recs, collected, cfg)
    sensor.last_seen_at = max(sensor.last_seen_at or collected, collected)
    if ev.get('rssi') is not None:
        sensor.last_rssi = ev['rssi']
    if ev.get('batt_mv'):
        sensor.battery_mv = ev['batt_mv']
        pct = battery_percent(ev['batt_mv'])
        if pct is not None:
            sensor.battery_level = pct
            if pct <= cfg['NODE_BATTERY_ALERT_PCT']:
                raise_alert(sensor.user_id, sensor, 'battery', 'warning', 'Node battery at %d%%' % pct, pct,
                            'Recharge or replace the node battery within a week.', cfg['ALERT_COOLDOWN_H'])
    return stored


def handle_session(ev, cfg):
    uav = _uav_for(ev.get('uav'))
    node = str(ev.get('node', ''))[:16]
    sensor = Sensor.query.filter_by(node_id=node, user_id=uav.user_id).first() if uav else None
    cmd = None
    if str(ev.get('request_id') or '').isdigit():
        cmd = db.session.get(Command, int(ev['request_id']))
    status = str(ev.get('status', 'unknown'))[:20]
    db.session.add(WakeSession(
        event_id=ev['id'], uav_id=uav.id if uav else None, sensor_id=sensor.id if sensor else None,
        mission_id=cmd.mission_id if cmd else None, command_id=cmd.id if cmd else None, node_id=node, status=status,
        attempts=ev.get('attempts'), records=ev.get('records'), rssi=ev.get('rssi'), snr=ev.get('snr'),
        started_at=_ts(ev.get('started_at')), finished_at=_ts(ev.get('finished_at')) or utcnow()))
    if cmd:
        cmd.status, cmd.detail, cmd.done_at = ('done' if status == 'ok' else 'failed'), status, utcnow()
    if status == 'no_response' and sensor:
        raise_alert(sensor.user_id, sensor, 'no_response', 'warning',
                    '%s did not answer the drone (%s wake attempts)' % (sensor.name, ev.get('attempts')), None,
                    'Check the node battery/antenna, or fly closer.', cfg['NO_RESPONSE_COOLDOWN_H'])


@edge_bp.post('/ingest')
def ingest():
    t0 = time.perf_counter()
    try:
        body = _decode_body()
    except (zlib.error, ValueError, msgpack.UnpackException) as e:
        return jsonify(success=False, error='undecodable body: %s' % e), 400
    events = body.get('events') if isinstance(body, dict) else None
    if not isinstance(events, list):
        return jsonify(success=False, error='events list required'), 400
    cfg = current_app.config
    mw = str(body.get('middleware') or 'unknown')[:64]
    accepted = duplicates = 0
    touched_users = set()
    for ev in events:
        if not isinstance(ev, dict) or not ev.get('id'):
            continue
        eid = str(ev['id'])[:64]
        if db.session.get(ProcessedEvent, eid):
            duplicates += 1
            continue
        db.session.add(ProcessedEvent(id=eid))
        kind = ev.get('type')
        if kind == 'readings':
            handle_readings(ev, cfg)
            uav = _uav_for(ev.get('uav'))
            if uav:
                touched_users.add(uav.user_id)
        elif kind == 'session':
            handle_session(ev, cfg)
        accepted += 1
    for user_id in touched_users:
        check_drift(user_id, cfg)
    ms = round((time.perf_counter() - t0) * 1000, 2)
    if body.get('seq') is not None:
        db.session.add(UplinkBatch(middleware=mw, epoch=body.get('epoch'), seq=body.get('seq'), events=len(events),
                                   wire_bytes=request.content_length, sent_at=_ts(body.get('sent_at')),
                                   processing_ms=ms))
    beat('middleware:' + mw)
    db.session.commit()
    return jsonify(success=True, accepted=accepted, duplicates=duplicates, processing_ms=ms)


@edge_bp.post('/heartbeat')
def heartbeat():
    body = request.get_json(silent=True) or {}
    mw = str(body.get('middleware') or 'unknown')[:64]
    beat('middleware:' + mw, body)
    for uav, info in (body.get('bridges') or {}).items():
        if info.get('online'):
            beat('bridge:uav%s' % uav, info)
    db.session.commit()
    return jsonify(success=True)


# ── commands (long-poll from the middleware) ──────────────────────
@edge_bp.get('/commands')
def commands():
    wait = min(max(request.args.get('wait', 0, type=float), 0), current_app.config['COMMAND_WAIT_MAX_S'])
    mw = request.args.get('middleware', 'unknown')[:64]
    end = time.time() + wait
    ttl = current_app.config['COMMAND_TTL_S']
    while True:
        db.session.expire_all()
        Command.query.filter(Command.status.in_(('pending', 'sent')),
                             Command.created_at < utcnow() - timedelta(seconds=ttl)).update(
            {'status': 'expired', 'detail': 'not delivered to the drone'}, synchronize_session=False)
        # a long-poll answer lost on the satellite link: offer the command again (the bridge ignores repeats)
        Command.query.filter(Command.status == 'sent', Command.sent_at < utcnow() - timedelta(
            seconds=current_app.config['COMMAND_ACK_TIMEOUT_S'])).update({'status': 'pending'}, synchronize_session=False)
        pending = Command.query.filter_by(status='pending').order_by(Command.id).limit(20).all()
        if pending or time.time() >= end:
            out = []
            for c in pending:
                c.status, c.sent_at, c.detail = 'sent', utcnow(), 'via ' + mw
                out.append({'id': c.id, 'uav': c.uav.mavlink_sysid if c.uav else None, 'kind': c.kind, 'node': c.node_id})
            beat('middleware:' + mw)
            db.session.commit()
            return jsonify(commands=out)
        db.session.commit()
        time.sleep(0.5)


@edge_bp.post('/commands/<int:command_id>/ack')
def command_ack(command_id):
    cmd = db.get_or_404(Command, command_id)
    body = request.get_json(silent=True) or {}
    status = body.get('status')
    if cmd.status in ('sent', 'pending'):
        cmd.status = 'delivered' if status == 'delivered' else 'failed'
        cmd.detail = status if status != 'delivered' else 'at bridge'
    cmd.acked_at = utcnow()
    db.session.commit()
    return jsonify(success=True, status=cmd.status)


# ── status, analytics, KPIs ─────────────────────────────────────
def system_status():
    """This server's resources, the database, and the latest status of the middleware and each Pi 5 bridge."""
    proc = psutil.Process()
    try:
        db.session.execute(db.text('SELECT 1'))
        db_ok = True
    except Exception:
        db.session.rollback()
        db_ok = False
    url = db.engine.url
    last = UplinkBatch.query.order_by(UplinkBatch.id.desc()).first()
    return {'service': 'agridrone-edge', 'profile': current_app.config['AGD_PROFILE'], 'up_s': int(time.time() - STARTED),
            'database': {'ok': db_ok, 'host': url.host, 'name': url.database},
            'resources': {'cpu_percent': psutil.cpu_percent(interval=None),
                          'process_rss_mb': round(proc.memory_info().rss / 2**20, 1),
                          'memory_percent': psutil.virtual_memory().percent, 'disk_percent': psutil.disk_usage('/').percent},
            'last_batch': {'middleware': last.middleware, 'seq': last.seq, 'received_at': iso(last.received_at),
                           'processing_ms': last.processing_ms} if last else None,
            'pending_commands': Command.query.filter(Command.status.in_(('pending', 'sent'))).count(),
            'components': [c.to_dict() for c in ComponentStatus.query.order_by(ComponentStatus.component)]}


@edge_bp.get('/status')
def status():
    return jsonify(success=True, **system_status())


@edge_bp.get('/analytics')
def analytics():
    """Edge analytics of the last hours (M6/M8): reading quality, flagged readings, alerts, irrigation advice."""
    hours = min(max(request.args.get('hours', 24, type=int), 1), 168)
    since = utcnow() - timedelta(hours=hours)
    user_id = request.args.get('user_id', type=int) or db.session.query(db.func.min(User.id)).scalar()
    q = SensorReading.query.join(Sensor).filter(SensorReading.recorded_at >= since, Sensor.user_id == user_id)
    counts = dict(q.with_entities(SensorReading.quality, db.func.count()).group_by(SensorReading.quality).all())
    flagged = q.filter(SensorReading.quality != 'good').order_by(SensorReading.recorded_at.desc()).limit(200).all()
    alerts = Alert.query.filter(Alert.created_at >= since, Alert.user_id == user_id).order_by(Alert.created_at.desc())
    return jsonify(success=True, hours=hours, quality=counts,
                   flagged=[r.to_dict() | {'sensor_name': r.sensor.name} for r in flagged],
                   alerts=[a.to_dict() for a in alerts.limit(100)],
                   irrigation=irrigation_advisory(user_id, current_app.config) if user_id else None)


@edge_bp.get('/kpi')
def kpis():
    """Operational KPIs (also `flask --app run.py kpi`)."""
    days = min(max(request.args.get('days', 30, type=int), 1), 365)
    user_id = request.args.get('user_id', type=int)
    return jsonify(success=True, days=days, kpis=kpi.compute(current_app.config, user_id, days))
