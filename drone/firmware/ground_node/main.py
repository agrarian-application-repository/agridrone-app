"""AgriDrone ground sensor node: Pico 2 W + Waveshare SX1262 HAT + BME280.

Every `sample_interval_s` the node averages three BME280 readings into a flash
black box (pending queue + CSV log; no microSD needed). Between samples the
SX1262 listens on its own with RX duty cycling. When a WAKE addressed to this
node arrives, the node syncs its clock from the drone, takes a fresh reading and
uploads its whole backlog in ACKed DATA packets, then goes back to listening.

Files on the Pico: main.py, sensor_config.json and lib/ (agdlink.py, sx1262.py,
sx126x.py, _sx126x.py, bme280_float.py).
"""
import os
import time

import machine

import agdlink as L
from agdlink import ticks_ms, ticks_diff, ticks_add, sleep_ms

FW = "agd-node 2.1"

# sensor_config.json: node_id, sampling, storage, power and the radio (agdlink.RADIO_KEYS); see firmware/README.md
KEYS = L.RADIO_KEYS + ("node_id", "i2c_sda", "i2c_scl", "bme280_addr", "sample_interval_s", "samples_per_reading",
                       "ack_timeout_ms", "max_retries", "max_pending", "log_max_bytes", "low_power", "batt_adc_pin",
                       "batt_divider", "wdt_ms", "boot_grace_s")


class Store:
    """Flash black box: append-only CSV log plus the queue of records not yet ACKed."""

    def __init__(self, root="", max_pending=1000, log_max_bytes=262144):
        self.queue_path = root + "pending.bin"
        self.log_path = root + "log.csv"
        self.max_bytes = max_pending * L.REC_SIZE
        self.log_max = log_max_bytes
        try:
            with open(self.queue_path, "rb") as f:
                self.buf = f.read()
        except OSError:
            self.buf = b""
        self.buf = self.buf[: len(self.buf) // L.REC_SIZE * L.REC_SIZE]

    def count(self):
        return len(self.buf) // L.REC_SIZE

    def head(self, n):
        return [self.buf[i:i + L.REC_SIZE] for i in range(0, min(n, self.count()) * L.REC_SIZE, L.REC_SIZE)]

    def add(self, ts, temp, hum, pres):
        self.buf = (self.buf + L.pack_record(ts, temp, hum, pres))[-self.max_bytes:]
        self._save()
        self._log("%d,%s,%s,%s\n" % (ts, temp, hum, pres))

    def drop(self, n):
        self.buf = self.buf[n * L.REC_SIZE:]
        self._save()

    def retime(self, fix):
        """Rewrite timestamps with fix(ts) (used when the drone syncs the clock)."""
        out = b""
        for rec in self.head(self.count()):
            ts, t, h, p = L.unpack_record(rec)
            out += L.pack_record(fix(ts), t, h, p)
        self.buf = out
        self._save()

    def _save(self):
        with open(self.queue_path + ".tmp", "wb") as f:
            f.write(self.buf)
        os.rename(self.queue_path + ".tmp", self.queue_path)

    def _log(self, line):
        try:
            size = os.stat(self.log_path)[6]
        except OSError:
            size = -1
        try:
            if size > self.log_max:
                os.rename(self.log_path, self.log_path[:-4] + ".1.csv")
                size = -1
            with open(self.log_path, "a") as f:
                if size < 0:
                    f.write("ts,temp_c,humidity_rh,pressure_hpa\n")
                f.write(line)
        except OSError as e:
            print("[store] log write failed:", e)


class Sensor:
    """BME280 in forced mode; each reading averages `samples` conversions."""

    def __init__(self, i2c, addr=None, samples=3):
        from bme280_float import BME280
        found = i2c.scan()
        for candidate in (0x77, 0x76):
            if not addr and candidate in found:
                addr = candidate
        if not addr:
            raise OSError("BME280 not found on I2C0 (scan=%s)" % found)
        self.dev = BME280(i2c=i2c, address=addr)
        self.samples = samples
        print("[bme280] found at 0x%02x" % addr)

    def read(self):
        t = h = p = 0.0
        for _ in range(self.samples):
            temp, pres, hum = self.dev.read_compensated_data()
            t += temp
            h += hum
            p += pres
        n = self.samples
        return round(t / n, 2), round(h / n, 2), round(p / n / 100, 2)


class Clock:
    """Unix time for the records: the RTC's time at boot or the drone's last sync, plus the ticks_ms counted since.

    On the Pico 2 W (RP2350) the clock behind time.time() stops in machine.lightsleep (low_power=true) while ticks_ms
    keeps counting: stamps taken from time.time() stayed at the last visit's time. The elapsed time is accumulated on
    every call (the node calls now() at least once a second), so ticks_ms wrapping around does not matter.
    """

    def __init__(self, utc=None):
        self.set(L.unix_time() if utc is None else utc)

    def set(self, utc):
        self.base, self.ms, self.last = utc, 0, ticks_ms()

    def now(self):
        t = ticks_ms()
        self.ms += ticks_diff(t, self.last)
        self.last = t
        return self.base + self.ms // 1000


class Node:
    def __init__(self, cfg, link, sensor, store, battery=None, wdt=None, nap=None):
        self.cfg = cfg
        self.node_id = cfg["node_id"]
        self.link = link
        self.sensor = sensor
        self.store = store
        self.battery = battery or (lambda: 0)
        self.wdt = wdt
        self.nap = nap or sleep_ms
        self.clock = Clock()
        self.synced = self.clock.now() >= L.SYNCED_AFTER
        if not self.synced:  # records from an earlier, never-synced boot have no usable time
            self.store.retime(lambda ts: ts if ts >= L.SYNCED_AFTER else 0)
        self.next_sample = ticks_ms()
        self.sessions = 0

    def feed(self):
        if self.wdt:
            self.wdt.feed()

    def sample(self):
        try:
            t, h, p = self.sensor.read() if self.sensor else (None, None, None)
        except Exception as e:
            print("[bme280] read failed:", e)
            t = h = p = None
        self.store.add(self.clock.now(), t, h, p)
        print("[sample] t=%s h=%s p=%s pending=%d" % (t, h, p, self.store.count()))

    def listen(self):
        # After detecting a preamble the SX1262 waits for the sync word only about as long as its own
        # preamble setting, so it must match the WAKE's long preamble, or a WAKE caught early in its
        # preamble is dropped (bench: ~1 in 8 first WAKEs missed with the 8-symbol setting).
        self.link.radio.setPreambleLength(self.cfg["lora_wake_preamble"])
        self.link.radio.startReceiveDutyCycleAuto(self.cfg["lora_wake_preamble"], 8)

    def sync_clock(self, utc):
        if utc < L.SYNCED_AFTER:
            return
        offset = utc - self.clock.now()
        if not self.synced:
            self.store.retime(lambda ts: ts + offset if 0 < ts < L.SYNCED_AFTER else ts)
            self.synced = True
        if abs(offset) > 2:
            self.clock.set(utc)
            tm = time.gmtime(utc - L.EPOCH_OFFSET)   # the RTC too, for the time after a reboot
            machine.RTC().datetime((tm[0], tm[1], tm[2], tm[6], tm[3], tm[4], tm[5], 0))

    def session(self, wake):
        """Upload the backlog to the drone; records are dropped only once ACKed."""
        sid = wake["sid"]
        self.sessions += 1
        self.link.radio.setPreambleLength(self.link.preamble)  # DATA and ACK use the normal short preamble
        self.sync_clock(wake["utc"])
        self.sample()
        seq = 0
        while True:
            recs = self.store.head(L.MAX_RECORDS)
            more = self.store.count() > len(recs)
            pkt = L.data(self.node_id, sid, seq, more, self.battery(), recs)
            if not self.send_reliable(pkt, sid, seq):
                print("[session %d] no ACK for seq %d, %d records kept" % (sid, seq, self.store.count()))
                return False
            self.store.drop(len(recs))
            if not more:
                print("[session %d] upload complete" % sid)
                return True
            seq = (seq + 1) & 0xFF

    def send_reliable(self, pkt, sid, seq):
        for _ in range(1 + self.cfg["max_retries"]):
            self.feed()
            ok, err, _ = self.link.send(pkt)
            if err == "duty":
                return False
            deadline = ticks_add(ticks_ms(), self.cfg["ack_timeout_ms"])
            while ok and ticks_diff(deadline, ticks_ms()) > 0:
                msg = self.link.recv(ticks_diff(deadline, ticks_ms()))
                if not msg or msg["node"] != self.node_id or msg["sid"] != sid:
                    continue
                if msg["t"] == "A" and msg["seq"] == seq:
                    return True
                if msg["t"] == "W":  # drone repeated WAKE: it missed our packet, resend now
                    break
        return False

    def step(self):
        self.feed()
        self.clock.now()   # keeps the clock's ticks_ms count current
        if ticks_diff(ticks_ms(), self.next_sample) >= 0:
            self.next_sample = ticks_add(ticks_ms(), self.cfg["sample_interval_s"] * 1000)
            self.sample()  # the radio keeps duty-cycling meanwhile; re-arming would clear a pending WAKE
        if self.link.pending():
            msg, _, _ = self.link.read()
            if msg and msg["t"] == "W" and msg["node"] == self.node_id:
                self.session(msg)
            self.listen()
        else:
            self.nap(max(1, min(1000, ticks_diff(self.next_sample, ticks_ms()))))

    def run(self):
        self.listen()
        while True:
            self.step()


def battery_reader(cfg):
    pin = cfg["batt_adc_pin"]
    if pin is None:
        return None
    adc = machine.ADC(machine.Pin(pin))
    return lambda: int(adc.read_u16() * 3300 * cfg["batt_divider"] / 65535)


def main():
    cfg = L.load_config("sensor_config.json", KEYS)
    print("[node] %s %s booting" % (FW, cfg["node_id"]))
    i2c = machine.I2C(0, sda=machine.Pin(cfg["i2c_sda"]), scl=machine.Pin(cfg["i2c_scl"]), freq=100000)
    try:
        sensor = Sensor(i2c, cfg["bme280_addr"], cfg["samples_per_reading"])
    except Exception as e:  # keep the radio up so the drone still sees the node and the fault
        print("[bme280]", e)
        sensor = None
    try:
        link = L.Link(L.open_radio(cfg), cfg)
    except Exception as e:
        print("[lora] radio init failed (antenna, HAT seating, BUSY=GP2?):", e)
        sleep_ms(10000)
        machine.reset()
    print("[lora] %.3f MHz SF%d %d dBm, duty limit %.1f%%" % (
        cfg["lora_freq"] / 1e6, cfg["lora_sf"], cfg["lora_tx_power"], link.duty.budget / link.duty.window * 100))
    if cfg["low_power"]:
        # USB input is not serviced in light sleep: this window after power-up is when firmware/pico.py can stop
        # the program to re-flash the board
        print("[node] low-power mode in %d s" % cfg["boot_grace_s"])
        sleep_ms(cfg["boot_grace_s"] * 1000)
    wdt = machine.WDT(timeout=cfg["wdt_ms"]) if cfg["wdt_ms"] else None
    nap = machine.lightsleep if cfg["low_power"] else sleep_ms
    store = Store(max_pending=cfg["max_pending"], log_max_bytes=cfg["log_max_bytes"])
    Node(cfg, link, sensor, store, battery_reader(cfg), wdt, nap).run()


if __name__ == "__main__":
    main()
