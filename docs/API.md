# AgriDrone API reference

Four APIs:
- the web app's **edge API**, used by the base-station middleware (machine to machine, token);
- the web app's **browser API**, used by the pages (session login and CSRF header);
- the **middleware API**, used by the drones' Pi 5 bridges (token);
- the **Pi 5 bridge API**, used by the middleware to deliver wake commands (token).

All machine-to-machine calls carry `X-Proxy-Token: <PROXY_API_TOKEN>` (the same token on every component).

## Edge API: `/api/v1/edge/*`

Authentication: `X-Proxy-Token: <PROXY_API_TOKEN>` on every call.

### `POST /api/v1/edge/ingest`

Body: JSON, or msgpack compressed with deflate (`Content-Type: application/msgpack`, `Content-Encoding: deflate`,
optionally `X-Zlib-Dict: agd1` for the shared preset dictionary). In msgpack, event ids may be raw bytes and
`recs` the LoRa record format (10 bytes per reading); see the middleware API below.

```json
{"middleware": "base-1", "epoch": 1760000000000, "seq": 17, "sent_at": 1760000100.2,
 "events": [<readings or session events, see the Pi 5 bridge API below>]}
```

Events are idempotent by `id`; re-sent batches are counted as duplicates. Unknown
`node` ids are registered as new sensors of the drone's owner, at the drone's current position. Reply:
`{"success": true, "accepted": 12, "duplicates": 0, "processing_ms": 41.3}`.

### `GET /api/v1/edge/commands?middleware=<id>&wait=<s>`

Long-poll (up to `COMMAND_WAIT_MAX_S`) for pending commands. A command handed out is marked `sent`; if its ack does
not arrive within `COMMAND_ACK_TIMEOUT_S` (the answer was lost on the satellite link) it is offered again, and the
bridge runs a repeated request id only once. Commands not done within `COMMAND_TTL_S` expire.

```json
{"commands": [{"id": 42, "uav": 1, "kind": "wake", "node": "sensor_04"}]}
```

`uav` is the MAVLink system ID. The bridge reports the result as a `session` event with `request_id: "42"`.

### `POST /api/v1/edge/commands/<id>/ack`

`{"status": "delivered" | "no_bridge" | "failed", "detail": ...}`. The middleware sends this
once the bridge has accepted (or could not accept) the command.

### `POST /api/v1/edge/heartbeat`

The middleware's status document (`up_s`, `queue`, `stats`, `compression`, `bridges`).
It feeds the uptime KPI and the component list in `/status`.

### `GET /api/v1/edge/status`

Profile, database (host, name, reachable), uptime, CPU / process RSS / memory / disk, last batch, pending
commands, latest status of the middleware (with its MAVProxy relays) and every bridge (with its MAVProxy and flight
controller).

### `GET /api/v1/edge/analytics?hours=24&user_id=`

Reading counts by quality, the latest flagged readings, alerts, and the irrigation advisory (first account if
`user_id` is not given).

### `GET /api/v1/edge/kpi?days=30&user_id=`

The operational KPIs with target, value, status and detail (the same as `flask --app run.py kpi`).

## Browser API (login session; mutating calls need `X-CSRFToken`)

| Area | Endpoints |
|------|-----------|
| Auth | `POST /login`, `POST /signup`, `GET /logout`; public `GET /health` |
| Overview | `GET /api/overview` (counts for the header: sensors `online` now and `collected_24h`), `GET /api/system` (same document as the edge status; the header's chips) |
| Sensors | `GET/POST /api/sensors/` (each with `is_online`, true while a drone collects from it, and `state_since`, when that state began), `GET/PUT/DELETE /api/sensors/<id>`, `GET /api/sensors/<id>/readings?limit=` |
| UAVs | `GET/POST /api/uav/` (each with its live link state under `live`), `GET/PUT/DELETE /api/uav/<id>`, `POST /api/uav/<id>/command` (`land`, `rtl`), `POST /api/uav/<id>/connect`, `POST /api/uav/<id>/disconnect` (409 while armed or flying a mission); `link` is `connected`, `waiting` or `disconnected` |
| Missions | `GET/POST /api/missions/` (each with its `route`), `GET/PUT/DELETE /api/missions/<id>`, `POST /api/missions/<id>/start`, `POST /api/missions/<id>/abort` |
| Analytics | `GET /api/analytics/data-range`, `/sensor-data`, `/readings?page=&per_page=&order=asc|desc&flagged=1`, `/export.csv` (all take the selection below), `/latest`, `/advisory`, `/flights`, `/telemetry-series?uav_id=|flight_log_id=` |
| Alerts & ratings | `GET /api/alerts?open=1&from=&to=&sensor_id=&kind=&limit=` (with `total`, `open` and `kinds`: each condition's `title` and count), `POST /api/alerts/<id>/feedback` (`valid` / `false_alarm`), `POST /api/alerts/feedback?<selection>` (`feedback`, optional `ids`: those alerts, else every open alert of the selection; returns `updated`), `POST /api/alerts/reopen?<selection>` (optional `ids`: undo reviews), `POST /api/feedback` (`rating` 1–5) |
| Settings | `GET/PUT /api/settings/profile`, `POST /api/settings/password`, `POST /api/settings/theme` |
| Notifications | `GET /api/notifications/`, `POST /api/notifications/<id>/read`, `POST /api/notifications/read-all` |

The sensor-data selection, shared by `/api/analytics/sensor-data`, `/readings` and `/export.csv`: `from`, `to`
(ISO-8601, with or without a UTC offset; readings with `from` ≤ time < `to`) or `hours` (back from now), or
`flight_log_id` (readings collected during that flight); `sensor_id`; `quality` = `valid` (good and suspect, the
default; the CSV defaults to `all`), `good` or `all`; `flagged=1`. Without any of them: every reading.
`/sensor-data` returns one series per sensor (`points`: `ts`, `temperature`, `humidity`, `pressure`, `n`, `flagged`
fields), each reading or, when a sensor has more than 800 in the selection, the mean per `bucket_s` seconds (30 min …
1 day), and a `summary` per sensor (count, first, last, flagged, min / avg / max of each quantity).

Errors are JSON: `{"success": false, "error": "..."}`. Status codes: 400 for validation (the message names the
field), 401 when not logged in, 403 for a bad token, 404, and 409 when an edit is attempted while a mission is
flying or the UAV is busy.

Request bodies:

```json
POST /api/sensors/   {"name": "Node 1", "node_id": "sensor_01", "sensor_type": "bme280", "latitude": 38.12, "longitude": 23.82, "field_zone": "Plot A"}
POST /api/uav/       {"name": "Copter 2", "mavlink_sysid": 2, "model": "X500"}        (connection: udpin:0.0.0.0:MAVLINK_BASE_PORT+2)
POST /api/missions/  {"name": "Morning", "uav_id": 1, "altitude": 30, "priority": "medium", "target_sensor_ids": [1, 2, 3]}
```

`POST /api/missions/` returns the optimised `route` (launch point first), `total_distance_km`, the mission
(with `coverage_area_ha`) and an energy estimate: `{"minutes": 6.2, "battery_needed_pct": 47}`.

## Middleware API (terminal, port `RELAY_PORT`, 8080)

| Method | Path | Body | Called by |
|--------|------|------|-----------|
| POST | `/api/v1/bridge/events` | `{"bridge": "pi5-uav1", "events": [...]}` (events below) | Pi 5 bridge |
| POST | `/api/v1/bridge/heartbeat` | `{"uav": 1, "pico_connected": true, "wakes_received": ["41"], ...}` → `{"success": true, "wakes": [{"node": "sensor_01", "request_id": "42"}], "next_heartbeat_s": 1}` | Pi 5 bridge |
| GET | `/api/v1/status` | — | operators: queue, link counters, compression, bridges, MAVProxy relays |
| GET | `/health` | — (no token) | Docker healthcheck |

The relay queues events on disk and sends them to `POST /api/v1/edge/ingest` as msgpack with event ids as 8 raw
bytes, readings in the LoRa link's 10-byte record format and whole-number floats as integers, deflated with a preset
dictionary of the field names (`X-Zlib-Dict: agd1`). After the first event it waits up to `UPLINK_LINGER_S` for
more, so one node visit's readings and session result travel together. Each batch carries `middleware`, `epoch`
and `seq`; the edge counts sequence gaps to measure satellite delivery.

Wake commands reach a bridge in the answer to its heartbeat, so the middleware never connects to the Pi 5 (no route
back through the VPN/NAT is needed). A wake is in every answer until the bridge lists its `request_id` in
`wakes_received`; then the edge gets the `delivered` acknowledgement. Not confirmed within `WAKE_DELIVERY_TIMEOUT_S`:
`failed`. While wakes are pending, and for `BRIDGE_FAST_WINDOW_S` after, `next_heartbeat_s` asks for a heartbeat every
`BRIDGE_FAST_HEARTBEAT_S`; otherwise it is `null` and the bridge keeps its `HEARTBEAT_S`.

## Pi 5 bridge API (on the drone, port `BRIDGE_PORT`, 8001)

| Method | Path | Body | Reply |
|--------|------|------|-------|
| GET | `/health` | — (no token) | Pico link and port, queue depth, active session, counters, MAVProxy and autopilot state |
| POST | `/api/wake` | `{"node": "sensor_01", "request_id": "42"}` | `202 {"success": true, "sid": 7}`; a `request_id` seen in the last `WAKE_DEDUPE_S` returns the same job. For a manual check on the Pi 5; the middleware delivers wakes in heartbeat answers |

Events the bridge sends to the middleware; ids are 64-bit random hex:

```json
{"id": "9f2c41d07a5be318", "type": "readings", "uav": 1, "node": "sensor_01", "sid": 7, "seq": 0,
 "collected_at": 1760000000.4, "rssi": -71.5, "snr": 9.25, "batt_mv": 3900, "recs": [[1760000000, 21.5, 55.2, 1012.4]]}
{"id": "0b77e2c94d1f6a05", "type": "session", "uav": 1, "node": "sensor_01", "sid": 7, "request_id": "42",
 "status": "ok", "attempts": 1, "records": 3, "rssi": -71.5, "snr": 9.25, "started_at": 1760000000.0, "finished_at": 1760000002.6}
```

Session `status`: `ok`, `partial` (the upload stopped mid-backlog), `no_response`, `duty_cycle`, `pico_offline`,
`pico_timeout`.
