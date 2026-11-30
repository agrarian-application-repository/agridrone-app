"""Missions: planning (TSP route, coverage, energy estimate), start/abort, fly again."""
from flask import current_app
from flask_login import current_user

from app import db
from app.api import body, bp, cfg, fail, flight_active, locked, ok, owned
from app.fleet import fleet
from app.geo import coverage_area_ha, solve_tsp
from app.missions import mission_energy, start_mission
from app.models import UAV, Command, FlightLog, Mission, Sensor, WakeSession, notify
from app.schemas import MissionCreate, MissionUpdate


def home_of(uav, sensors):
    """Launch point: the UAV's live or stored home, else its position, else the first sensor."""
    live = fleet.state(uav.id) if uav else {}
    for lat, lon in ((live.get('home_lat'), live.get('home_lon')), (uav and uav.home_lat, uav and uav.home_lon),
                     (uav and uav.latitude, uav and uav.longitude)):
        if lat is not None and lon is not None:
            return lat, lon
    return sensors[0].latitude, sensors[0].longitude


def plan(uav, sensors):
    """HOME + sensors in TSP order, route length and the area the route encloses."""
    home = home_of(uav, sensors)
    wps = [{'latitude': home[0], 'longitude': home[1], 'name': 'HOME'}] + [
        {'id': s.id, 'latitude': s.latitude, 'longitude': s.longitude, 'name': s.name, 'node_id': s.node_id}
        for s in sensors]
    route, dist = solve_tsp(wps)
    # area enclosed by the flown route (launch point + sensors): the field surveyed by this flight
    return wps, route, dist, coverage_area_ha([(w['latitude'], w['longitude']) for w in wps])


def mission_sensors(ids):
    sensors = Sensor.query.filter(Sensor.id.in_(ids), Sensor.user_id == current_user.id).all()
    if not sensors:
        return None, 'No valid sensors'
    missing = [s.name for s in sensors if not s.node_id]
    if missing:
        return None, 'Set a LoRa node ID on: ' + ', '.join(missing)
    return sensors, None


def check_altitude(alt):
    lo, hi = cfg()['MISSION_ALTITUDE_MIN_M'], cfg()['MISSION_ALTITUDE_MAX_M']
    return None if lo <= alt <= hi else 'altitude must be %d-%d m (EU open category limit)' % (lo, hi)


def replan(mission, uav, ids):
    sensors, err = mission_sensors(ids)
    if err:
        return err
    wps, route, dist, area = plan(uav, sensors)
    mission.target_sensor_ids = ','.join(str(s.id) for s in sensors)
    mission.total_distance_km, mission.coverage_area_ha = dist, area
    mission.set_waypoints(wps)
    mission.set_optimized_route(route)
    return None


@bp.get('/missions/')
def list_missions():
    missions = Mission.query.filter_by(user_id=current_user.id).order_by(Mission.created_at.desc()).all()
    return ok(missions=[m.to_dict() | {'route': m.get_optimized_route() or m.get_waypoints()} for m in missions])


@bp.get('/missions/<int:mission_id>')
def get_mission(mission_id):
    m = owned(Mission, mission_id)
    sessions = WakeSession.query.filter_by(mission_id=m.id).order_by(WakeSession.finished_at).all()
    flight = m.flight_logs.order_by(FlightLog.start_time.desc()).first()
    return ok(mission=m.to_dict(), route=m.get_optimized_route() or m.get_waypoints(),
              sessions=[s.to_dict() for s in sessions], path=flight.get_path() if flight else [])


@bp.post('/missions/')
def create_mission():
    data = body(MissionCreate)
    alt = data.altitude if data.altitude is not None else cfg()['MISSION_ALTITUDE_M']
    err = check_altitude(alt)
    uav = UAV.query.filter_by(id=data.uav_id, user_id=current_user.id).first() if data.uav_id else None
    m = Mission(name=data.name, priority=data.priority or 'medium', altitude=alt, uav_id=uav.id if uav else None,
                notes=data.notes or '', user_id=current_user.id)
    err = err or replan(m, uav, data.target_sensor_ids)
    if err:
        return fail(err)
    db.session.add(m)
    notify(current_user.id, 'Mission created', 'Mission "%s": %d sensors, %.2f km route, %.2f ha.' % (
        m.name, len(data.target_sensor_ids), m.total_distance_km, m.coverage_area_ha), 'success')
    db.session.commit()
    minutes, need = mission_energy(uav.id, m.total_distance_km, len(data.target_sensor_ids), cfg()) if uav \
        else (None, None)
    return ok(201, mission=m.to_dict(), route=m.get_optimized_route(), total_distance_km=m.total_distance_km,
              estimate={'minutes': minutes, 'battery_needed_pct': need})


@bp.put('/missions/<int:mission_id>')
def update_mission(mission_id):
    m = owned(Mission, mission_id)
    if m.status == 'in_progress' or flight_active():
        return locked()
    data = body(MissionUpdate)
    fields = data.model_dump(exclude_unset=True, exclude={'target_sensor_ids', 'status', 'uav_id'})
    if 'altitude' in fields:
        err = check_altitude(fields['altitude'])
        if err:
            return fail(err)
    for key, value in fields.items():
        setattr(m, key, value)
    if 'uav_id' in data.model_fields_set:
        m.uav_id = data.uav_id if UAV.query.filter_by(id=data.uav_id, user_id=current_user.id).first() else None
    if data.target_sensor_ids is not None or 'uav_id' in data.model_fields_set:
        ids = data.target_sensor_ids or [int(x) for x in m.target_sensor_ids.split(',')]
        err = replan(m, db.session.get(UAV, m.uav_id) if m.uav_id else None, ids)
        if err:
            return fail(err)
    if data.status == 'scheduled' and m.status in ('completed', 'failed', 'aborted'):
        m.status, m.abort_requested, m.failure_reason = 'scheduled', False, None
    db.session.commit()
    return ok(mission=m.to_dict())


@bp.delete('/missions/<int:mission_id>')
def delete_mission(mission_id):
    m = owned(Mission, mission_id)
    if m.status == 'in_progress':
        return locked()
    for model in (WakeSession, Command, FlightLog):
        model.query.filter_by(mission_id=m.id).update({'mission_id': None})
    db.session.delete(m)
    db.session.commit()
    return ok(message='Mission deleted')


@bp.post('/missions/<int:mission_id>/start')
def start(mission_id):
    m = owned(Mission, mission_id)
    if m.status == 'in_progress':
        return fail('Already in progress')
    uav = UAV.query.filter_by(id=m.uav_id, user_id=current_user.id).first() if m.uav_id else None
    if not uav:
        return fail('No UAV assigned')
    if not uav.mavlink_sysid:
        return fail("Set the UAV's MAVLink system ID so wake commands reach its Pi 5 bridge")
    if fleet.is_off(uav.id):
        return fail('%s is disconnected: connect it on the Drones tab first' % uav.name, 409)
    # Lock the drone's row first: concurrent starts of missions on this drone wait here, and each one's UPDATE then sees
    # the others' committed state, so a double click or two operators cannot start two runners on one drone.
    db.session.execute(db.select(UAV.id).where(UAV.id == uav.id).with_for_update())
    flying = db.select(Mission.id).where(Mission.uav_id == uav.id, Mission.status == 'in_progress').exists()
    started = db.session.execute(db.update(Mission).where(Mission.id == m.id, Mission.status != 'in_progress', ~flying)
                                 .values(status='in_progress', abort_requested=False, failure_reason=None,
                                         interventions=0)).rowcount
    db.session.commit()
    if not started:
        return fail('%s is already flying a mission' % uav.name, 409)
    db.session.refresh(m)
    start_mission(current_app._get_current_object(), m.id)
    return ok(message='Mission "%s" started' % m.name, mission=m.to_dict())


@bp.post('/missions/<int:mission_id>/abort')
def abort(mission_id):
    m = owned(Mission, mission_id)
    if m.status != 'in_progress':
        return fail('Mission is not in flight')
    m.abort_requested, m.failure_reason = True, 'aborted by operator'
    link = fleet.get(m.uav_id)
    if link and link.connected:
        link.set_mode('RTL')
    notify(current_user.id, 'Mission aborted', 'Mission "%s" aborted; UAV returning to launch.' % m.name, 'warning')
    db.session.commit()
    return ok(mission=m.to_dict())
