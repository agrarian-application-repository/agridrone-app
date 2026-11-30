"""Missions: energy budget and the runner that flies one mission (pre-flight, take-off, wake every sensor, RTL)."""
import contextlib
import json
import threading
import time
from itertools import pairwise

from app import db
from app.fleet import fleet
from app.geo import haversine
from app.models import (
    UAV,
    Command,
    FlightLog,
    Mission,
    Sensor,
    TelemetryRecord,
    WakeSession,
    notify,
    utcnow,
)


# ── Energy budget ──────────────────────────────────────────────
def mission_energy(uav_id, tour_km, n_sensors, cfg):
    """Estimated flight minutes and battery % (incl. the RTL reserve) a mission needs.

    The drain rate and the time per wake session are learned from this UAV's own
    flights, so the estimate fits the real airframe (or the on-Pi autopilot's battery model).
    """
    logs = FlightLog.query.filter(FlightLog.uav_id == uav_id, FlightLog.battery_used > 0,
                                  FlightLog.duration_minutes > 1).order_by(FlightLog.id.desc()).limit(20).all()
    rate = (sum(f.battery_used for f in logs) / sum(f.duration_minutes for f in logs)) if logs \
        else cfg['BATTERY_PCT_PER_MIN']  # until the UAV has flight history
    waits = [(s.finished_at - s.started_at).total_seconds() for s in WakeSession.query.filter(
        WakeSession.uav_id == uav_id, WakeSession.started_at.isnot(None)).order_by(WakeSession.id.desc()).limit(50)]
    wake_s = sum(waits) / len(waits) if waits else cfg['WAKE_DEFAULT_S']
    minutes = (tour_km * 1000 / cfg['MISSION_SPEED_MS'] + n_sensors * wake_s + cfg['MISSION_OVERHEAD_S']) / 60
    return round(minutes, 1), round(cfg['BATTERY_RTL_PCT'] + rate * minutes * cfg['ENERGY_MARGIN'])


# ── Mission runner ─────────────────────────────────────────────
PREFLIGHT_REFUSED = 'pre-flight checks failed'   # failure_reason prefix of a mission that never took off


class MissionAbort(Exception):
    def __init__(self, reason, action='RTL', status='failed', intervention=False):
        super().__init__(reason)
        self.reason, self.action, self.status, self.intervention = reason, action, status, intervention


class MissionRunner:
    """Flies one mission: pre-flight checks, takeoff, wake every sensor, RTL, flight log."""

    def __init__(self, app, mission_id):
        self.app, self.mission_id = app, mission_id
        self.cfg = app.config
        self.path = []
        self.link = self.flight = self.battery_start = None

    def start(self):
        threading.Thread(target=self.run, daemon=True, name='mission-%d' % self.mission_id).start()

    # -- helpers --
    def log(self, event, **extra):
        s = self.link.state() if self.link else {}
        self.path.append(dict(lat=s.get('latitude'), lon=s.get('longitude'), alt=s.get('altitude'),
                              ts=utcnow().isoformat() + 'Z', event=event, **extra))

    def check(self, airborne=True):
        """Raise MissionAbort on link loss, low battery, operator abort or a pilot takeover."""
        if not self.link.connected:
            raise MissionAbort('telemetry heartbeat lost for more than %ss' % self.cfg['HEARTBEAT_TIMEOUT_S'])
        db.session.expire_all()
        mission = db.session.get(Mission, self.mission_id)
        if mission.abort_requested:  # the operator's RTL/LAND/abort: make sure the autopilot gets it
            reason = mission.failure_reason or 'aborted by operator'
            raise MissionAbort(reason, action='LAND' if reason.endswith('land') else 'RTL', status='aborted')
        battery = self.link.state().get('battery_level')
        if battery is not None and airborne:
            if battery <= self.cfg['BATTERY_LAND_PCT']:
                raise MissionAbort('battery %d%% at or below land threshold' % battery, action='LAND')
            if battery <= self.cfg['BATTERY_RTL_PCT']:
                raise MissionAbort('battery %d%% at or below return threshold' % battery)
        mode = self.link.state().get('mode')
        if airborne and mode not in ('GUIDED', None):
            raise MissionAbort('flight mode changed to %s (pilot takeover or autopilot failsafe)' % mode,
                               action=None, intervention=True)

    def wait(self, cond, timeout, airborne=True):
        end = time.time() + timeout
        while time.time() < end:
            self.check(airborne)
            if cond():
                return True
            time.sleep(self.cfg['MISSION_CHECK_S'])
        return False

    def preflight(self):
        s = self.link.state()
        problems = []
        if (s.get('gps_fix_type') or 0) < 3:
            problems.append('no 3D GPS fix (fix type %s)' % s.get('gps_fix_type'))
        if s.get('battery_level') is not None and s['battery_level'] < self.cfg['MISSION_MIN_BATTERY_PCT']:
            problems.append('battery %d%% below %d%%' % (s['battery_level'], self.cfg['MISSION_MIN_BATTERY_PCT']))
        mission = db.session.get(Mission, self.mission_id)
        minutes, need = mission_energy(mission.uav_id, mission.total_distance_km or 0, mission.sensors_targeted or 0, self.cfg)
        if s.get('battery_level') is not None and s['battery_level'] < need:
            problems.append('battery %d%% but this route needs ~%d%% (%.1f min incl. %d%% reserve): swap the battery '
                            'or split the mission' % (s['battery_level'], need, minutes, self.cfg['BATTERY_RTL_PCT']))
        if not self.wait(lambda: self.link.vehicle.is_armable, self.cfg['PREFLIGHT_ARMABLE_TIMEOUT_S'], airborne=False):
            problems.append('vehicle not armable (EKF/pre-arm checks)')
        if problems:
            raise MissionAbort(PREFLIGHT_REFUSED + ': ' + '; '.join(problems), action=None)

    def command(self, send, done, timeout, airborne=True):
        """Send a MAVLink command again every MAVLINK_RETRY_S until its effect shows (a command or its
        acknowledgement can be lost on the satellite link); False if it never does within `timeout`."""
        end = time.time() + timeout
        while True:
            send()
            if self.wait(done, max(0.0, min(self.cfg['MAVLINK_RETRY_S'], end - time.time())), airborne):
                return True
            if time.time() >= end:
                return False

    def takeoff(self, alt):
        v = self.link.vehicle
        if not self.command(lambda: self.link.set_mode('GUIDED'), lambda: v.mode.name == 'GUIDED',
                            self.cfg['MODE_SWITCH_TIMEOUT_S'], airborne=False):
            raise MissionAbort('could not switch to GUIDED', action=None)
        if not self.command(lambda: setattr(v, 'armed', True), lambda: v.armed, self.cfg['ARM_TIMEOUT_S'], airborne=False):
            raise MissionAbort('arming refused by the autopilot', action=None)
        if not self.command(lambda: v.simple_takeoff(alt), lambda: (v.location.global_relative_frame.alt or 0) > 1,
                            self.cfg['TAKEOFF_TIMEOUT_S'], airborne=False):
            raise MissionAbort('take-off command not accepted')
        if not self.wait(lambda: (v.location.global_relative_frame.alt or 0) >= alt * self.cfg['TAKEOFF_ALT_FRACTION'],
                         self.cfg['TAKEOFF_TIMEOUT_S']):
            raise MissionAbort('takeoff did not reach %d m' % alt)
        self.log('takeoff')

    def wake(self, mission, uav, wp):
        """Ask the drone's bridge to wake one node and hover until the session result arrives."""
        cmd = Command(uav_id=uav.id, mission_id=mission.id, sensor_id=wp.get('id'), kind='wake', node_id=wp['node_id'])
        db.session.add(cmd)
        db.session.commit()
        cmd_id = cmd.id

        def finished():
            c = db.session.get(Command, cmd_id)
            return c.status in ('done', 'failed', 'expired')

        if not self.wait(finished, self.cfg['WAKE_TIMEOUT_S']):
            c = db.session.get(Command, cmd_id)
            c.status, c.detail = 'expired', c.detail or 'no session result within %ss' % self.cfg['WAKE_TIMEOUT_S']
            db.session.commit()
        c = db.session.get(Command, cmd_id)
        session = WakeSession.query.filter_by(command_id=cmd_id).first()
        result = session.status if session else c.detail or c.status
        self.log('wake %s' % wp['node_id'], result=result, records=session.records if session else 0)
        return session is not None and session.status == 'ok'

    # -- main --
    def run(self):
        with self.app.app_context():
            try:
                self._run()
            except Exception as e:  # last resort: bring the drone home, never leave a mission "in_progress"
                db.session.rollback()
                self.app.logger.exception('mission %s crashed', self.mission_id)
                if self.link and self.link.connected and self.link.state().get('armed'):
                    self.link.ensure_mode('RTL', self.cfg['MODE_SWITCH_TIMEOUT_S'], self.cfg['MAVLINK_RETRY_S'])
                self._finish(None, 'failed', 'internal error: %s' % e, interrupted=True)
            finally:
                db.session.remove()

    def _run(self):
        mission = db.session.get(Mission, self.mission_id)
        uav = db.session.get(UAV, mission.uav_id)
        existing = {s.id for s in Sensor.query.with_entities(Sensor.id)}
        # sensors deleted since the mission was planned are skipped
        route = [wp for wp in (mission.get_optimized_route() or mission.get_waypoints())
                 if wp.get('node_id') and wp.get('id') in existing]
        mission.start_time, mission.sensors_targeted, mission.sensors_ok = utcnow(), len(route), 0
        self.flight = FlightLog(uav_id=uav.id, mission_id=mission.id, start_time=utcnow())
        db.session.add(self.flight)
        db.session.commit()
        notify(mission.user_id, 'Mission Started', 'Mission "%s" with %s, %d sensors.' % (mission.name, uav.name, len(route)),
               source='mission')
        db.session.commit()
        try:
            self.link = self.connect(uav)
            self.battery_start = self.link.state().get('battery_level')
            self.preflight()
            alt = mission.altitude
            self.takeoff(alt)
            uav.status = 'flying'
            db.session.commit()
            self.link.vehicle.groundspeed = self.cfg['MISSION_SPEED_MS']
            ok = 0
            for wp in route:
                lat, lon = wp['latitude'], wp['longitude']
                eta = min(self.cfg['WAYPOINT_ETA_MAX_S'], self.link.distance_to(lat, lon) / self.cfg['MISSION_SPEED_MS'])
                arrived = self.command(lambda: self.link.goto(lat, lon, alt),
                                       lambda: self.link.distance_to(lat, lon) <= self.cfg['WAYPOINT_RADIUS_M'],
                                       eta * 2 + self.cfg['MISSION_OVERHEAD_S'])
                self.log('arrived %s' % wp['node_id'] if arrived else 'waypoint timeout %s' % wp['node_id'])
                ok += self.wake(mission, uav, wp)
                mission.sensors_ok = ok
                db.session.commit()
            self.command(lambda: self.link.set_mode('RTL'), lambda: self.link.state().get('mode') == 'RTL',
                         self.cfg['MODE_SWITCH_TIMEOUT_S'], airborne=False)
            uav.status = 'returning'
            db.session.commit()
            self.log('rtl')
            home_eta = min(self.cfg['WAYPOINT_ETA_MAX_S'], self.link.distance_to(*self.link.home) / self.cfg['MISSION_SPEED_MS']) \
                if self.link.home[0] else self.cfg['WAYPOINT_ETA_MAX_S']
            if not self.wait(lambda: not self.link.vehicle.armed, home_eta * 2 + self.cfg['LANDING_TIMEOUT_EXTRA_S'],
                             airborne=False):
                raise MissionAbort('did not land within the expected time', action=None)
            self.log('landed')
            self._finish(uav.id, 'completed', None)
        except MissionAbort as abort:
            self._abort(abort)

    def connect(self, uav):
        """The UAV's live link (the fleet keeps one open); waits for it to come up if needed."""
        link = fleet.get(uav.id) or fleet.ensure(self.app, uav)
        if link is None:
            raise MissionAbort('%s is disconnected: connect it on the Drones tab first' % uav.name, action=None)
        end = time.time() + self.cfg['DRONEKIT_CONNECT_TIMEOUT_S']
        while not link.connected:
            if time.time() > end:
                raise MissionAbort('no MAVLink from %s (%s) within %ss' % (uav.name, uav.connection_string,
                                                                          self.cfg['DRONEKIT_CONNECT_TIMEOUT_S']),
                                   action=None)
            time.sleep(self.cfg['MISSION_CHECK_S'])
        return link

    def _abort(self, abort):
        if abort.action and self.link and self.link.vehicle:
            if self.link.connected:
                self.link.ensure_mode(abort.action, self.cfg['MODE_SWITCH_TIMEOUT_S'], self.cfg['MAVLINK_RETRY_S'])
            else:   # no heartbeat: send once anyway; the autopilot's own GCS failsafe also triggers RTL
                with contextlib.suppress(Exception):
                    self.link.set_mode(abort.action)
        mission = db.session.get(Mission, self.mission_id)
        mission.interventions = (mission.interventions or 0) + int(abort.intervention)
        self.log('abort', reason=abort.reason)
        self._finish(mission.uav_id, abort.status, abort.reason, interrupted=True)

    def _finish(self, uav_id, status, reason, interrupted=False):
        mission = db.session.get(Mission, self.mission_id)
        end = utcnow()
        mission.status, mission.end_time, mission.failure_reason = status, end, reason and reason[:255]
        flight = self.flight
        if flight is not None:
            flight = db.session.get(FlightLog, flight.id)
            pts = [p for p in self.path if p.get('lat')]
            dist = sum(haversine(a['lat'], a['lon'], b['lat'], b['lon']) for a, b in pairwise(pts))
            dur = (end - flight.start_time).total_seconds() / 60
            maxa = db.session.query(db.func.max(TelemetryRecord.altitude)).filter(
                TelemetryRecord.uav_id == mission.uav_id, TelemetryRecord.recorded_at >= flight.start_time).scalar()
            battery_end = self.link.state().get('battery_level') if self.link else None
            start = self.battery_start
            flight.end_time, flight.duration_minutes = end, round(dur, 2)
            flight.distance_km, flight.max_altitude = round(dist / 1000, 2), maxa or 0
            flight.avg_speed = round(dist / 1000 / max(dur / 60, 1e-6), 2) if dur > 0 else 0
            flight.battery_end = battery_end
            flight.battery_used = max(0, start - battery_end) if start is not None and battery_end is not None else 0
            flight.waypoints_visited = sum(1 for p in self.path if p['event'].startswith('arrived'))
            flight.sensors_visited = json.dumps([p['event'].split(' ', 1)[1] for p in self.path
                                                 if p['event'].startswith('wake')])
            flight.interrupted = interrupted
            flight.set_path(self.path)
            mission.total_distance_km = mission.total_distance_km or flight.distance_km
            if interrupted:  # flagged so analytics can exclude partial flights
                TelemetryRecord.query.filter(TelemetryRecord.uav_id == mission.uav_id,
                                             TelemetryRecord.recorded_at >= flight.start_time).update(
                    {'status': 'interrupted'}, synchronize_session=False)
        uav = db.session.get(UAV, mission.uav_id)
        if uav:
            uav.status = 'landed' if status == 'completed' else 'idle'
            if flight is not None:
                uav.total_flight_time = (uav.total_flight_time or 0) + flight.duration_minutes
        db.session.commit()
        if status == 'completed':
            notify(mission.user_id, 'Mission Complete', 'Mission "%s": %s/%s sensors collected.' % (
                mission.name, mission.sensors_ok, mission.sensors_targeted), 'success', 'mission')
        else:
            notify(mission.user_id, 'Mission %s' % status.title(), 'Mission "%s": %s' % (mission.name, reason),
                   'warning' if status == 'aborted' else 'error', 'mission')
        db.session.commit()


def start_mission(app, mission_id):
    MissionRunner(app, mission_id).start()
