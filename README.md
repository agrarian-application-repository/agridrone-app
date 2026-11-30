## AgriDrone

AgriDrone collects field data where there is no mobile coverage. A drone flies over low-power ground sensor nodes, wakes each one over LoRa, collects the readings it has logged, and the data travels over the AGRARIAN GEO satellite link to the web application, which validates and analyses it, raises alerts and stores it in the AGRARIAN data storage.
The application is designed for testbed 1 and for the precision-agriculture field-data collection use case. It was developed by Zorzos Projects.

### Node Type
Edge (Raspberry Pi 5 on the drone, middleware on the testbed terminal, web application on the testbed gateway).

### Application Objective
Collect temperature, humidity and environmental readings from ground sensor nodes that have no network connectivity, using a drone as a mobile relay, and deliver the data over the AGRARIAN GEO satellite link to a web application that validates, analyses and alerts on the readings.

### Use Case Description
In areas without mobile coverage, ground sensor nodes log environmental readings. When a mission is started from the web application, the drone takes off autonomously, flies to each node, wakes it over LoRa, collects its backlog of readings, and returns. The readings travel from the drone through a store-and-forward middleware over the testbed's GEO satellite path to the web application, which validates them, runs anomaly detection (water stress, heat waves, disease risk), raises alerts and stores the data.

### Use instructions
See the full deployment and usage guide in [edge-server/README.md](edge-server/README.md). In summary:

1. Bring up the testbed VPN on the Pi 5.
2. Load the field data into the AGRARIAN data storage (from the gateway).
3. Deploy the gateway (web app): `docker compose pull && docker compose up -d` in `edge-server/`.
4. Deploy the terminal (middleware): `docker compose up -d --build` in `base-station/`.
5. Deploy the Pi 5 (drone): `docker compose up -d --build` in `drone/`.
6. Open `http://10.160.101.185:5000`, sign in, create and start a mission.

The application produces: validated sensor readings, anomaly-detection alerts, mission logs, telemetry, and KPI metrics. All output is visible in the web application and exportable as CSV.

### Folder contents

| Path | Content |
|------|---------|
| `edge-server/` | Flask web app, DroneKit fleet, missions, edge analytics, KPIs, schema migrations (Alembic). See [edge-server/README.md](edge-server/README.md) for the full guide |
| `base-station/` | Store-and-forward relay over the satellite and one MAVProxy per drone |
| `drone/` | Pi 5 bridge to the receiver Pico, MAVProxy, and flight controller configuration |
| `drone/firmware/` | MicroPython for the two Picos (ground node, receiver); see [drone/firmware/README.md](drone/firmware/README.md) |
| `docs/` | [ARCHITECTURE.md](docs/ARCHITECTURE.md) and [API.md](docs/API.md) |
| `.github/workflows/ci.yml` | Builds and pushes the three Docker images |

### License

MIT, see [LICENSE](LICENSE).
