# How AgriDrone works

What each part does and how it is configured on the AGRARIAN testbed. Deployment: [README.md](../README.md);
every API: [API.md](API.md); the Picos: [drone/firmware/README.md](../drone/firmware/README.md).

## 1. The system

```
 FIELD                 DRONE                                         TERMINAL                      GATEWAY
 LoRa 869.525 MHz                                                    10.160.101.187 / 192.168.2.2  10.160.101.185 / 192.168.1.2
┌──────────────┐ WAKE ┌──────────────┐ USB ┌────────────────────────┐ HTTP ┌─────────────────────┐ sat ┌──────────────────────┐
│ ground node  │◄─────│ receiver     │─────│ Pi 5 (VPN 10.0.160.72) │─────►│ middleware          │────►│ web app              │
│ Pico 2 W     │─────►│ Pico 2 W     │     │  bridge                │      │  relay: queue,      │     │  Flask, DroneKit,    │
│ SX1262       │ DATA │ SX1262       │     │  MAVProxy ◄── flight   │ UDP  │  compression        │◄───►│  edge analytics      │
│ BME280       │ ACK  └──────────────┘     │  controller            │◄────►│  MAVProxy per drone │     └──────────┬───────────┘
└──────────────┘                           └────────────────────────┘      └─────────────────────┘                │
                                                                                 AGRARIAN data storage 10.160.101.65 (PostgreSQL)
```

| Flow | Path |
|------|------|
| Sensor data | node backlog → LoRa DATA, each packet acknowledged → receiver Pico → USB JSON lines → Pi 5 bridge (SQLite outbox) → middleware (SQLite queue) → compressed batch over the satellite → web app: validation, anomaly flags, alerts → data storage |
| Telemetry and control (MAVLink) | flight controller → Pi 5 MAVProxy → UDP 14551 → middleware MAVProxy → UDP 14651 → DroneKit in the web app, and back |
| Wake command | mission runner → command row → middleware long-polls the web app → answer to the Pi 5 bridge's next heartbeat (every second while wakes are under way) → receiver Pico → LoRa WAKE with a 256-symbol preamble |

Every connection is opened from the field side: the Pi 5 connects to the middleware (through the testbed VPN, which
lets it connect out but nothing connect in), and the middleware connects to the web app across the satellite. Neither
the web app nor the middleware ever needs a route back.

## 2. The parts

### Ground node and receiver (`drone/firmware/`, MicroPython on Pico 2 W)

The ground node samples the BME280 every 15 minutes (the average of 3 conversions) into a flash "black box": an
upload queue plus a rotating CSV log. Its SX1262 listens on its own in RX duty-cycle mode (37 ms every 1.05 s), and
with `low_power` the Pico sleeps in between.

A WAKE from the drone carries the session id and UTC time. The node syncs its clock, takes a fresh reading and
sends its backlog in binary DATA packets (20 records each). Every packet is acknowledged, and a record is deleted
only after its ACK. The receiver forwards each packet to the Pi 5 once, even when a lost ACK makes the node send it
again. Both boards respect the EU 10 % duty cycle of the 869.4–869.65 MHz sub-band, where 22 dBm is legal.

### Pi 5 on the drone (`drone/`, one container)

- **Bridge**: finds the receiver Pico by its USB vendor id, runs wake sessions (WAKE up to `WAKE_ATTEMPTS` times,
  then the backlog), queues every event on disk and pushes it to the middleware with retries, and sends a heartbeat
  with its own, the Pico's and its programs' state. Wake commands arrive in the heartbeat answers.
- **MAVProxy**: forwards the flight controller (`FC_MASTER`) to the middleware, headless, with its own system id
  (240) so the autopilot's ground-station failsafe still notices a lost ground station.
- **Flight controller**: the drone uses its own flight controller; a software flight controller can also run on the
  Pi 5 for development and testing. MAVProxy connects to it on the address configured in `FC_MASTER`;
  `drone/autopilot/autopilot.parm` sets a 16 Ah battery, return to launch after 20 s without a ground station, and
  no fence. The README describes how to switch between the two.

### Middleware on the terminal (`base-station/`, one container)

The relay accepts the bridges' events into a disk queue and sends them to the web app in rate-limited batches,
retrying through satellite outages. A batch is msgpack with 8-byte event ids, readings in the LoRa record format
(10 bytes each) and whole-number floats as integers, deflated with a dictionary shared with the web app; the relay
waits up to 2 s for more events, so one node visit travels as one batch. It long-polls the web app for wake commands
and hands each to the right bridge in the answer to its heartbeat. It runs one MAVProxy per drone in `UAV_SYSIDS`
(drone N: UDP 14550+N from the Pi 5, 14650+N to the web app).

### Web app on the gateway (`edge-server/`, one container)

- **Start-up** (`entrypoint.sh`): migrates the schema (Alembic), creates the administrator account, the drones of
  `UAV_SYSIDS` and the sensors of `FIELD_FILE` if they do not exist, then starts gunicorn with one worker, because
  the DroneKit links and mission threads live in it.
- **Fleet manager**: one DroneKit link per drone, waiting for its first heartbeat as long as needed and surviving
  link outages, so a drone appears on the map by itself. When heartbeats arrive but positions do not (an autopilot
  that restarted), it asks for the telemetry again. The operator can disconnect a drone on the ground (its link is
  closed and not reopened, missions are refused) and connect it again; a restart connects every drone.
- **Missions**: a closed tour (nearest neighbour + 2-opt) from the launch point; checks before take-off (3D GPS fix,
  armable, battery at least `MISSION_MIN_BATTERY_PCT` and enough for this route, learned from the drone's own
  flights); flown in GUIDED, hovering at each sensor until the LoRa session result arrives (or `WAKE_TIMEOUT_S`);
  ended with RTL until disarmed. Mode, arm, take-off and goto commands are re-sent every `MAVLINK_RETRY_S` until the
  autopilot shows their effect, because the satellite link can lose a command. While a mission flies, sensors, drones
  and missions cannot be edited (HTTP 409). In flight it checks every `MISSION_CHECK_S`:

  | Condition | Action | Mission status |
  |-----------|--------|----------------|
  | heartbeat older than `HEARTBEAT_TIMEOUT_S` | RTL | failed |
  | battery ≤ `BATTERY_RTL_PCT` / ≤ `BATTERY_LAND_PCT` | RTL / LAND | failed |
  | mode no longer GUIDED (pilot takeover, autopilot failsafe) | none (the pilot has control) | failed, +1 intervention |
  | operator Return/Land | the operator's command | aborted, +1 intervention |
  | operator Abort | RTL | aborted |

- **Edge analytics on ingest**: each reading gets a `quality` (good / suspect / invalid) and `flags`: `range:`
  (outside the plausibility limits), `spike:` (a step within 30 min above the `SPIKE_*` limits), `anomaly:` (the
  change since the last good reading, within the hour, is more than 3σ of the node's own changes over the last 24 h)
  and `missing:`. Alerts (frost, heat, fungal-disease risk, water stress, storm, anomaly, drift, low battery, sensor
  fault, node not responding) carry a recommendation, are dated by the reading that raised them, are de-duplicated
  per node and kind within `ALERT_COOLDOWN_H`, and become notifications; operators mark them Confirm or False alarm.
  The analytics page adds the FAO-56 irrigation advisory and a CSV report.
- **Database**: the AGRARIAN data storage (`POSTGRES_HOST`). Every reading is stored the same way, whether a drone
  collected it or it was loaded from the data dump `agridrone_db.sql` (kept outside this repository). The latency KPI measures the field link, so it
  counts the readings a drone collected in a recorded LoRa wake session.

| Module | Role |
|--------|------|
| `app/settings.py` | every setting from `.env` then `secrets.env`, typed and required (pydantic-settings) |
| `app/fleet.py` | DroneKit link per drone, telemetry recorder (1 Hz in flight, `TELEMETRY_IDLE_INTERVAL_S` on the ground) |
| `app/missions.py` | energy budget and the mission runner |
| `app/geo.py` | distances, closed tour, covered area |
| `app/analytics.py` | plausibility, spike and 3σ flags, drift, agronomic alerts, FAO-56 irrigation advisory |
| `app/kpi.py` | operational KPIs, with a battery-life projection from a power budget |
| `app/provision.py` | start-up provisioning |
| `app/views.py`, `app/api/` | pages and the JSON API (one module per resource), request bodies validated by `app/schemas.py` |
| `app/api/edge.py` | the middleware's API: idempotent ingest, command long-poll, heartbeats, status, analytics, KPIs |
| `migrations/` | Alembic schema history |

The user interface has three pages: Operations (live map with sensors, drones, launch point and mission routes; fleet
panel with telemetry and Return/Land; tabs for sensors (online while a drone collects from them, with how long in each
state), missions and drones; the header's chips show whether the middleware and the data storage are reachable),
Analytics (every reading in the data storage filtered by period, day, date range, flight, sensor and quality: one
chart line per sensor with flagged points, a summary per sensor, a paged readings table, the period's alerts and a CSV
of the selection; the irrigation advisory, latest readings, flight telemetry and history, rating) and Settings. It is
built with Tailwind CSS v4 and daisyUI 5, Alpine.js, Leaflet and Chart.js; the web app serves every asset itself (the
image build downloads the pinned, checksum-verified versions), and only the map tiles come from OpenStreetMap. The
pages run under a strict Content-Security-Policy with no inline code.

## 3. Configuration

| File | Content |
|------|---------|
| `<folder>/.env` | every setting of that machine, grouped and commented; `AGD_PROFILE=testbed` is shown in the web app and the health documents |
| `<folder>/secrets.env` | `PROXY_API_TOKEN` (all three, the same value), and for the web app `SECRET_KEY`, `POSTGRES_PASSWORD`, `ADMIN_PASSWORD` |

Each component reads `.env` then `secrets.env` (later wins; real environment variables win over both) with
pydantic-settings, which validates the types. Nothing has a default in code: a setting missing from the files stops
the component at start-up with its name. The firmware works the same way: `sensor_config.json` and
`receiver_config.json` are complete, and a missing key stops the board at boot.

Both files are copied into the image when it is built (on the machine with `docker compose up -d --build`, or by CI,
which writes `secrets.env` from the repository's Actions secrets), so the containers run without any environment
settings. `secrets.env` is never committed (`.gitignore`).
