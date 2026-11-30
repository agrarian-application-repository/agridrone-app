"""AgriDrone drone-side LoRa receiver: Pico 2 W on a Waveshare SX1262 HAT, USB to the Pi 5.

The radio stays in continuous RX. DATA packets from ground nodes are ACKed
here at once (the node waits ~1.5 s), de-duplicated and forwarded to the Pi.

JSON lines over USB CDC serial:
  Pi -> Pico : {"cmd":"wake","node":"sensor_01","sid":7,"utc":1760000000}
               {"cmd":"ping"} | {"cmd":"status"}
  Pico -> Pi : {"ev":"boot"|"status"|"pong", ...}
               {"ev":"wake_tx","node":..,"sid":..,"ok":true,"err":null,"air_ms":1180}
               {"ev":"data","node":..,"sid":..,"seq":0,"more":false,"batt_mv":..,
                "recs":[[ts,temp,hum,pres],...],"rssi":-71.5,"snr":9.25}
               {"ev":"rx","t":"W"|"A","node":..,"sid":..}   (other traffic, for debugging)
               {"ev":"err","msg":..}

Files on the Pico: main.py, receiver_config.json and lib/ (agdlink.py, sx1262.py,
sx126x.py, _sx126x.py).
"""
import json
import sys

import machine

import agdlink as L
from agdlink import ticks_ms, ticks_diff, sleep_ms

FW = "agd-rx 2.0"

# receiver_config.json: ACK delay, heartbeat, watchdog and the radio (agdlink.RADIO_KEYS)
KEYS = L.RADIO_KEYS + ("ack_delay_ms", "heartbeat_s", "wdt_ms")


class Receiver:
    def __init__(self, cfg, link, emit):
        self.cfg = cfg
        self.link = link
        self.emit = emit
        self.seen = []  # recent (node, sid, seq): ACK repeats, forward once
        self.started = ticks_ms()

    def listen(self):
        self.link.radio.startReceive()

    def status(self, ev="status"):
        now = ticks_ms()
        return {"ev": ev, "fw": FW, "up_s": ticks_diff(now, self.started) // 1000,
                "freq": self.cfg["lora_freq"], "sf": self.cfg["lora_sf"],
                "tx": self.link.tx_count, "rx": self.link.rx_count,
                "duty_used": round(self.link.duty.used(now) / self.link.duty.window, 4),
                "duty_limit": round(self.link.duty.budget / self.link.duty.window, 4)}

    def handle(self, line):
        try:
            cmd = json.loads(line)
            kind = cmd.get("cmd")
        except (ValueError, AttributeError):
            self.emit({"ev": "err", "msg": "bad json"})
            return
        if kind == "wake":
            self.wake(str(cmd.get("node", "")), int(cmd.get("sid", 0)), int(cmd.get("utc", 0)))
        elif kind == "ping":
            self.emit({"ev": "pong", "fw": FW})
        elif kind == "status":
            self.emit(self.status())
        else:
            self.emit({"ev": "err", "msg": "unknown cmd %s" % kind})

    def wake(self, node, sid, utc):
        if not node or len(node) > L.MAX_ID:
            self.emit({"ev": "err", "msg": "bad node id"})
            return
        ok, err, air = self.link.send(L.wake(node, sid, utc), self.cfg["lora_wake_preamble"])
        self.emit({"ev": "wake_tx", "node": node, "sid": sid & 0xFFFF, "ok": ok, "err": err,
                   "air_ms": int(air)})
        self.listen()

    def poll_radio(self):
        if not self.link.pending():
            return
        msg, rssi, snr = self.link.read()
        if msg and msg["t"] == "D":
            sleep_ms(self.cfg["ack_delay_ms"])  # let the node switch from TX to RX
            self.link.send(L.ack(msg["node"], msg["sid"], msg["seq"]))
            key = (msg["node"], msg["sid"], msg["seq"])
            if key not in self.seen:
                self.seen = (self.seen + [key])[-32:]
                del msg["t"]
                msg.update(ev="data", rssi=rssi, snr=snr)
                self.emit(msg)
        elif msg:
            self.emit({"ev": "rx", "t": msg["t"], "node": msg["node"], "sid": msg["sid"]})
        self.listen()

    def tick(self, last_hb):
        """Periodic heartbeat so the Pi can tell the Pico is alive."""
        now = ticks_ms()
        if ticks_diff(now, last_hb) >= self.cfg["heartbeat_s"] * 1000:
            self.emit(self.status("hb"))
            return now
        return last_hb


class UsbLines:
    """Non-blocking line reader for USB CDC stdin (input() would block the radio)."""

    def __init__(self):
        import select
        self.poll = select.poll()
        self.poll.register(sys.stdin, select.POLLIN)
        self.buf = ""

    def lines(self, wait_ms):
        out = []
        while self.poll.poll(wait_ms):
            wait_ms = 0
            ch = sys.stdin.read(1)
            if not ch:  # EOF: nothing more to read now
                break
            if ch in ("\n", "\r"):
                if self.buf:
                    out.append(self.buf)
                self.buf = ""
            elif len(self.buf) < 512:
                self.buf += ch
        return out


def emit(obj):
    print(json.dumps(obj))


def main():
    cfg = L.load_config("receiver_config.json", KEYS)
    try:
        link = L.Link(L.open_radio(cfg), cfg)
    except Exception as e:
        emit({"ev": "err", "msg": "radio init failed (antenna, HAT seating, BUSY=GP2?): %s" % e})
        sleep_ms(10000)
        machine.reset()
    wdt = machine.WDT(timeout=cfg["wdt_ms"]) if cfg["wdt_ms"] else None
    rx = Receiver(cfg, link, emit)
    usb = UsbLines()
    rx.listen()
    emit(rx.status("boot"))
    last_hb = ticks_ms()
    while True:
        if wdt:
            wdt.feed()
        rx.poll_radio()
        for line in usb.lines(5):
            rx.handle(line)
        last_hb = rx.tick(last_hb)


if __name__ == "__main__":
    main()
