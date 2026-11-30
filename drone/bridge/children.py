"""External programs the Pi 5 runs next to the bridge: MAVProxy and, until the airframe's flight controller is wired,
the ArduCopter autopilot on the Pi itself."""
import logging
import shlex
import subprocess
import threading
import time

log = logging.getLogger("children")


class Child:
    """Keeps one program running: restarts it whenever it exits, reports its state for the heartbeat."""

    def __init__(self, name, argv, restart_s, cwd=None):
        self.name, self.argv, self.restart_s, self.cwd = name, argv, restart_s, cwd
        self.proc = None
        self.restarts = 0

    def start(self):
        threading.Thread(target=self._run, daemon=True, name=self.name).start()
        return self

    def _run(self):
        while True:
            log.info("starting %s: %s", self.name, shlex.join(self.argv))
            self.proc = subprocess.Popen(self.argv, cwd=self.cwd)
            code = self.proc.wait()
            self.restarts += 1
            log.warning("%s exited with %s; restarting in %ss", self.name, code, self.restart_s)
            time.sleep(self.restart_s)

    def status(self):
        return {"running": bool(self.proc and self.proc.poll() is None), "restarts": self.restarts}


def mavproxy(cfg):
    """Forward the flight controller to the middleware (one UDP port per drone)."""
    argv = ["mavproxy.py", *shlex.split(cfg.mavproxy_options), "--master=" + cfg.fc_master,
            "--out=udp:%s:%d" % (cfg.middleware_host, cfg.middleware_mavlink_port)]
    return Child("mavproxy", argv, cfg.child_restart_s)


def autopilot(cfg):
    """ArduCopter 4.6.3 on the Pi (ArduPilot's prebuilt Linux binary with its built-in quadcopter model); serial0 =
    tcp:5760, where MAVProxy connects; serial1 = tcp:5762."""
    argv = [cfg.autopilot_binary, "--model", "+", "--speedup", str(cfg.autopilot_speedup), "-I0",
            "--sysid", str(cfg.uav_sysid), "--home", cfg.autopilot_home, "--defaults", cfg.autopilot_params]
    workdir = cfg.data_dir / "autopilot"   # the autopilot keeps its parameters (eeprom.bin) and logs here
    workdir.mkdir(parents=True, exist_ok=True)
    return Child("autopilot", argv, cfg.child_restart_s, cwd=workdir)


def for_settings(cfg):
    return ([autopilot(cfg)] if cfg.autopilot_enabled else []) + [mavproxy(cfg)]
