"""UAVs: registry, live state from the fleet's DroneKit links, operator commands, flight history."""
import threading

from flask import current_app
from flask_login import current_user

from app import db
from app.api import body, bp, cfg, fail, flight_active, locked, ok, owned
from app.fleet import fleet
from app.models import (
    UAV,
    Command,
    Mission,
    SensorReading,
    WakeSession,
    notify,
)
from app.provision import uav_connection
from app.schemas import UAVCommand, UAVCreate, UAVUpdate

LIVE = ('latitude', 'longitude', 'altitude', 'heading', 'battery_level')


def uav_dict(u, flying):
    """Stored UAV row overlaid with its live link state (position, battery, mode) when it is connected."""
    live = fleet.state(u.id)
    d = u.to_dict() | {'is_connected': bool(live), 'mission_active': u.id in flying, 'live': live or None,
                       'link': fleet.link_state(u.id)}
    d.update({k: live[k] for k in LIVE if live.get(k) is not None})
    return d


def flying_ids():
    return {m.uav_id for m in Mission.query.filter_by(user_id=current_user.id, status='in_progress')}


def apply(uav, data):
    fields = data.model_dump(exclude_unset=True)
    sysid = fields.get('mavlink_sysid')
    if sysid is not None:
        clash = UAV.query.filter(UAV.mavlink_sysid == sysid, UAV.id != (uav.id or 0)).first()
        if clash:
            return 'System ID %d is already used by %s' % (sysid, clash.name)
    for key, value in fields.items():
        setattr(uav, key, value)
    # the server decides where a drone's MAVLink arrives: one UDP port per system id, never user input
    uav.connection_string = uav_connection(cfg(), uav.mavlink_sysid)
    return None


@bp.get('/uav/')
def list_uavs():
    flying = flying_ids()
    uavs = UAV.query.filter_by(user_id=current_user.id).order_by(UAV.mavlink_sysid).all()
    return ok(uavs=[uav_dict(u, flying) for u in uavs])


@bp.get('/uav/<int:uav_id>')
def get_uav(uav_id):
    return ok(uav=uav_dict(owned(UAV, uav_id), flying_ids()))


@bp.post('/uav/')
def create_uav():
    uav = UAV(user_id=current_user.id, model=cfg()['UAV_MODEL'])
    err = apply(uav, body(UAVCreate))
    if err:
        return fail(err)
    db.session.add(uav)
    db.session.commit()
    return ok(201, uav=uav.to_dict())   # the fleet opens its link within FLEET_SCAN_S


@bp.put('/uav/<int:uav_id>')
def update_uav(uav_id):
    uav = owned(UAV, uav_id)
    if flight_active():
        return locked()
    err = apply(uav, body(UAVUpdate))
    if err:
        return fail(err)
    db.session.commit()
    return ok(uav=uav.to_dict())


@bp.delete('/uav/<int:uav_id>')
def delete_uav(uav_id):
    uav = owned(UAV, uav_id)
    if flight_active():
        return locked()
    fleet.drop(uav.id)
    commands = [c.id for c in Command.query.filter_by(uav_id=uav.id)]
    WakeSession.query.filter(WakeSession.command_id.in_(commands)).update({'command_id': None},
                                                                          synchronize_session=False)
    Command.query.filter_by(uav_id=uav.id).delete()
    for model in (WakeSession, SensorReading, Mission):
        model.query.filter_by(uav_id=uav.id).update({'uav_id': None})
    db.session.delete(uav)
    db.session.commit()
    return ok(message='Deleted')


@bp.post('/uav/<int:uav_id>/connect')
def connect_uav(uav_id):
    """Open the drone's MAVLink link (after a disconnect); it shows as connected once its heartbeats arrive."""
    uav = owned(UAV, uav_id)
    if not uav.connection_string:
        return fail('%s has no MAVLink connection' % uav.name)
    fleet.connect(current_app._get_current_object(), uav)
    notify(current_user.id, 'Drone connecting', '%s: MAVLink link opened on %s' % (uav.name, uav.connection_string), 'info')
    db.session.commit()
    return ok(message='%s: link opened, waiting for its MAVLink' % uav.name, uav=uav_dict(uav, flying_ids()))


@bp.post('/uav/<int:uav_id>/disconnect')
def disconnect_uav(uav_id):
    """Close the drone's MAVLink link and keep it closed until Connect (or a restart of the web app).
    Refused while it flies a mission or is armed: a flying drone keeps its ground-station link."""
    uav = owned(UAV, uav_id)
    if uav.id in flying_ids():
        return fail('%s is flying a mission: abort it and wait for the landing first' % uav.name, 409)
    if fleet.state(uav.id).get('armed'):
        return fail('%s is armed: land it first' % uav.name, 409)
    fleet.disconnect(uav.id)
    uav.is_connected = False
    notify(current_user.id, 'Drone disconnected', '%s: MAVLink link closed by the operator' % uav.name, 'warning')
    db.session.commit()
    return ok(message='%s disconnected' % uav.name, uav=uav_dict(uav, flying_ids()))


@bp.post('/uav/<int:uav_id>/command')
def send_command(uav_id):
    uav = owned(UAV, uav_id)
    cmd = body(UAVCommand).command
    link = fleet.get(uav.id)
    if not link or not link.connected:
        return fail('%s is not connected' % uav.name)
    mission = Mission.query.filter_by(uav_id=uav.id, status='in_progress').first()
    if mission:  # the operator took over: counts against the "without intervention" KPI
        mission.interventions = (mission.interventions or 0) + 1
        mission.abort_requested, mission.failure_reason = True, 'operator command: %s' % cmd
        db.session.commit()
    link.set_mode(cmd.upper())
    threading.Thread(target=link.ensure_mode, daemon=True,   # re-sent until the autopilot reports the mode
                     args=(cmd.upper(), cfg()['MODE_SWITCH_TIMEOUT_S'], cfg()['MAVLINK_RETRY_S'])).start()
    notify(current_user.id, 'Command: %s' % cmd.upper(), '%s sent to %s' % (cmd.upper(), uav.name), 'info')
    db.session.commit()
    return ok(message='%s sent to %s' % (cmd.upper(), uav.name))
