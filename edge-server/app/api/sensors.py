"""Ground sensor nodes."""
from datetime import timedelta

from flask_login import current_user

from app import db
from app.api import body, bp, cfg, fail, flight_active, limit, locked, ok, owned
from app.models import Alert, Command, Sensor, SensorReading, WakeSession, iso, utcnow
from app.schemas import SensorCreate, SensorUpdate


OPEN = ('pending', 'sent', 'delivered')   # wake commands the drone is still working on


def sensor_states(sensors):
    """{sensor id: {is_online, state_since}}. A node is online while a drone is collecting from it: its wake command
    is open, and younger than the time a drone hovers at a node (WAKE_TIMEOUT_S). It is offline from the moment the
    drone has its data, or gives up, and flies on. state_since: when the collection started (online), or when a drone
    last left the node (offline; the node's last collected reading if no wake of it was recorded), None if never."""
    ids = [s.id for s in sensors]
    if not ids:
        return {}
    hover = timedelta(seconds=cfg()['WAKE_TIMEOUT_S'])
    started = dict(db.session.query(Command.sensor_id, db.func.min(Command.created_at)).filter(
        Command.sensor_id.in_(ids), Command.status.in_(OPEN), Command.created_at >= utcnow() - hover)
        .group_by(Command.sensor_id).all())
    left = dict(db.session.query(Command.sensor_id, db.func.max(Command.done_at)).filter(
        Command.sensor_id.in_(ids), Command.done_at.isnot(None)).group_by(Command.sensor_id).all())
    out = {}
    for s in sensors:
        if s.id in started:
            out[s.id] = {'is_online': True, 'state_since': iso(started[s.id])}
        else:
            ends = [t for t in (left.get(s.id), s.last_seen_at) if t]
            out[s.id] = {'is_online': False, 'state_since': iso(max(ends)) if ends else None}
    return out


def sensor_dict(s, states):
    return s.to_dict() | states[s.id]


def apply(sensor, data):
    """Copy validated fields; a LoRa node id must be unique per user. Returns an error message or None."""
    fields = data.model_dump(exclude_unset=True)
    node = fields.get('node_id')
    if node:
        clash = Sensor.query.filter(Sensor.user_id == current_user.id, Sensor.node_id == node,
                                    Sensor.id != (sensor.id or 0)).first()
        if clash:
            return 'Node ID %s is already used by %s' % (node, clash.name)
    for key, value in fields.items():
        setattr(sensor, key, value)
    return None


@bp.get('/sensors/')
def list_sensors():
    sensors = Sensor.query.filter_by(user_id=current_user.id).order_by(Sensor.name).all()
    states = sensor_states(sensors)
    return ok(sensors=[sensor_dict(s, states) for s in sensors])


@bp.get('/sensors/<int:sensor_id>')
def get_sensor(sensor_id):
    sensor = owned(Sensor, sensor_id)
    return ok(sensor=sensor_dict(sensor, sensor_states([sensor])))


@bp.post('/sensors/')
def create_sensor():
    sensor = Sensor(user_id=current_user.id)
    err = apply(sensor, body(SensorCreate))
    if err:
        return fail(err)
    db.session.add(sensor)
    db.session.commit()
    return ok(201, sensor=sensor.to_dict())


@bp.put('/sensors/<int:sensor_id>')
def update_sensor(sensor_id):
    sensor = owned(Sensor, sensor_id)
    if flight_active():
        return locked()
    err = apply(sensor, body(SensorUpdate))
    if err:
        return fail(err)
    db.session.commit()
    return ok(sensor=sensor.to_dict())


@bp.delete('/sensors/<int:sensor_id>')
def delete_sensor(sensor_id):
    sensor = owned(Sensor, sensor_id)
    if flight_active():
        return locked()
    Alert.query.filter_by(sensor_id=sensor.id).delete()
    for model in (WakeSession, Command):
        model.query.filter_by(sensor_id=sensor.id).update({'sensor_id': None})
    db.session.delete(sensor)
    db.session.commit()
    return ok(message='Sensor deleted')


@bp.get('/sensors/<int:sensor_id>/readings')
def sensor_readings(sensor_id):
    sensor = owned(Sensor, sensor_id)
    rows = SensorReading.query.filter_by(sensor_id=sensor.id).order_by(SensorReading.recorded_at.desc()) \
        .limit(limit(50, 500)).all()
    return ok(sensor_id=sensor.id, readings=[r.to_dict() for r in rows])
