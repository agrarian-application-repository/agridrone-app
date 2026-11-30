"""python -m bridge: the autopilot on the Pi (optional) + MAVProxy + receiver-Pico bridge, served by waitress."""
import logging

import waitress

from bridge import children
from bridge.app import Bridge, create_app
from bridge.settings import Settings


def main():
    cfg = Settings()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("bridge").info("profile %s, UAV %d, middleware %s, flight controller %s", cfg.agd_profile,
                                     cfg.uav_sysid, cfg.middleware_url, cfg.fc_master)
    procs = [c.start() for c in children.for_settings(cfg)]
    bridge = Bridge(cfg, procs).start()
    waitress.serve(create_app(bridge), host="0.0.0.0", port=cfg.bridge_port, threads=cfg.bridge_threads,
                   ident="agridrone-pi5")


if __name__ == "__main__":
    main()
