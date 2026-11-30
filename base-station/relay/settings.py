"""Middleware configuration: every value comes from .env, then secrets.env (later wins; real
environment variables win over both). Nothing has a default in code: a missing setting stops the program.
"""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


def env_files(root=ROOT):
    return root / ".env", root / "secrets.env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=env_files(), extra="ignore")

    agd_profile: str
    log_level: str
    middleware_id: str
    relay_port: int
    relay_threads: int
    data_dir: Path
    proxy_api_token: str
    # edge server (web app) on the other side of the satellite link
    edge_host: str
    edge_http_port: int
    edge_timeout_s: float
    uplink_batch: int
    uplink_linger_s: float
    uplink_rate: float
    uplink_backoff_max_s: float
    compression_level: int
    command_wait_s: int
    command_retry_s: float
    heartbeat_s: float
    # Pi 5 bridges in the field
    bridge_timeout_s: float
    bridge_fast_heartbeat_s: float   # heartbeat interval asked of a bridge while it has wakes pending ...
    bridge_fast_window_s: float      # ... and for this long after its last one
    wake_delivery_timeout_s: float   # a wake its bridge has not confirmed by then is reported failed to the edge
    # MAVLink relays (one MAVProxy per drone)
    uav_sysids: list[int]
    field_mavlink_base_port: int
    edge_mavlink_base_port: int
    mavproxy_options: str
    child_restart_s: float

    @property
    def edge_url(self):
        return "http://%s:%d" % (self.edge_host, self.edge_http_port)
