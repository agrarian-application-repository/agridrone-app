# AgriDrone on the AGRARIAN testbed

AgriDrone collects field data where there is no mobile coverage. A drone flies over low-power ground sensor nodes,
wakes each one over LoRa, collects the readings it has logged, and the data travels over the AGRARIAN GEO satellite
link to the web application, which validates and analyses it, raises alerts and stores it in the AGRARIAN data
storage.

This folder is the whole application as deployed on Testbed 1: one sub-folder per machine, each holding only what
that machine runs, already configured for the testbed (addresses, data storage, secrets), plus the CI workflow that builds the three
images.

## Machines and data path

| Folder | Machine | Addresses | Runs |
|--------|---------|-----------|------|
| `edge-server/` | **gateway** (web app) | management/SSH **10.160.101.185**; satellite side **192.168.1.2** (receives from the middleware) | web app on TCP 5000, DroneKit on UDP 14651 |
| `base-station/` | **terminal** (middleware) | management/SSH **10.160.101.187** (receives from the Pi 5); satellite side **192.168.2.2** (sends to 192.168.1.2) | relay on TCP 8080, MAVProxy on UDP 14551 |
| `drone/` | **Raspberry Pi 5** on the drone | **10.0.160.72** on the testbed VPN (WireGuard `wg0`); receiver Pico on USB | bridge on TCP 8001, MAVProxy, flight controller |
| (not in this repository) | AGRARIAN data storage | **10.160.101.65:5432**, database `agridrone_db`, user `agridrone` | the field data, already loaded (step 2) |

```
ground node ──LoRa 869.525 MHz──► receiver Pico ──USB──► Pi 5 10.0.160.72 ──VPN──► middleware 10.160.101.187
 (Pico 2 W, SX1262, BME280)        (on the drone)        bridge, MAVProxy,          relay, MAVProxy
                                                         flight controller               │ 192.168.2.2
                                                                                         │ GEO satellite (testbed)
                                                                                         ▼ 192.168.1.2
                                            AGRARIAN data storage 10.160.101.65 ◄── web app (gateway)
```

- **Sensor data**: node backlog → LoRa (every packet acknowledged) → receiver Pico → Pi 5 bridge (disk outbox) →
  middleware (disk queue) → compressed batches over the satellite → web app (validation, anomaly flags, alerts) →
  data storage.
- **Telemetry and control (MAVLink)**: flight controller → Pi 5 MAVProxy → UDP 14551 → middleware MAVProxy → UDP
  14651 → DroneKit in the web app, and back the same way.
- **Commands back to the field**: the web app never connects to the field. The middleware long-polls the web app for
  wake commands, and the Pi 5 (behind the VPN, which lets it connect out but nothing connect in) receives each wake in
  the middleware's answer to its next heartbeat, every second while wakes are pending.

The field: one drone takes off from a point north of Athens, 294 m elevation; five ground nodes
`sensor_01`–`sensor_05` stand 80–310 m around it, on open ground (`edge-server/fields/field.json`; nodes 2, 3 and 5
were moved on 24 November 2026, off a house compound and dirt tracks).

## Folder contents

| Path | Content |
|------|---------|
| `edge-server/` | Flask web app, DroneKit fleet, missions, edge analytics, KPIs, schema migrations (Alembic) |
| `base-station/` | store-and-forward relay over the satellite and one MAVProxy per drone |
| `drone/` | Pi 5 bridge to the receiver Pico, MAVProxy, and flight controller (`autopilot/autopilot.parm`) |
| `drone/firmware/` | MicroPython for the two Picos (ground node, receiver) and `pico.py` to flash them; see [drone/firmware/README.md](drone/firmware/README.md). Not part of the drone image |
| `docs/` | [ARCHITECTURE.md](docs/ARCHITECTURE.md) (how each part works, configuration) and [API.md](docs/API.md) |
| `.github/workflows/ci.yml` | builds and pushes the three images (see *Images built by CI*) |

Every setting is in the folder's `.env`; the token and passwords are in its `secrets.env` (never committed, see
`.gitignore`). Both are baked into the image, so the containers need no environment, volumes or arguments beyond
`docker-compose.yml`.

## Deploy

Order: VPN, data storage, gateway, terminal, Pi 5. Each step ends with a check. Every machine needs Docker Engine 23+
with Compose v2 and buildx (`docker compose version`, `docker buildx version`).

### 1. VPN

The Pi 5 reaches the terminal only through the testbed VPN. On the Pi 5:

```bash
sudo wg-quick up wg0                     # sudo systemctl enable wg-quick@wg0  to start it at boot
ping -c 3 10.160.101.187 && nc -zv 10.160.101.187 8080
```

To manage the testbed machines from another PC, bring up that PC's own WireGuard connection the same way (on a
NetworkManager desktop: `nmcli con up wg0`) and use SSH to 10.160.101.185 / 10.160.101.187.

### 2. Data storage (from the gateway)

The field data collected by the application is loaded in the data storage. The dump `agridrone_db.sql` is kept outside
this repository (it is not published on GitHub); this step is needed only to load it again.

`agridrone_db.sql` holds the field data: the five ground nodes with their 41,279 readings of August
to October 2026 and the 391 alerts they raised, the drone `UAV 1` and the administrator role account
`admin@agridrone.farm` (no personal data), at schema version `0007`. The file drops and re-creates the AgriDrone tables only (nothing else in `agridrone_db` or on the
server is touched), so load it with the web app stopped.

Copy `agridrone_db.sql` to the gateway's home folder and load it from there (the password is `POSTGRES_PASSWORD` in
`edge-server/secrets.env`; no PostgreSQL client needs installing):

```bash
cd ~
PW=$(sed -n 's/^POSTGRES_PASSWORD=//p' ~/edge-server/secrets.env)
docker run --rm -i -e PGPASSWORD="$PW" postgres:15-alpine \
    psql -h 10.160.101.65 -U agridrone -d agridrone_db -v ON_ERROR_STOP=1 -q < agridrone_db.sql
docker run --rm -e PGPASSWORD="$PW" postgres:15-alpine psql -h 10.160.101.65 -U agridrone -d agridrone_db \
    -c "select (select count(*) from sensors) sensors, (select count(*) from sensor_readings) readings, (select count(*) from alerts) alerts"
```

Expected: 5 sensors, 41279 readings, 391 alerts. Afterwards the SQL file can be deleted from the gateway.

### 3. Gateway: web app

Copy `edge-server/` to the gateway, then in it:

```bash
docker compose pull && docker compose up -d --remove-orphans     # the CI image (see Images built by CI)
docker image prune -f --filter label=org.opencontainers.image.source=https://github.com/agrarian-application-repository/agridrone-app   # drop the previous image
docker compose ps                               # web: Up ... (healthy)
docker compose logs web | grep -E "schema is up to date|Provisioned"   # "... (agridrone_db on 10.160.101.65)"
curl localhost:5000/health                      # {"status": "ok"}
```

The gateway's CPU has no AVX2, which the Tailwind CSS compiler in the image's front-end stage needs, so
`docker compose up -d --build` fails there. Use the CI image, or build the image on a PC with AVX2 (`grep -c avx2
/proc/cpuinfo` > 0) and copy it over:

```bash
cd edge-server && docker build -t ghcr.io/agrarian-application-repository/agridrone-app:latest .
docker save ghcr.io/agrarian-application-repository/agridrone-app:latest | gzip -1 | ssh <user>@10.160.101.185 'gunzip | docker load'
ssh <user>@10.160.101.185 'cd edge-server && docker compose up -d --remove-orphans && docker image prune -f --filter label=org.opencontainers.image.source=https://github.com/agrarian-application-repository/agridrone-app'
```

Open `http://10.160.101.185:5000` (or `http://192.168.1.2:5000` from the satellite side) and sign in as
`admin@agridrone.farm` with `ADMIN_PASSWORD` from `edge-server/secrets.env`. Operations shows the five sensors.

### 4. Terminal: middleware

Copy `base-station/` to the terminal, then in it:

```bash
docker compose up -d --build --remove-orphans    # or: docker compose pull && docker compose up -d --remove-orphans
docker image prune -f --filter label=org.opencontainers.image.source=https://github.com/agrarian-application-repository/agridrone-app   # drop the previous image
docker compose ps                                # middleware: Up ... (healthy)
curl localhost:8080/health                       # "status": "ok"
docker compose logs --tail 20                    # profile testbed, edge http://192.168.1.2:5000; no repeating "edge heartbeat failed"
```

### 5. Pi 5: drone

Plug the receiver Pico into the Pi 5 with a data USB cable, copy `drone/` to the Pi 5, then in it:

```bash
docker compose up -d --build --remove-orphans    # several minutes on the Pi; or: docker compose pull && docker compose up -d --remove-orphans
docker image prune -f --filter label=org.opencontainers.image.source=https://github.com/agrarian-application-repository/agridrone-app   # drop the previous image
docker compose ps                                # pi5: Up ... (healthy)
curl -s localhost:8001/health | python3 -m json.tool | grep -E '"pico_connected"|"running"'
```

Expected: `"pico_connected": true`, `autopilot` and `mavproxy` running. Within a minute the web app shows drone 1 at the
launch point, and the header's *Middleware* and *Database* chips are green.

## Fly a test mission

`sensor_01` must be powered and within LoRa range of the receiver.

1. Operations → Missions → New mission; altitude 30 m → UAV 1 → tick `sensor_01` → Create mission.
2. Start. The drone takes off, flies to the node, hovers while the node answers, returns and lands (about 2 minutes).
3. The mission ends *completed*; Analytics → Period *During a flight* shows its readings. On the Pi 5:
   `docker compose logs | grep session` → `session sensor_01/...: {'status': 'ok', 'attempts': 1, ...}`.

KPIs (each `met`, `not_met`, `no_data` or `field_trial`), on the gateway in `edge-server/`:

```bash
docker compose exec web flask --app run.py kpi --days 1
```

### Browsing the data

The Analytics page shows every reading in the data storage. Choose the **period** (all data, one day with
previous/next, a date range, the last 24 hours / 7 days / 30 days, or the readings collected during one flight), the
**sensor** (or all five) and the **quality** (good and suspect, good only, or all including invalid). The charts draw
one line per sensor: every reading for short periods, the mean per 30 min … day for long ones (the card says which);
clicking a chart opens that day; the date pickers start at today's date. Below them: a summary per sensor (count, first and last reading, min / mean / max of
each quantity), every selected reading in a table (newest or oldest first, 50–250 rows a page, *flagged only*), the
alerts of the period, and *Export CSV*, which downloads exactly the selection. The alerts are grouped by day and
condition (*Water stress · 5 Aug 2026 · 5 alerts*); a chip per condition filters them, a group opens to show its
alerts, and each alert, group or the whole selection can be confirmed, marked as a false alarm or, once reviewed,
undone. *Confirm all* and *False alarm all* answer every alert of the selection that awaits review (after a
confirmation that says how many); alerts already answered keep their answer, and *Undo reviews* sets every reviewed
alert of the selection back to awaiting review.

### Connecting and disconnecting a drone

Operations → *Drones* → *Disconnect* closes the web app's MAVLink link to the drone: no telemetry, commands or missions
(starting one is refused) until *Connect* opens it again. It is refused while the drone is armed or flies a mission.
A restart of the web app connects every drone again.

### Sensor status

A ground node is *online* while a drone collects from it (from the wake command until the drone has its data and flies
on, at most `WAKE_TIMEOUT_S`) and *offline* otherwise. Operations → *Sensors* shows how long each node has been in
its state (*for 12 s*, *for 3 h 20 min*); a node no drone has visited yet shows *never contacted*. The header counts the
nodes online now and those collected in the last 24 hours.

## Everyday use

```bash
docker compose ps                    # state and health, in any machine's folder
docker compose logs -f --tail 100    # follow the log
docker compose restart               # restart
docker compose down                  # stop (the queues' volumes are kept)
docker compose exec web flask --app run.py reset-password admin@agridrone.farm   # edge-server: new password
```

The containers start by themselves after a reboot (the Pi 5 also needs its VPN up, step 1). **Update**: replace a
machine's folder and run step 3, 4 or 5 again; the web app migrates the schema at start-up. The update replaces the
container and removes the previous AgriDrone image (only images labelled with this repository, nothing else on the
machine). The data volumes `middleware-data` and `pi5-data` are kept: they hold the store-and-forward queue of readings
not yet delivered, so never remove them with `docker compose down -v` or `docker volume prune`.

## Images built by CI

`.github/workflows/ci.yml` checks the folder (Python sources compile, compose files valid, no secrets committed), then
on each push to `main` and on tags `v*` builds and pushes three images for linux/amd64 and linux/arm64, and finally
pulls each and checks its baked-in testbed configuration:

| Image | Folder | Machine |
|-------|--------|---------|
| `ghcr.io/<owner>/<repository>` | `edge-server/` | gateway |
| `ghcr.io/<owner>/<repository>-middleware` | `base-station/` | terminal |
| `ghcr.io/<owner>/<repository>-pi5` | `drone/` | Pi 5 |

The `IMAGE` lines in the three `.env` files name these images for the repository `agrarian-application-repository/agridrone-app`. Add these **repository
secrets** once (Settings → Secrets and variables → Actions), with the values of the machines' `secrets.env`, so the
images and the folders work together:

| Secret | Value |
|--------|-------|
| `AGD_PROXY_API_TOKEN` | `PROXY_API_TOKEN`, shared by the Pi 5, the middleware and the web app |
| `AGD_SECRET_KEY` | `SECRET_KEY`, the web app's session key |
| `AGD_POSTGRES_PASSWORD` | `POSTGRES_PASSWORD`, the data storage password of the user `agridrone` |
| `AGD_ADMIN_PASSWORD` | `ADMIN_PASSWORD`, used only when the administrator account does not exist yet |

On each machine, sign in once (`docker login ghcr.io -u <github user>` with a token that can read packages), then
`docker compose pull && docker compose up -d --remove-orphans` and the `docker image prune` line of steps 3–5.

**Only the latest images are kept.** The images carry the secrets, so after each verified push to `main` the CI job
*Keep only the latest images in GitHub Packages* deletes every older version of the three packages (the `latest` image
and the per-platform images and attestations it lists are kept; a failure to read `latest` deletes nothing). It needs
the repository to have the **Admin** role on each package, which GitHub grants by default to the repository whose
workflow published it; if the job reports that it cannot list or delete versions, open each package's settings →
*Manage Actions access* and give `agridrone-app` the Admin role. Keep the three packages **private** (a package's
visibility is set on the package, separately from the repository's). If a secret ever leaks, change it in the
machines' `secrets.env` and in the Actions secrets, then push to `main`: the clean-up removes the images with the old
value.

## Flight controller

The drone uses its own flight controller, connected to the Pi 5 over UART (Pi pin 8 → TELEM2 RX, pin 10 ← TELEM2 TX,
pin 6 GND; never TELEM2's 5 V), with `dtparam=uart0=on`, `SERIAL2_PROTOCOL=2`, `SERIAL2_BAUD=57`,
`SYSID_THISMAV` = `UAV_SYSID`, and in `drone/.env`:

```
FC_MASTER=/dev/ttyAMA0,57600
AUTOPILOT_ENABLED=false
```

A software flight controller can also run on the Pi 5 for development and testing. To use it, set in `drone/.env`:

```
FC_MASTER=tcp:127.0.0.1:5760
AUTOPILOT_ENABLED=true
```

and run `docker compose up -d --build` again. The middleware and the web app need no change.

## Re-flashing a Pico

```bash
docker compose down                                           # in drone/: frees the receiver's USB port
python3 -m venv ~/agd-venv && ~/agd-venv/bin/pip install mpremote pyserial    # once
~/agd-venv/bin/python firmware/pico.py detect                 # which /dev/ttyACM* is which board
~/agd-venv/bin/python firmware/pico.py flash receiver --port /dev/ttyACM0
docker compose up -d
```

`pico.py flash` downloads the pinned radio and BME280 drivers itself (internet access needed). Boards, wiring and
radio settings: [drone/firmware/README.md](drone/firmware/README.md).

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| the Pi 5 cannot reach 10.160.101.187 | the VPN is down: `sudo wg-quick up wg0` on the Pi 5 (step 1) |
| web app log: "connection refused" / "password authentication failed" for 10.160.101.65 | from the gateway: `nc -zv 10.160.101.65 5432`; `POSTGRES_PASSWORD` in `edge-server/secrets.env` |
| `docker compose up --build` on the gateway stops in `frontend/build.sh` with `Illegal instruction` | no AVX2 on that CPU: use the CI image or build elsewhere (step 3) |
| middleware log repeats "edge heartbeat failed" | 192.168.2.2 cannot reach 192.168.1.2:5000 (satellite link, firewall, or the web app is down) |
| drone health shows `"pico_connected": false` | use a data USB cable; `docker compose logs` shows the port it tries |
| drone 1 missing from the map | Pi 5 log: `autopilot` and `mavproxy` running; UDP 14551 (Pi 5 → terminal) and 14651 (terminal → gateway) open |
| mission ends with 0/1 sensors | the node is off, out of range or its battery is empty; on the Pi 5 `docker compose logs \| grep session` shows `no_response` |
| ground node in low-power mode does not answer `pico.py` | unplug it, plug it back in and run the command within 15 s |
| forgotten password | `docker compose exec web flask --app run.py reset-password <email>` in `edge-server/` |

## License

MIT, see [LICENSE](LICENSE). Third-party components are not stored here: the MicroPython drivers
(`drone/firmware/libs.lock`) and the browser libraries (`edge-server/frontend/vendor.lock`) are downloaded at build
or flash time from their pinned upstream versions, checksum-verified, and keep their own licenses.
