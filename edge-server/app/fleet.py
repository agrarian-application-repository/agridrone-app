"""Live MAVLink links: one DroneKit vehicle per UAV, opened automatically and kept for the life of the process.

Each link waits for its UAV's first heartbeat without a time limit and survives link outages (satellite
dropouts, a drone switched off), so a drone appears on the map as soon as its MAVLink reaches this server.
An operator can disconnect a drone (its link is closed and not reopened) and connect it again; a restart of the web
app connects every drone.
"""
import collections
import collections.abc
import contextlib
import logging
import threading
import time

from app import db
from app.geo import haversine
from app.models import UAV, Mission, TelemetryRecord, utcnow

# dronekit 2.9.2 (last release) still uses collections.MutableMapping, removed in Python 3.10
if not hasattr(collections, 'MutableMapping'):
    collections.MutableMapping = collections.abc.MutableMapping

from dronekit import LocationGlobalRelative, Vehicle, VehicleMode  # noqa: E402
from dronekit.mavlink import MAVConnection  # noqa: E402
from pymavlink import mavutil  # noqa: E402

log = logging.getLogger('fleet')
STREAM_HZ = 4            # telemetry rate asked of the autopilot
RECORDED = ('latitude', 'longitude', 'altitude', 'speed', 'heading', 'battery_level', 'battery_voltage',
            'groundspeed', 'mode', 'armed', 'gps_fix_type', 'num_satellites', 'ekf_ok')


class UAVLink:
    """DroneKit connection to one UAV plus the loop that records its telemetry."""

    def __init__(self, app, uav_id, user_id, conn):
        self.app, self.uav_id, self.user_id, self.conn = app, uav_id, user_id, conn
        self.cfg = app.config
        self.vehicle = None
        self.ready = False      # a heartbeat arrived and the vehicle state is loaded
        self.home = (None, None)
        self.closed = False
        self.error = None
        self.position_at = self.streams_asked_at = 0.0   # time.monotonic() of the last position / stream request

    # -- connection --
    def run(self):
        """Open, record until closed; on any failure release the port and start over."""
        while not self.closed:
            try:
                self.open()
                self.recover_orphan()
                self.record()
            except Exception as e:  # APIException, wait_ready timeout, socket errors
                self.error = str(e)
                if not self.closed:
                    log.warning('UAV %s link (%s): %s; retrying', self.uav_id, self.conn, e)
                self._close_vehicle()
                time.sleep(self.cfg['FLEET_SCAN_S'])

    def open(self):
        # heartbeat_timeout=0: wait for the first heartbeat as long as it takes and never drop the link afterwards
        vehicle = Vehicle(MAVConnection(self.conn, source_system=255))
        self.vehicle = vehicle
        vehicle.initialize(rate=STREAM_HZ, heartbeat_timeout=0)
        vehicle.wait_ready('gps_0', 'armed', 'mode', 'attitude', timeout=self.cfg['DRONEKIT_WAIT_READY_S'])

        @vehicle.on_message('HOME_POSITION')
        def _home(_, name, m):
            self.home = (m.latitude / 1e7, m.longitude / 1e7)

        @vehicle.on_message('GLOBAL_POSITION_INT')
        def _position(*_):
            self.position_at = time.monotonic()

        loc = vehicle.location.global_relative_frame
        if not vehicle.armed and loc.lat:
            self.home = (loc.lat, loc.lon)
        self.ask_home()
        self.ready, self.error = True, None
        log.info('UAV %s connected on %s', self.uav_id, self.conn)

    def ask_home(self):
        self.vehicle.send_mavlink(self.vehicle.message_factory.command_long_encode(
            0, 0, mavutil.mavlink.MAV_CMD_GET_HOME_POSITION, 0, 0, 0, 0, 0, 0, 0, 0))

    def keep_streams(self):
        """DroneKit asks for the telemetry streams once, when the link opens. When heartbeats arrive but positions do
        not (the autopilot rebooted, or the request was lost on the satellite link), ask again, with the home
        position, every MAVLINK_RETRY_S."""
        now, every = time.monotonic(), self.cfg['MAVLINK_RETRY_S']
        if self.connected and now - self.position_at > every and now - self.streams_asked_at > every:
            self.vehicle._master.mav.request_data_stream_send(0, 0, mavutil.mavlink.MAV_DATA_STREAM_ALL, STREAM_HZ, 1)
            self.ask_home()
            self.streams_asked_at = now
            log.info('UAV %s: no position from a live autopilot; telemetry streams requested again', self.uav_id)

    def recover_orphan(self):
        """A drone in GUIDED with no mission of ours (the server restarted mid-flight) is sent home."""
        s = self.state()
        if not (s.get('armed') and s.get('mode') == 'GUIDED'):
            return
        with self.app.app_context():
            try:
                flying = Mission.query.filter_by(uav_id=self.uav_id, status='in_progress').first()
            finally:
                db.session.remove()
        if not flying:
            log.warning('UAV %s is flying in GUIDED without a mission: returning it to launch', self.uav_id)
            self.ensure_mode('RTL', self.cfg['MODE_SWITCH_TIMEOUT_S'], self.cfg['MAVLINK_RETRY_S'])

    def _close_vehicle(self):
        self.ready = False
        v, self.vehicle = self.vehicle, None
        if v:
            with contextlib.suppress(Exception):   # the link may already be gone
                v.close()

    def close(self):
        self.closed = True
        self._close_vehicle()

    @property
    def connected(self):
        v = self.vehicle
        return (self.ready and bool(v) and v._handler._alive and v.last_heartbeat is not None
                and v.last_heartbeat < self.cfg['HEARTBEAT_TIMEOUT_S'])

    def state(self):
        v = self.vehicle
        if not v or not self.connected:
            return {}
        loc, bat, gps = v.location.global_relative_frame, v.battery, v.gps_0
        # a position only with a GPS fix: before it the autopilot reports 0, 0 (off the coast of Africa)
        fixed = bool(gps and (gps.fix_type or 0) >= 2 and loc.lat is not None and loc.lon is not None
                     and (loc.lat, loc.lon) != (0, 0))
        return {'latitude': loc.lat if fixed else None, 'longitude': loc.lon if fixed else None, 'altitude': loc.alt,
                'speed': v.groundspeed or 0, 'groundspeed': v.groundspeed or 0, 'heading': v.heading or 0,
                'battery_level': int(bat.level) if bat and bat.level is not None else None,
                'battery_voltage': bat.voltage if bat else None,
                'mode': v.mode.name if v.mode else None, 'armed': bool(v.armed),
                'ekf_ok': bool(getattr(v, 'ekf_ok', False)), 'is_armable': bool(v.is_armable),
                'gps_fix_type': gps.fix_type if gps else 0, 'num_satellites': gps.satellites_visible if gps else 0,
                'heartbeat_age_s': round(v.last_heartbeat, 1), 'home_lat': self.home[0], 'home_lon': self.home[1]}

    # -- telemetry recorder --
    def record(self):
        """Telemetry rows every TELEMETRY_INTERVAL_S in flight, every TELEMETRY_IDLE_INTERVAL_S on the ground."""
        last = 0.0
        with self.app.app_context():
            try:
                while not self.closed and self.vehicle and self.vehicle._handler._alive:
                    self.keep_streams()
                    s = self.state()
                    due = self.cfg['TELEMETRY_INTERVAL_S'] if s.get('armed') else self.cfg['TELEMETRY_IDLE_INTERVAL_S']
                    if s and time.time() - last >= due:
                        try:
                            self.save(s)
                        except Exception as e:  # a database hiccup must not drop the drone's link
                            db.session.rollback()
                            log.warning('UAV %s telemetry not stored: %s', self.uav_id, e)
                        last = time.time()
                    time.sleep(self.cfg['TELEMETRY_INTERVAL_S'])
            finally:
                db.session.remove()

    def save(self, s):
        uav = db.session.get(UAV, self.uav_id)
        if uav is None:
            self.close()
            return
        db.session.add(TelemetryRecord(user_id=self.user_id, uav_id=self.uav_id, source='dronekit',
                                       **{k: s.get(k) for k in RECORDED}))
        if s.get('latitude'):
            uav.latitude, uav.longitude = s['latitude'], s['longitude']
        uav.altitude, uav.speed, uav.heading = s.get('altitude'), s.get('speed'), s.get('heading')
        if s.get('battery_level') is not None:
            uav.battery_level = s['battery_level']
        if self.home[0]:
            uav.home_lat, uav.home_lon = self.home
        uav.is_connected, uav.last_seen_at = True, utcnow()
        db.session.commit()

    # -- commands --
    def set_mode(self, name):
        self.vehicle.mode = VehicleMode(name)

    def ensure_mode(self, name, timeout, every):
        """Send a mode change again every `every` s until the autopilot reports it (lost packets on the
        satellite link); True when the mode is reached within `timeout`."""
        end = time.time() + timeout
        while time.time() < end and self.vehicle:
            try:
                if self.state().get('mode') == name:
                    return True
                self.set_mode(name)
            except Exception as e:
                log.warning('UAV %s: mode %s: %s', self.uav_id, name, e)
            time.sleep(min(every, max(0.0, end - time.time())))
        return self.state().get('mode') == name

    def goto(self, lat, lon, alt):
        self.vehicle.simple_goto(LocationGlobalRelative(lat, lon, alt))

    def distance_to(self, lat, lon):
        loc = self.vehicle.location.global_relative_frame
        return haversine(loc.lat, loc.lon, lat, lon) if loc.lat is not None else float('inf')


class Fleet:
    """All UAV links, keyed by UAV id (gunicorn runs one worker, so this is the only copy)."""

    def __init__(self):
        self.links = {}
        self.off = set()          # UAV ids the operator disconnected: no link until they are connected again
        self.lock = threading.Lock()

    def get(self, uav_id):
        return self.links.get(uav_id)

    def is_connected(self, uav_id):
        link = self.links.get(uav_id)
        return bool(link and link.connected)

    def state(self, uav_id):
        link = self.links.get(uav_id)
        return link.state() if link else {}

    def is_off(self, uav_id):
        return uav_id in self.off

    def link_state(self, uav_id):
        """'disconnected' (by the operator), 'connected' (heartbeats arriving) or 'waiting' (link open, no MAVLink)."""
        return 'disconnected' if uav_id in self.off else 'connected' if self.is_connected(uav_id) else 'waiting'

    def disconnect(self, uav_id):
        """Close the UAV's link and keep it closed (the scan does not reopen it)."""
        with self.lock:
            self.off.add(uav_id)
            link = self.links.pop(uav_id, None)
        if link:
            link.close()
        log.info('UAV %s disconnected by the operator', uav_id)

    def connect(self, app, uav):
        """Open the UAV's link again after a disconnect (or now, instead of at the next scan)."""
        with self.lock:
            self.off.discard(uav.id)
        log.info('UAV %s connect requested by the operator', uav.id)
        return self.ensure(app, uav)

    def ensure(self, app, uav):
        """Start a link for this UAV, or restart it when its connection string changed."""
        with self.lock:
            if uav.id in self.off:
                return None
            link = self.links.get(uav.id)
            if link and link.conn == uav.connection_string:
                return link
            if link:
                link.close()
            link = self.links[uav.id] = UAVLink(app, uav.id, uav.user_id, uav.connection_string)
        threading.Thread(target=link.run, daemon=True, name='uav-%d' % uav.id).start()
        return link

    def drop(self, uav_id):
        with self.lock:
            link = self.links.pop(uav_id, None)
        if link:
            link.close()

    def start(self, app):
        """Keep a link open for every UAV in the database (new, edited and deleted UAVs are picked up)."""
        def scan():
            with app.app_context():
                while True:
                    try:
                        uavs = {u.id: u for u in UAV.query.filter(UAV.connection_string.isnot(None))}
                        for uav in uavs.values():
                            self.ensure(app, uav)
                        for uav_id in set(self.links) - set(uavs):
                            self.drop(uav_id)
                        UAV.query.filter(UAV.id.notin_([i for i in uavs if self.is_connected(i)])).update(
                            {'is_connected': False}, synchronize_session=False)
                        db.session.commit()
                    except Exception:
                        db.session.rollback()
                        log.exception('fleet scan failed')
                    finally:
                        db.session.remove()
                    time.sleep(app.config['FLEET_SCAN_S'])
        threading.Thread(target=scan, daemon=True, name='fleet').start()


fleet = Fleet()
