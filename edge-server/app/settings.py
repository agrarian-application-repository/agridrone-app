"""Web app configuration: every value comes from .env, then secrets.env (later wins; real
environment variables win over both). Nothing has a default in code: a missing setting stops the program.
"""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parent.parent


def env_files(root=ROOT):
    return root / '.env', root / 'secrets.env'


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=env_files(), extra='ignore')

    agd_profile: str
    log_level: str
    # web server
    web_port: int
    gunicorn_threads: int
    gunicorn_timeout_s: int
    gunicorn_keepalive_s: int
    secret_key: str
    cookie_secure: bool
    csrf_time_limit_s: int
    max_request_mb: int
    # database (local PostgreSQL container, or the AGRARIAN testbed data storage)
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str
    db_connect_timeout_s: int
    db_pool_size: int
    db_pool_recycle_s: int
    # first account, created on start-up; owns the provisioned UAVs and sensors
    admin_email: str
    admin_name: str
    admin_password: str
    signup_enabled: bool
    # field link (Pi 5 bridges -> middleware -> this server)
    proxy_api_token: str
    command_ttl_s: int
    command_ack_timeout_s: int
    command_wait_max_s: int
    # fleet: UAV N listens on udpin:0.0.0.0:MAVLINK_BASE_PORT+N and is connected automatically
    uav_sysids: list[int]
    mavlink_base_port: int
    uav_model: str
    fleet_autoconnect: bool
    fleet_scan_s: float
    dronekit_connect_timeout_s: int
    dronekit_wait_ready_s: int
    heartbeat_timeout_s: float
    telemetry_interval_s: float
    telemetry_idle_interval_s: float
    field_file: str
    field_zone: str
    # missions
    mission_altitude_m: int
    mission_altitude_min_m: int
    mission_altitude_max_m: int
    mission_speed_ms: float
    mission_min_battery_pct: int
    battery_rtl_pct: int
    battery_land_pct: int
    battery_pct_per_min: float
    energy_margin: float
    mission_overhead_s: float
    wake_default_s: float
    wake_timeout_s: float
    waypoint_radius_m: float
    waypoint_eta_max_s: float
    preflight_armable_timeout_s: float
    mode_switch_timeout_s: float
    mavlink_retry_s: float
    arm_timeout_s: float
    takeoff_timeout_s: float
    takeoff_alt_fraction: float
    landing_timeout_extra_s: float
    mission_check_s: float
    # edge analytics (plausibility limits, spike steps, 3-sigma baseline, agronomic thresholds)
    valid_temp_min: float
    valid_temp_max: float
    valid_pres_min: float
    valid_pres_max: float
    spike_temp_c: float
    spike_hum_pct: float
    spike_pres_hpa: float
    sigma_min_samples: int
    frost_warning_c: float
    frost_critical_c: float
    heat_c: float
    disease_rh_pct: float
    disease_temp_min_c: float
    disease_temp_max_c: float
    vpd_alert_kpa: float
    storm_drop_hpa: float
    drift_c: float
    drift_window_h: float
    drift_cooldown_h: float
    alert_cooldown_h: float
    no_response_cooldown_h: float
    node_battery_alert_pct: int
    crop_kc: float
    irrigation_high_mm: float
    irrigation_moderate_mm: float
    # sensor-node power budget for the battery-life projection (datasheet values, see .env)
    node_battery_mah: float
    node_sleep_ma: float
    node_rx_ma: float
    node_rx_duty: float
    node_active_ma: float
    node_tx_ma: float
    node_tx_s: float
    node_sample_s: float
    node_visits_per_day: float

    @property
    def database_url(self):
        return URL.create('postgresql+psycopg', self.postgres_user, self.postgres_password, self.postgres_host,
                          self.postgres_port, self.postgres_db,
                          query={'connect_timeout': str(self.db_connect_timeout_s)})

    def flask_config(self):
        """Flask's config: every setting in upper case, plus the Flask/SQLAlchemy keys derived from them."""
        cfg = {k.upper(): v for k, v in self.model_dump().items()}
        cfg.update(
            SQLALCHEMY_DATABASE_URI=self.database_url,
            SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True, 'pool_size': self.db_pool_size,
                                       'pool_recycle': self.db_pool_recycle_s},
            MAX_CONTENT_LENGTH=self.max_request_mb * 2**20,
            SESSION_COOKIE_SECURE=self.cookie_secure, REMEMBER_COOKIE_SECURE=self.cookie_secure,
            SESSION_COOKIE_HTTPONLY=True, REMEMBER_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE='Lax', REMEMBER_COOKIE_SAMESITE='Lax',
            WTF_CSRF_TIME_LIMIT=self.csrf_time_limit_s, WTF_CSRF_SSL_STRICT=self.cookie_secure,
            WTF_CSRF_HEADERS=['X-CSRFToken'], JSON_SORT_KEYS=False)
        return cfg
