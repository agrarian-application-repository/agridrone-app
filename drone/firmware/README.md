# Pico firmware (MicroPython 1.29, Raspberry Pi Pico 2 W)

Two boards, same Waveshare Pico-LoRa-SX1262 868M HAT, different firmware:

| Board | Folder | Files on the Pico | Job |
|-------|--------|-------------------|-----|
| Ground node | `ground_node/` | `main.py`, `sensor_config.json`, `lib/` (agdlink, sx1262, sx126x, _sx126x, bme280_float) | samples the BME280 every 15 min into flash; uploads its backlog when the drone wakes it |
| Drone receiver | `receiver/` | `main.py`, `receiver_config.json`, `lib/` (agdlink, sx1262, sx126x, _sx126x) | USB bridge to the Pi 5: sends WAKEs, ACKs and forwards data packets |

`lib/agdlink.py` is the shared link layer (packet format, radio set-up, EU airtime
budget). The radio and BME280 drivers are not kept here: `fetch_libs.py` downloads them, unmodified, from
[micropySX126X](https://github.com/ehong-tl/micropySX126X) and [BME280](https://github.com/robert-hh/BME280) at the
commits pinned in `libs.lock` (SHA-256 checked). `pico.py flash` runs it itself.

## Hardware (as built, checked against the photos)

| Signal | Pico GPIO | Notes |
|--------|-----------|-------|
| LoRa SCK / MOSI / MISO | GP10 / GP11 / GP12 | fixed by the HAT (SPI1) |
| LoRa NSS / RESET / **BUSY** / DIO1 | GP3 / GP15 / **GP2** / GP20 | BUSY is GP2 on the HAT |
| BME280 SDA / SCL | GP4 / GP5 (Gravity I2C0 block) | 4 wires; ADDR open → address **0x77** (auto-detected, 0x76 also works) |
| ~~microSD~~ | ~~GP16–19~~ | not used, see below |

Keep the SPI1 block, I2C1/GP26 and the Digital rows GP2, GP3, GP12, GP15 and GP20
free: the HAT already uses them. Always fit the antennas before powering a board.

The microSD module is not used (its 5 V regulator under-powers the card at 3.3 V): the Pico's flash file system
(LittleFS, ~2 MB free) holds the black box. At 10 bytes per queued record and ~40 bytes per CSV line a node sampling
every 15 min needs ~4 KB a day; `log.csv` rotates at 256 KB (`log.1.csv`), about two months, and the upload queue
keeps the newest 1000 records.

## Radio settings (EU, ETSI EN 300 220)

| Setting | Value | Why |
|---------|-------|-----|
| `lora_freq` | 869 525 000 Hz | the 869.4–869.65 MHz sub-band allows 500 mW e.r.p. at 10 % duty, so 22 dBm is legal here (it is not at 868.0–868.6 MHz, where the limit is 25 mW, 1 %) |
| `lora_tx_power` | 22 dBm | SX1262 maximum |
| `lora_sf` / `lora_bw` / `lora_cr` | 9 / 125 kHz / 4/5 | ~2 km line of sight |
| `lora_wake_preamble` | 256 symbols (~1.05 s) | long enough to hit a ground node's RX duty-cycle window |

Both boards enforce the duty-cycle limit of the configured sub-band over a rolling
hour. To use 868.1 MHz instead, set `"lora_freq": 868100000, "lora_tx_power": 14` on both boards.

## How a collection works

1. Between samples the ground node's SX1262 runs RX duty cycling on its own
   (about 37 ms listening every 1 s), so the Pico can sleep.
2. The drone, hovering over the node, sends `WAKE(node_id, session, UTC time)` with a long preamble.
   The Pi 5 bridge repeats it up to 6 times until the node answers.
3. The node syncs its clock, takes a fresh reading (average of 3 conversions) and sends its
   backlog as `DATA` packets (20 records each). The receiver ACKs every packet; the node
   retries up to 4 times and only deletes records that were ACKed.
4. The receiver forwards each packet to the Pi 5 as one JSON line; duplicates
   (re-sent after a lost ACK) are ACKed again but forwarded once.

Packets are binary (`lib/agdlink.py`): 10 bytes per reading instead of ~110 bytes of JSON, so a full
day of 15-minute samples fits in five packets. Readings taken before the node's
clock was ever synced are re-stamped at the first WAKE. Between WAKEs the node counts time with `ticks_ms`
from the last sync, not with the RTC: on the Pico 2 W the RTC stops during `lightsleep` (`low_power=true`).

USB serial protocol (JSON lines, 115200):

```
Pi -> Pico   {"cmd":"wake","node":"sensor_01","sid":7,"utc":1760000000}   {"cmd":"ping"}   {"cmd":"status"}
Pico -> Pi   {"ev":"wake_tx","node":"sensor_01","sid":7,"ok":true,"err":null,"air_ms":1180}
             {"ev":"data","node":"sensor_01","sid":7,"seq":0,"more":false,"batt_mv":3900,
              "recs":[[1760000000,21.5,55.2,1012.4]],"rssi":-71.5,"snr":9.25}
             {"ev":"hb"|"boot"|"status"|"pong", ...}   {"ev":"err","msg":"..."}
```

## Configuration (`sensor_config.json` / `receiver_config.json`)

The two JSON files are each board's complete configuration: the firmware has no built-in defaults and stops at
boot naming any missing key. `pico.py flash` copies the file to the board, with `--node-id`, `--tx-power`
and `--low-power` applied.

| Key | Value | Board | Meaning |
|-----|-------|-------|---------|
| `node_id` | `sensor_01` | node | must match the sensor's "LoRa node ID" in the web app (≤ 16 chars, `A-Z a-z 0-9 _ - .`) |
| `sample_interval_s`, `samples_per_reading` | 900, 3 | node | logging interval; conversions averaged per reading |
| `low_power` | `true` | node | battery operation: `machine.lightsleep` between radio checks (tested: 30/30 sessions answered on the first WAKE). In light sleep the board ignores USB input, so it waits `boot_grace_s` after power-up first: replug it and run `pico.py` within that time to re-flash it |
| `boot_grace_s` | 15 | node | see `low_power` |
| `batt_adc_pin` / `batt_divider` | `null` / 3.0 | node | `29` reads VSYS/3 on a Pico 2 W powered from a battery on the Gravity VIN |
| `bme280_addr` | `null` | node | `null` = auto (0x77, then 0x76) |
| `i2c_sda` / `i2c_scl` | 4 / 5 | node | |
| `lora_*` | see above | both | must be identical on both boards |
| `ack_timeout_ms`, `max_retries`, `max_pending`, `log_max_bytes` | 1500, 4, 1000, 262144 | node | |
| `ack_delay_ms`, `heartbeat_s` | 30, 10 | receiver | |
| `wdt_ms` | 8000 | both | hardware watchdog (0 disables) |

## Flashing

1. Hold BOOTSEL, plug in the board and copy MicroPython for the Pico 2 W onto the USB drive:
   `RPI_PICO2_W-20260824-v1.29.0.uf2` from <https://micropython.org/download/RPI_PICO2_W/>
   (a Pico RP2040 build will not boot on a Pico 2 W).
2. `pip install mpremote pyserial` (on the Pi 5: the `~/agd-venv` of the README), then in `drone/`, with the
   drone container stopped so the receiver's USB port is free:

```bash
python firmware/pico.py detect                                       # lists boards and their role
python firmware/pico.py flash receiver --port /dev/ttyACM0
python firmware/pico.py flash node --port /dev/ttyACM1 --node-id sensor_01
python firmware/pico.py flash node --port /dev/ttyACM1 --node-id sensor_01 --low-power   # on battery
```

`flash` precompiles the libraries to `.mpy` if `mpy-cross` is available. It falls back to `.py` otherwise.

## Hardware checks (antennas fitted)

| # | Command | Pass |
|---|---------|------|
| 1 | `python firmware/pico.py i2c --port <node>` | `BME280 OK at 0x77` |
| 2 | `python firmware/pico.py monitor --port <receiver>` | `{"ev":"boot"...}` then a `hb` every 10 s with `freq 869525000` (radio initialised; a `radio init failed` error points at the antenna, the HAT seating or BUSY) |
| 3 | `python firmware/pico.py wake sensor_01 --port <receiver>` | `Round trip OK ... RSSI -40 dBm` (node and receiver talk; data is ACKed) |
| 4 | Pi 5 with the drone container running: `curl -X POST localhost:8001/api/wake -H 'X-Proxy-Token: <PROXY_API_TOKEN>' -H 'Content-Type: application/json' -d '{"node":"sensor_01"}'` | `docker compose logs` shows `session sensor_01/…: {'status': 'ok', …}` |

Then move the node away (range test) and repeat test 3 with RSSI/SNR noted. For the range
test the node only needs power (phone charger or power bank); flash both boards without
`--tx-power` first so they use the full 22 dBm.

`detect` and `i2c` restart the board after probing, because probing stops `main.py` while its
watchdog keeps running.
