"""AgriDrone Pi 5 bridge: receiver Pico (USB serial) <-> base-station middleware (HTTP).

* Keeps the serial link to the receiver Pico open (found by its USB vendor id, or any pyserial URL).
* Runs wake sessions one at a time: WAKE is repeated until the ground node answers, then its
  backlog is collected (the Pico ACKs every LoRa packet).
* Every reading and session result goes into an on-disk SQLite queue and is pushed to the
  middleware with retries, so data survives WiFi dropouts and reboots.
* Sends a heartbeat to the middleware (with the state of the Pico, MAVProxy and the autopilot); the answer carries the wake
  commands for this drone and how soon to send the next heartbeat (every second while wakes are under way). Every
  connection is opened from here, so nothing needs to reach the Pi 5 through the VPN/NAT. Each wake received is
  confirmed in the next heartbeat; the middleware repeats it until then (repeats run once: WAKE_DEDUPE_S).
"""
import hmac
import json
import logging
import queue
import re
import secrets
import threading
import time

import persistqueue
import requests
import serial
from cachetools import TTLCache
from flask import Flask, jsonify, request
from serial.tools import list_ports

log = logging.getLogger("bridge")
NODE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,16}$")


def find_pico(vid):
    """Device path of the first USB serial port with this vendor id (Raspberry Pi = 2e8a)."""
    return next((p.device for p in list_ports.comports() if p.vid is not None and "%04x" % p.vid == vid.lower()), None)


class Pico:
    """Auto-reconnecting JSON-lines link to the receiver Pico."""

    def __init__(self, cfg, on_event):
        self.cfg, self.on_event = cfg, on_event
        self.ser = None
        self.port = None
        self.lock = threading.Lock()
        self.last_event = 0.0
        self.status = {}

    @property
    def connected(self):
        return self.ser is not None and time.time() - self.last_event < self.cfg.pico_stale_s

    def send(self, cmd):
        with self.lock:
            if self.ser is None:
                return False
            try:
                self.ser.write((json.dumps(cmd) + "\n").encode())
                return True
            except (serial.SerialException, OSError) as e:
                log.warning("pico write failed: %s", e)
                return False

    def run(self):
        while True:
            url = self.cfg.pico_serial_port
            if url == "auto":
                url = find_pico(self.cfg.pico_usb_vid)
            ser = None
            try:
                if url is None:
                    raise serial.SerialException("no USB device with vendor id %s" % self.cfg.pico_usb_vid)
                ser = serial.serial_for_url(url, self.cfg.pico_baud, timeout=1)
                with self.lock:
                    self.ser, self.port = ser, url
                log.info("pico connected on %s", url)
                self.send({"cmd": "status"})
                while True:
                    line = ser.readline()
                    if line:
                        self.dispatch(line)
            except Exception as e:   # unplugged, re-enumerated, or a bad line: reconnect
                with self.lock:
                    self.ser = None
                if ser is not None:
                    ser.close()
                log.warning("pico link down (%s); retrying in %ss", e, self.cfg.pico_reconnect_s)
                time.sleep(self.cfg.pico_reconnect_s)

    def dispatch(self, raw):
        text = raw.decode(errors="replace").strip()
        try:
            ev = json.loads(text)
        except ValueError:
            log.info("pico: %s", text)  # boot banners, tracebacks
            return
        if not isinstance(ev, dict):
            return
        self.last_event = time.time()
        if ev.get("ev") in ("boot", "hb", "status"):
            self.status = ev
        self.on_event(ev)


class Bridge:
    def __init__(self, cfg, children=()):
        self.cfg = cfg
        self.children = list(children)
        outbox = cfg.data_dir / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        self.outbox = persistqueue.SQLiteAckQueue(str(outbox), multithreading=True, auto_resume=True)
        self.pico = Pico(cfg, self.on_event)
        self.jobs = queue.Queue()
        self.replies = queue.Queue()
        # request id -> job for WAKE_DEDUPE_S: a wake the edge re-offers (its long-poll answer was lost) runs once;
        # after that window the id may come back for a new wake (the edge's command ids restart with a new database)
        self.requests = TTLCache(maxsize=256, ttl=cfg.wake_dedupe_s)
        self.requests_lock = threading.Lock()
        self.active = None
        self.sid = int(time.time()) & 0xFFFF
        self.started = time.time()
        self.http = requests.Session()
        self.http.headers["X-Proxy-Token"] = cfg.proxy_api_token
        self.stats = {"sessions": 0, "ok": 0, "uploaded": 0, "upload_errors": 0}
        self.wakes_received = set()   # request ids from heartbeat answers, confirmed in the next heartbeat

    def start(self):
        for target in (self.pico.run, self.run_sessions, self.run_uploads, self.run_heartbeat):
            threading.Thread(target=target, daemon=True, name=target.__name__).start()
        return self

    def event(self, kind, **fields):
        self.outbox.put(dict(fields, id=secrets.token_hex(8), type=kind, uav=self.cfg.uav_sysid))   # 64-bit event id

    # -- pico events -------------------------------------------------------
    def on_event(self, ev):
        kind = ev.get("ev")
        if kind == "data":  # always forwarded, even if it arrives after its session ended
            self.event("readings", node=ev["node"], sid=ev["sid"], seq=ev.get("seq"),
                       collected_at=time.time(), rssi=ev.get("rssi"), snr=ev.get("snr"),
                       batt_mv=ev.get("batt_mv"), recs=ev.get("recs", []))
        elif kind == "err":
            log.warning("pico error: %s", ev.get("msg"))
        job = self.active
        if job and kind in ("wake_tx", "data") and ev.get("node") == job["node"] and ev.get("sid") == job["sid"]:
            self.replies.put(ev)

    # -- wake sessions -------------------------------------------------------
    def request_wake(self, node, request_id=None):
        with self.requests_lock:
            if request_id and request_id in self.requests:
                return self.requests[request_id]
            self.sid = (self.sid + 1) & 0xFFFF
            job = {"node": node, "sid": self.sid, "request_id": request_id}
            if request_id:
                self.requests[request_id] = job
        self.jobs.put(job)
        return job

    def run_sessions(self):
        while True:
            try:
                self.run_session()
            except Exception:   # keep serving wakes whatever one session did
                log.exception("session error")

    def run_session(self):
        job = self.jobs.get()
        while not self.replies.empty():
            self.replies.get_nowait()
        self.active = job
        started = time.time()
        try:
            result = self.session(job)
        finally:
            self.active = None
        self.stats["sessions"] += 1
        self.stats["ok"] += result["status"] == "ok"
        self.event("session", node=job["node"], sid=job["sid"], request_id=job["request_id"],
                   started_at=started, finished_at=time.time(), **result)
        log.info("session %s/%s: %s", job["node"], job["sid"], result)

    def _reply(self, timeout, kind):
        end = time.time() + timeout
        while (left := end - time.time()) > 0:
            try:
                ev = self.replies.get(timeout=left)
            except queue.Empty:
                return None
            if ev["ev"] == kind:
                return ev
        return None

    def session(self, job):
        """WAKE until the node answers, then collect until its last packet (more=False)."""
        res = {"status": "no_response", "attempts": 0, "records": 0, "rssi": None, "snr": None}
        data = None
        while data is None and res["attempts"] < self.cfg.wake_attempts:
            res["attempts"] += 1
            if not self.pico.send({"cmd": "wake", "node": job["node"], "sid": job["sid"], "utc": int(time.time())}):
                res["status"] = "pico_offline"
                return res
            tx = self._reply(self.cfg.wake_tx_timeout_s, "wake_tx")
            if tx is None:
                res["status"] = "pico_timeout"
                continue
            if not tx.get("ok"):
                if tx.get("err") == "duty":
                    res["status"] = "duty_cycle"
                    return res
                continue
            data = self._reply(self.cfg.wake_reply_s, "data")
        if data is None:
            return res
        res["status"] = "partial"
        while data is not None:
            res["records"] += len(data.get("recs", []))
            res["rssi"], res["snr"] = data.get("rssi"), data.get("snr")
            if not data.get("more"):
                res["status"] = "ok"
                break
            data = self._reply(self.cfg.data_idle_s, "data")
        return res

    # -- upstream ----------------------------------------------------------------
    def run_uploads(self):
        backoff = 1
        while True:
            try:
                backoff = self.upload_once(backoff)
            except Exception:   # e.g. "database is locked": keep the upload thread alive
                log.exception("upload error")
                time.sleep(self.cfg.pico_reconnect_s)

    def upload_once(self, backoff):
        """Upload one batch from the outbox; returns the next back-off."""
        items = [self.outbox.get()]
        while len(items) < self.cfg.upload_batch:
            try:
                items.append(self.outbox.get(block=False))
            except persistqueue.exceptions.Empty:
                break
        try:
            r = self.http.post(self.cfg.middleware_url + "/api/v1/bridge/events",
                               json={"bridge": self.cfg.bridge_id, "events": items},
                               timeout=self.cfg.upload_timeout_s)
            r.raise_for_status()
            for item in items:
                self.outbox.ack(item)
            self.outbox.clear_acked_data(max_delete=0, keep_latest=0)   # persist-queue keeps acked rows otherwise
            self.stats["uploaded"] += len(items)
            return 1
        except requests.RequestException as e:
            for item in items:
                self.outbox.nack(item)
            self.stats["upload_errors"] += 1
            log.warning("upload of %d events failed (%s); retry in %ss", len(items), e, backoff)
            time.sleep(backoff)
            return min(backoff * 2, self.cfg.upload_backoff_max_s)

    def status(self):
        return {"bridge": self.cfg.bridge_id, "uav": self.cfg.uav_sysid, "pico_connected": self.pico.connected,
                "pico_port": self.pico.port, "pico": self.pico.status, "queue": self.outbox.qsize(),
                "pending_wakes": self.jobs.qsize(), "active": self.active, "up_s": int(time.time() - self.started),
                "stats": self.stats, "children": {c.name: c.status() for c in self.children},
                "profile": self.cfg.agd_profile}

    def run_heartbeat(self):
        while True:
            time.sleep(self.heartbeat_once())

    def heartbeat_once(self):
        """One heartbeat: confirm the wakes received so far, queue the wakes in the answer; returns the next interval."""
        confirm = sorted(self.wakes_received)
        body = dict(self.status(), port=self.cfg.bridge_port, wakes_received=confirm)
        try:
            r = self.http.post(self.cfg.middleware_url + "/api/v1/bridge/heartbeat", json=body,
                               timeout=self.cfg.heartbeat_timeout_s)
            r.raise_for_status()
            answer = r.json()
        except Exception as e:
            log.debug("heartbeat failed: %s", e)
            return self.cfg.heartbeat_s
        self.wakes_received.difference_update(confirm)
        for wake in answer.get("wakes") or []:
            node, rid = str(wake.get("node") or ""), str(wake.get("request_id") or "")
            if NODE_ID.match(node) and rid:
                job = self.request_wake(node, rid)
                self.wakes_received.add(rid)
                log.info("wake %s for %s from the middleware (sid %s)", rid, node, job["sid"])
        fast = answer.get("next_heartbeat_s")
        return min(float(fast), self.cfg.heartbeat_s) if isinstance(fast, (int, float)) and fast > 0 else self.cfg.heartbeat_s


def create_app(bridge):
    app = Flask(__name__)
    app.config["bridge"] = bridge

    def authorized():
        return hmac.compare_digest(request.headers.get("X-Proxy-Token", ""), bridge.cfg.proxy_api_token)

    @app.get("/health")
    def health():
        return jsonify(dict(bridge.status(), status="ok"))

    @app.post("/api/wake")
    def wake():
        if not authorized():
            return jsonify(success=False, error="Unauthorized"), 403
        data = request.get_json(silent=True) or {}
        node = str(data.get("node") or "")
        if not NODE_ID.match(node):
            return jsonify(success=False, error="node must match %s" % NODE_ID.pattern), 400
        job = bridge.request_wake(node, data.get("request_id"))
        return jsonify(success=True, sid=job["sid"], queued=bridge.jobs.qsize()), 202

    return app
