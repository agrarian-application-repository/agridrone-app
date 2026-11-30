"""AgriDrone middleware: the base station by the satellite terminal.

Field side (drones' Pi 5 bridges)          Edge side (web app, over the GEO satellite)
  POST /api/v1/bridge/events  ->  SQLite queue  ->  POST /api/v1/edge/ingest (compressed msgpack batches)
  POST /api/v1/bridge/heartbeat                      POST /api/v1/edge/heartbeat
       <- its answer carries the drone's wakes  <-   GET  /api/v1/edge/commands (long-poll)

Every connection is opened towards the edge and towards this machine: over the satellite link by this side, in the
field by the Pi 5 bridges. Neither the edge nor a bridge needs a route back through a NAT or VPN. A wake command waits
here until its drone's next heartbeat, goes out in the heartbeat's answer (again in each answer until the bridge
confirms it), and while wakes are pending the answer asks for heartbeats every BRIDGE_FAST_HEARTBEAT_S.
MAVLink is relayed by MAVProxy (children.py).
"""
import hmac
import json
import logging
import queue
import re
import struct
import threading
import time
import zlib

import msgpack
import persistqueue
import requests
from flask import Flask, jsonify, request

log = logging.getLogger("middleware")
EVENT_ID = re.compile(r"^[0-9a-f]{16}$")  # 64-bit random event id from the bridge

# Uplink wire format: msgpack, event ids as 8 raw bytes, readings in the LoRa link's own 10-byte record
# format (firmware/lib/agdlink.py), whole-number floats as integers, then deflate with a preset dictionary
# of the field names (the edge decodes with the same dictionary, selected by the X-Zlib-Dict header).
# A single node visit is mostly field names, ids and numbers; this makes it compress like a large batch.
REC = struct.Struct("<IhHH")   # ts u32 | temp i16 (0.01 C) | hum u16 (0.01 %) | pres u16 (0.1 hPa)
NO_TEMP, NO_U16 = -32768, 0xFFFF
ZDICT_ID = "agd1"
ZDICT = b"".join(msgpack.packb(w) for w in (
    "id", "type", "readings", "session", "uav", "node", "sensor_", "sid", "seq", "collected_at", "rssi", "snr",
    "batt_mv", "recs", "request_id", "started_at", "finished_at", "status", "ok", "partial", "no_response",
    "attempts", "records", "middleware", "epoch", "sent_at", "events", "base-"))


def pack_records(recs):
    return b"".join(REC.pack(int(ts), NO_TEMP if t is None else round(t * 100), NO_U16 if h is None else round(h * 100),
                             NO_U16 if p is None else round(p * 10)) for ts, t, h, p in recs)


def compact(ev):
    out = {k: int(v) if isinstance(v, float) and v.is_integer() else v for k, v in ev.items()}
    out["id"] = bytes.fromhex(ev["id"])
    if isinstance(ev.get("recs"), list):
        out["recs"] = pack_records(ev["recs"])
    return out


class Relay:
    def __init__(self, cfg, children=()):
        self.cfg = cfg
        self.children = list(children)
        queue_dir = cfg.data_dir / "uplink"
        queue_dir.mkdir(parents=True, exist_ok=True)
        self.queue = persistqueue.SQLiteAckQueue(str(queue_dir), multithreading=True, auto_resume=True)
        self.bridges = {}  # uav sysid -> heartbeat info
        self.wakes = {}    # uav sysid -> {request id: pending wake command}, handed out in heartbeat answers
        self.fast_until = {}   # uav sysid -> time until which its bridge is asked for fast heartbeats
        self.wakes_lock = threading.Lock()
        self.acks = queue.Queue()   # (command id, status, detail) for the edge, sent by run_acks
        self.http = requests.Session()
        self.http.headers["X-Proxy-Token"] = cfg.proxy_api_token
        self.epoch = int(time.time() * 1000)  # restarts begin a new uplink sequence
        self.seq = 0
        self.started = time.time()
        self.stats = {"received": 0, "batches_ok": 0, "batches_failed": 0, "events_sent": 0,
                      "raw_bytes": 0, "wire_bytes": 0, "last_rtt_ms": None, "last_ok": None,
                      "commands": 0, "commands_failed": 0}

    def start(self):
        for target in (self.run_uplink, self.run_commands, self.run_heartbeat, self.run_acks):
            threading.Thread(target=target, daemon=True, name=target.__name__).start()
        return self

    # -- field side --------------------------------------------------------------
    def accept(self, events):
        for ev in events:
            self.queue.put(ev)
        self.stats["received"] += len(events)

    def register(self, info, remote_addr):
        """A bridge's heartbeat: record it, take the wakes it confirms, and answer with the wakes still pending for its
        drone and the time until its next heartbeat (fast while wakes are pending or were handed out recently)."""
        uav = int(info["uav"])
        now = time.time()
        self.bridges[uav] = dict(info, address=remote_addr, last_seen=now)
        with self.wakes_lock:
            pending = self.wakes.setdefault(uav, {})
            for rid in info.get("wakes_received") or []:
                cmd = pending.pop(str(rid), None)
                if cmd is not None:
                    self.acks.put((cmd["id"], "delivered", {"request_id": str(rid), "delay_s": round(now - cmd["queued"], 1)}))
            wakes = [{"node": c["node"], "request_id": rid} for rid, c in pending.items()]
            if wakes:
                self.fast_until[uav] = now + self.cfg.bridge_fast_window_s
            fast = now < self.fast_until.get(uav, 0)
        return {"wakes": wakes, "next_heartbeat_s": self.cfg.bridge_fast_heartbeat_s if fast else None}

    def expire_wakes(self):
        """A wake no bridge confirmed within WAKE_DELIVERY_TIMEOUT_S is reported failed (the edge may offer it again)."""
        now = time.time()
        with self.wakes_lock:
            for uav, pending in self.wakes.items():
                for rid, cmd in list(pending.items()):
                    if now - cmd["queued"] > self.cfg.wake_delivery_timeout_s:
                        del pending[rid]
                        self.acks.put((cmd["id"], "failed", "UAV %s's bridge did not collect the wake within %ss"
                                       % (uav, self.cfg.wake_delivery_timeout_s)))

    def bridge_view(self):
        now = time.time()
        with self.wakes_lock:
            waiting = {uav: len(p) for uav, p in self.wakes.items()}
        return {str(uav): {"address": b.get("address"), "online": now - b["last_seen"] < self.cfg.bridge_timeout_s,
                           "wakes_pending": waiting.get(uav, 0),
                           "last_seen": b["last_seen"], "pico_connected": b.get("pico_connected"),
                           "queue": b.get("queue"), "active": b.get("active"), "children": b.get("children"),
                           "profile": b.get("profile")}
                for uav, b in list(self.bridges.items())}   # a heartbeat may register a bridge meanwhile

    # -- satellite side ------------------------------------------------------------
    def encode(self, events):
        """(wire body, size of the same events as plain JSON) for one uplink batch."""
        self.seq += 1
        packed = msgpack.packb({"middleware": self.cfg.middleware_id, "epoch": self.epoch, "seq": self.seq,
                                "sent_at": time.time(), "events": [compact(ev) for ev in events]})
        z = zlib.compressobj(self.cfg.compression_level, zdict=ZDICT)
        return z.compress(packed) + z.flush(), len(json.dumps(events).encode())

    def collect(self):
        """Next uplink batch: wait for one event, then up to UPLINK_LINGER_S for more (one node visit's readings
        and session result travel together, which compresses far better than two one-event batches)."""
        items = [self.queue.get()]
        deadline = time.time() + self.cfg.uplink_linger_s
        while len(items) < self.cfg.uplink_batch:
            left = deadline - time.time()
            try:
                items.append(self.queue.get(block=left > 0, timeout=left if left > 0 else None))
            except persistqueue.exceptions.Empty:
                break
        return items

    def run_uplink(self):
        backoff = 1
        while True:
            try:
                backoff = self.uplink_once(backoff)
            except Exception:   # e.g. "database is locked": keep the uplink thread alive
                log.exception("uplink error")
                time.sleep(self.cfg.command_retry_s)

    def uplink_once(self, backoff):
        """Send one batch; returns the next back-off."""
        items = self.collect()
        body, raw_len = self.encode(items)
        t0 = time.time()
        try:
            r = self.http.post(self.cfg.edge_url + "/api/v1/edge/ingest", data=body, timeout=self.cfg.edge_timeout_s,
                               headers={"Content-Type": "application/msgpack", "Content-Encoding": "deflate",
                                        "X-Zlib-Dict": ZDICT_ID})
            r.raise_for_status()
        except requests.RequestException as e:
            for item in items:
                self.queue.nack(item)
            self.stats["batches_failed"] += 1
            log.warning("uplink of %d events failed (%s); retry in %ss", len(items), e, backoff)
            time.sleep(backoff)
            return min(backoff * 2, self.cfg.uplink_backoff_max_s)
        for item in items:
            self.queue.ack(item)
        self.queue.clear_acked_data(max_delete=0, keep_latest=0)   # persist-queue keeps acked rows otherwise
        self.stats.update(batches_ok=self.stats["batches_ok"] + 1, last_ok=time.time(),
                          events_sent=self.stats["events_sent"] + len(items),
                          raw_bytes=self.stats["raw_bytes"] + raw_len,
                          wire_bytes=self.stats["wire_bytes"] + len(body),
                          last_rtt_ms=round((time.time() - t0) * 1000))
        time.sleep(1 / self.cfg.uplink_rate)
        return 1

    def run_commands(self):
        while True:
            try:
                r = self.http.get(self.cfg.edge_url + "/api/v1/edge/commands",
                                  params={"middleware": self.cfg.middleware_id, "wait": self.cfg.command_wait_s},
                                  timeout=self.cfg.command_wait_s + self.cfg.edge_timeout_s)
                r.raise_for_status()
                for cmd in r.json().get("commands", []):
                    self.dispatch(cmd)
            except Exception as e:   # network errors and anything unexpected: poll again
                log.warning("command poll failed: %s", e)
                time.sleep(self.cfg.command_retry_s)

    def dispatch(self, cmd):
        """Hold one wake command for its drone's next heartbeat; it is acknowledged once the bridge confirms it."""
        self.stats["commands"] += 1
        uav = int(cmd.get("uav") or 0)
        bridge = self.bridges.get(uav)
        if not bridge or time.time() - bridge["last_seen"] > self.cfg.bridge_timeout_s:
            self.acks.put((cmd["id"], "no_bridge", "no bridge registered for UAV %s" % cmd.get("uav")))
            return
        with self.wakes_lock:
            pending = self.wakes.setdefault(uav, {})
            rid = str(cmd["id"])
            if rid not in pending:   # the edge re-offers a command it has no answer for: keep the first
                pending[rid] = {"id": cmd["id"], "node": cmd.get("node"), "queued": time.time()}
            self.fast_until[uav] = time.time() + self.cfg.bridge_fast_window_s

    def run_acks(self):
        """Acknowledge commands to the edge (delivered, failed, no_bridge) without holding up a heartbeat answer."""
        while True:
            cmd_id, status, detail = self.acks.get()
            if status != "delivered":
                self.stats["commands_failed"] += 1
            try:
                self.http.post(self.cfg.edge_url + "/api/v1/edge/commands/%s/ack" % cmd_id,
                               json={"status": status, "detail": detail, "middleware": self.cfg.middleware_id},
                               timeout=self.cfg.edge_timeout_s)
            except requests.RequestException as e:
                log.warning("ack for command %s failed: %s", cmd_id, e)

    def status(self):
        s = self.stats
        ratio = 1 - s["wire_bytes"] / s["raw_bytes"] if s["raw_bytes"] else None
        return {"middleware": self.cfg.middleware_id, "profile": self.cfg.agd_profile,
                "up_s": int(time.time() - self.started), "queue": self.queue.qsize(), "epoch": self.epoch,
                "seq": self.seq, "stats": s, "compression": round(ratio, 3) if ratio is not None else None,
                "bridges": self.bridge_view(), "children": {c.name: c.status() for c in self.children}}

    def run_heartbeat(self):
        while True:
            self.expire_wakes()
            try:
                self.http.post(self.cfg.edge_url + "/api/v1/edge/heartbeat", json=self.status(),
                               timeout=self.cfg.edge_timeout_s)
            except Exception as e:
                log.info("edge heartbeat failed: %s", e)
            time.sleep(self.cfg.heartbeat_s)


def create_app(relay):
    app = Flask(__name__)
    app.config["relay"] = relay

    @app.before_request
    def authorize():
        if request.path.startswith("/api/") and not hmac.compare_digest(
                request.headers.get("X-Proxy-Token", ""), relay.cfg.proxy_api_token):
            return jsonify(success=False, error="Unauthorized"), 403

    @app.get("/health")
    def health():
        return jsonify(status="ok", queue=relay.queue.qsize(), last_uplink_ok=relay.stats["last_ok"],
                       bridges_online=sum(b["online"] for b in relay.bridge_view().values()))

    @app.get("/api/v1/status")
    def status():
        return jsonify(relay.status())

    @app.post("/api/v1/bridge/events")
    def events():
        body = request.get_json(silent=True) or {}
        evs = body.get("events")
        if not isinstance(evs, list) or not all(isinstance(e, dict) and EVENT_ID.match(str(e.get("id"))) and e.get("type")
                                                for e in evs):
            return jsonify(success=False, error="events must be a list of {id: 16 hex digits, type, ...}"), 400
        relay.accept(evs)
        return jsonify(success=True, accepted=len(evs))

    @app.post("/api/v1/bridge/heartbeat")
    def heartbeat():
        body = request.get_json(silent=True) or {}
        if "uav" not in body:
            return jsonify(success=False, error="uav required"), 400
        return jsonify(success=True, **relay.register(body, request.remote_addr))

    return app
