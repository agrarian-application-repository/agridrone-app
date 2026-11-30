import json
from datetime import datetime, timezone

from flask_login import UserMixin

from app import db, login_manager


def utcnow():
    """Naive UTC timestamp (the database stores UTC; the API appends 'Z')."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt):
    return dt.isoformat() + 'Z' if dt else None


class Serializer:
    """to_dict() from the mapped columns (datetimes as ISO-8601 UTC); `hidden` columns are left out."""
    hidden = ()

    def to_dict(self):
        return {c.key: iso(v) if isinstance(v := getattr(self, c.key), datetime) else v
                for c in db.inspect(type(self)).column_attrs if c.key not in self.hidden}


# ======================================================================
# User
# ======================================================================
class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    theme = db.Column(db.String(10), default='light')
    created_at = db.Column(db.DateTime, default=utcnow)

    sensors = db.relationship('Sensor', backref='owner', lazy='dynamic')
    uavs = db.relationship('UAV', backref='owner', lazy='dynamic')
    missions = db.relationship('Mission', backref='owner', lazy='dynamic')
    notifications = db.relationship('Notification', backref='user', lazy='dynamic', cascade='all, delete-orphan')
    telemetry_records = db.relationship('TelemetryRecord', backref='user', lazy='dynamic', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<User {self.email}>'


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ======================================================================
# Sensor — ground node in the field
# ======================================================================
class Sensor(Serializer, db.Model):
    __tablename__ = 'sensors'
    hidden = ('user_id',)
    __table_args__ = (db.UniqueConstraint('user_id', 'node_id', name='uq_sensor_node'),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    node_id = db.Column(db.String(16), index=True)  # LoRa node id in the node's sensor_config.json
    sensor_type = db.Column(db.String(50), nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    field_zone = db.Column(db.String(50))
    battery_level = db.Column(db.Integer)
    battery_mv = db.Column(db.Integer)
    status = db.Column(db.String(20), default='active')
    last_seen_at = db.Column(db.DateTime)
    last_rssi = db.Column(db.Float)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    readings = db.relationship('SensorReading', backref='sensor', lazy='dynamic', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<Sensor {self.name}>'


class SensorReading(Serializer, db.Model):
    __tablename__ = 'sensor_readings'
    hidden = ('sampled_at', 'uav_id')

    id = db.Column(db.Integer, primary_key=True)
    sensor_id = db.Column(db.Integer, db.ForeignKey('sensors.id'), nullable=False, index=True)
    quality = db.Column(db.String(20), default='good')   # good | suspect | invalid
    flags = db.Column(db.String(120))                      # e.g. "range:pressure,anomaly:temperature"
    temperature = db.Column(db.Float, nullable=True)
    humidity = db.Column(db.Float, nullable=True)
    pressure = db.Column(db.Float, nullable=True)
    recorded_at = db.Column(db.DateTime, default=utcnow, index=True)  # sampled_at, or collected_at if unknown
    sampled_at = db.Column(db.DateTime)      # node clock (synced by the drone); NULL if unknown
    collected_at = db.Column(db.DateTime)    # when the drone received it over LoRa
    ingested_at = db.Column(db.DateTime, default=utcnow)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'))


# ======================================================================
# UAV — managed via DroneKit
# ======================================================================
class UAV(Serializer, db.Model):
    __tablename__ = 'uavs'
    hidden = ('user_id',)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    model = db.Column(db.String(120))
    mavlink_sysid = db.Column(db.Integer, index=True)  # SYSID_THISMAV; also the Pi 5 bridge's UAV_SYSID
    status = db.Column(db.String(30), default='idle')  # idle, armed, flying, returning, landed
    battery_level = db.Column(db.Integer)              # last reported; unknown until its first telemetry
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    altitude = db.Column(db.Float, default=0)
    speed = db.Column(db.Float, default=0)
    heading = db.Column(db.Integer, default=0)
    connection_string = db.Column(db.String(255))
    is_connected = db.Column(db.Boolean, default=False)
    last_seen_at = db.Column(db.DateTime)              # last telemetry recorded from its live link
    total_flight_time = db.Column(db.Float, default=0)
    home_lat = db.Column(db.Float)
    home_lon = db.Column(db.Float)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    flights = db.relationship('FlightLog', backref='uav', lazy='dynamic', cascade='all, delete-orphan')
    telemetry_records = db.relationship('TelemetryRecord', backref='uav', lazy='dynamic', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<UAV {self.name}>'


# ======================================================================
# Flight Log — records from each mission flight
# ======================================================================
class FlightLog(Serializer, db.Model):
    __tablename__ = 'flight_logs'
    hidden = ('path_json',)

    id = db.Column(db.Integer, primary_key=True)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'), nullable=False)
    mission_id = db.Column(db.Integer, db.ForeignKey('missions.id'), nullable=True)
    start_time = db.Column(db.DateTime, default=utcnow)
    end_time = db.Column(db.DateTime)
    duration_minutes = db.Column(db.Float, default=0)
    distance_km = db.Column(db.Float, default=0)
    max_altitude = db.Column(db.Float, default=0)
    avg_speed = db.Column(db.Float, default=0)
    battery_used = db.Column(db.Integer, default=0)
    battery_end = db.Column(db.Integer)
    waypoints_visited = db.Column(db.Integer, default=0)
    sensors_visited = db.Column(db.Text)  # JSON list of sensor IDs
    interrupted = db.Column(db.Boolean, default=False)  # telemetry of interrupted flights is excluded from stats
    path_json = db.Column(db.Text)  # JSON array of {lat, lon, alt, ts, event}

    def get_path(self):
        return json.loads(self.path_json) if self.path_json else []

    def set_path(self, path):
        self.path_json = json.dumps(path)


# ======================================================================
# Mission — flight over the sensor field
# ======================================================================
class Mission(Serializer, db.Model):
    __tablename__ = 'missions'
    hidden = ('waypoints_json', 'optimized_route_json', 'abort_requested', 'user_id')

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    status = db.Column(db.String(30), default='scheduled')  # scheduled, in_progress, completed, failed, aborted
    priority = db.Column(db.String(20), default='medium')
    start_time = db.Column(db.DateTime)
    end_time = db.Column(db.DateTime)
    altitude = db.Column(db.Integer, default=30)
    coverage_area_ha = db.Column(db.Float, default=0)
    target_sensor_ids = db.Column(db.Text)  # comma-separated sensor IDs
    waypoints_json = db.Column(db.Text)  # JSON array of waypoints
    optimized_route_json = db.Column(db.Text)  # TSP optimised route (HOME first)
    total_distance_km = db.Column(db.Float, default=0)
    notes = db.Column(db.Text)
    abort_requested = db.Column(db.Boolean, default=False)
    interventions = db.Column(db.Integer, default=0)  # manual commands / pilot takeovers during the flight
    failure_reason = db.Column(db.String(255))
    sensors_ok = db.Column(db.Integer)
    sensors_targeted = db.Column(db.Integer)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    flight_logs = db.relationship('FlightLog', backref='mission', lazy='dynamic')

    def get_waypoints(self):
        return json.loads(self.waypoints_json) if self.waypoints_json else []

    def set_waypoints(self, wps):
        self.waypoints_json = json.dumps(wps)

    def get_optimized_route(self):
        return json.loads(self.optimized_route_json) if self.optimized_route_json else None

    def set_optimized_route(self, route):
        self.optimized_route_json = json.dumps(route)

    def __repr__(self):
        return f'<Mission {self.name}>'


# ======================================================================
# Notification
# ======================================================================
def notify(user_id, title, message, level='info', source='system', event_key=None):
    """Queue a user notification (the caller commits)."""
    note = Notification(user_id=user_id, title=title, message=message, level=level, source=source, event_key=event_key)
    db.session.add(note)
    return note


class Notification(Serializer, db.Model):
    __tablename__ = 'notifications'
    hidden = ('user_id',)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    level = db.Column(db.String(20), default='info')
    source = db.Column(db.String(50), default='system')
    event_key = db.Column(db.String(120), index=True)
    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


# ======================================================================
# Telemetry Record — from DroneKit
# ======================================================================
class TelemetryRecord(Serializer, db.Model):
    __tablename__ = 'telemetry_records'
    hidden = ('user_id',)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'), nullable=True, index=True)
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    altitude = db.Column(db.Float, default=0)
    speed = db.Column(db.Float, default=0)
    heading = db.Column(db.Integer, default=0)
    battery_level = db.Column(db.Integer)
    battery_voltage = db.Column(db.Float)
    groundspeed = db.Column(db.Float)
    gps_fix_type = db.Column(db.Integer)
    num_satellites = db.Column(db.Integer)
    ekf_ok = db.Column(db.Boolean)
    mode = db.Column(db.String(30))
    armed = db.Column(db.Boolean)
    status = db.Column(db.String(30), default='active')  # 'interrupted' for flights that failed
    source = db.Column(db.String(50), default='dronekit')
    recorded_at = db.Column(db.DateTime, default=utcnow, index=True)


# ======================================================================
# Field link: wake commands, LoRa sessions, satellite batches, heartbeats
# ======================================================================
class Command(Serializer, db.Model):
    """Command for a drone's Pi 5 bridge, fetched by the middleware (long-poll)."""
    __tablename__ = 'commands'

    id = db.Column(db.Integer, primary_key=True)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'), nullable=False)
    mission_id = db.Column(db.Integer, db.ForeignKey('missions.id'))
    sensor_id = db.Column(db.Integer, db.ForeignKey('sensors.id'))
    kind = db.Column(db.String(20), default='wake')
    node_id = db.Column(db.String(16))
    status = db.Column(db.String(20), default='pending', index=True)  # pending, sent, delivered, done, failed, expired
    detail = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=utcnow)
    sent_at = db.Column(db.DateTime)
    acked_at = db.Column(db.DateTime)
    done_at = db.Column(db.DateTime)

    uav = db.relationship('UAV')


class WakeSession(Serializer, db.Model):
    """Outcome of one LoRa wake/collect session reported by a Pi 5 bridge."""
    __tablename__ = 'wake_sessions'
    hidden = ('event_id',)

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(64), unique=True)
    uav_id = db.Column(db.Integer, db.ForeignKey('uavs.id'))
    sensor_id = db.Column(db.Integer, db.ForeignKey('sensors.id'))
    mission_id = db.Column(db.Integer, db.ForeignKey('missions.id'), index=True)
    command_id = db.Column(db.Integer, db.ForeignKey('commands.id'), index=True)
    node_id = db.Column(db.String(16))
    status = db.Column(db.String(20))  # ok, partial, no_response, duty_cycle, pico_offline, pico_timeout
    attempts = db.Column(db.Integer)
    records = db.Column(db.Integer)
    rssi = db.Column(db.Float)
    snr = db.Column(db.Float)
    started_at = db.Column(db.DateTime)
    finished_at = db.Column(db.DateTime, index=True)


class ProcessedEvent(db.Model):
    """Event ids already ingested: retries over the satellite link are idempotent."""
    __tablename__ = 'processed_events'

    id = db.Column(db.String(64), primary_key=True)
    received_at = db.Column(db.DateTime, default=utcnow, index=True)


class UplinkBatch(db.Model):
    """One middleware -> edge batch; sequence gaps measure satellite delivery."""
    __tablename__ = 'uplink_batches'
    __table_args__ = (db.UniqueConstraint('middleware', 'epoch', 'seq', name='uq_uplink_seq'),)

    id = db.Column(db.Integer, primary_key=True)
    middleware = db.Column(db.String(64), index=True)
    epoch = db.Column(db.BigInteger)
    seq = db.Column(db.Integer)
    events = db.Column(db.Integer)
    wire_bytes = db.Column(db.Integer)
    sent_at = db.Column(db.DateTime)
    received_at = db.Column(db.DateTime, default=utcnow, index=True)
    processing_ms = db.Column(db.Float)


class Heartbeat(db.Model):
    """Minutes in which a component was seen alive (uptime KPI)."""
    __tablename__ = 'heartbeats'
    __table_args__ = (db.UniqueConstraint('component', 'minute', name='uq_heartbeat_minute'),)

    id = db.Column(db.Integer, primary_key=True)
    component = db.Column(db.String(64), index=True)
    minute = db.Column(db.DateTime, index=True)


class ComponentStatus(db.Model):
    """Latest status document of the middleware and each Pi 5 bridge."""
    __tablename__ = 'component_status'

    component = db.Column(db.String(64), primary_key=True)
    updated_at = db.Column(db.DateTime, default=utcnow)
    status_json = db.Column(db.Text)

    def to_dict(self):
        return {'component': self.component, 'updated_at': iso(self.updated_at),
                'status': json.loads(self.status_json or '{}')}


# ======================================================================
# Analytics: alerts with user feedback, ratings
# ======================================================================
class Alert(Serializer, db.Model):
    __tablename__ = 'alerts'
    hidden = ('user_id', 'feedback_at')

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    sensor_id = db.Column(db.Integer, db.ForeignKey('sensors.id'))
    kind = db.Column(db.String(30))       # frost, heat, disease, vpd, storm, anomaly, drift, battery, sensor_fault, no_response
    severity = db.Column(db.String(20))   # info, warning, critical
    message = db.Column(db.String(300))
    value = db.Column(db.Float)
    recommendation = db.Column(db.String(300))
    feedback = db.Column(db.String(20))   # NULL, 'valid', 'false_alarm'
    feedback_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class Feedback(db.Model):
    """User rating of the data visualisation (KPI target > 4.3 / 5)."""
    __tablename__ = 'feedback'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    page = db.Column(db.String(40))
    comment = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=utcnow)
