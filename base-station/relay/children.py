"""MAVProxy relays the middleware runs next to the data relay: one per drone."""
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


def mavproxies(cfg):
    """Drone N: udpin on FIELD_MAVLINK_BASE_PORT+N (from its Pi 5) -> EDGE_HOST:EDGE_MAVLINK_BASE_PORT+N (DroneKit)."""
    return [Child("mavproxy-uav%d" % n, ["mavproxy.py", *shlex.split(cfg.mavproxy_options),
                                         "--master=udpin:0.0.0.0:%d" % (cfg.field_mavlink_base_port + n),
                                         "--out=udp:%s:%d" % (cfg.edge_host, cfg.edge_mavlink_base_port + n)],
                  cfg.child_restart_s) for n in cfg.uav_sysids]

