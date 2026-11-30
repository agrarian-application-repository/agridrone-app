"""python -m relay: MAVProxy relay per drone + the data relay, served by waitress."""
import logging

import waitress

from relay import children
from relay.app import Relay, create_app
from relay.settings import Settings


def main():
    cfg = Settings()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("middleware").info("profile %s, %s, edge %s, UAVs %s", cfg.agd_profile, cfg.middleware_id,
                                         cfg.edge_url, cfg.uav_sysids)
    procs = [c.start() for c in children.mavproxies(cfg)]
    relay = Relay(cfg, procs).start()
    waitress.serve(create_app(relay), host="0.0.0.0", port=cfg.relay_port, threads=cfg.relay_threads,
                   ident="agridrone-middleware")


if __name__ == "__main__":
    main()
