"""Pi 5 configuration: every value comes from .env, then secrets.env (later wins; real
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
    # this drone
    uav_sysid: int
    bridge_id: str
    bridge_port: int
    bridge_threads: int
    data_dir: Path
    # receiver Pico on USB: "auto" finds it by USB vendor id, or any pyserial URL (/dev/..., socket://host:port)
    pico_serial_port: str
    pico_usb_vid: str
    pico_baud: int
    pico_reconnect_s: float
    pico_stale_s: float
    # base-station middleware
    middleware_host: str
    middleware_http_port: int
    middleware_mavlink_port: int
    proxy_api_token: str
    upload_batch: int
    upload_timeout_s: float
    upload_backoff_max_s: float
    heartbeat_s: float
    heartbeat_timeout_s: float
    # LoRa wake sessions
    wake_attempts: int
    wake_tx_timeout_s: float
    wake_reply_s: float
    data_idle_s: float
    wake_dedupe_s: float
    # MAVLink: flight controller (or the autopilot below) -> MAVProxy -> middleware
    fc_master: str
    mavproxy_options: str
    # ArduCopter on this Pi, the flight controller until the airframe's own is wired (FC_MASTER=tcp:127.0.0.1:5760)
    autopilot_enabled: bool
    autopilot_binary: str
    autopilot_params: str
    autopilot_home: str
    autopilot_speedup: int
    child_restart_s: float

    @property
    def middleware_url(self):
        return "http://%s:%d" % (self.middleware_host, self.middleware_http_port)
