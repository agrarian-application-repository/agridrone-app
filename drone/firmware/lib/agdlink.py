"""AgriDrone LoRa link layer, shared by the ground node and the drone receiver.

Runs on MicroPython (Pico 2 W).

Packet format (little-endian, <= 255 bytes, LoRa CRC on). Binary instead of
JSON keeps a 20-record backlog in one packet (~4x less airtime):
  header   : ver u8 | type u8 | session u16 | id_len u8 | node_id
  WAKE 'W' : utc u32                      (sent with a long preamble)
  DATA 'D' : seq u8 | flags u8 | batt_mv u16 | n u8 | n x record
             record = ts u32 | temp i16 (0.01 C) | hum u16 (0.01 %) | pres u16 (0.1 hPa)
  ACK  'A' : seq u8
"""
import json
import struct
import time

try:
    from time import ticks_ms, ticks_diff, ticks_add, sleep_ms
except ImportError:  # CPython
    def ticks_ms():
        return int(time.monotonic() * 1000)

    def ticks_diff(a, b):
        return a - b

    def ticks_add(a, b):
        return a + b

    def sleep_ms(ms):
        time.sleep(ms / 1000)

VERSION = 1
WAKE, DATA, ACK = 0x57, 0x44, 0x41
KINDS = {WAKE: "W", DATA: "D", ACK: "A"}
MORE = 0x01
REC = "<IhHH"
REC_SIZE = 10
MAX_RECORDS = 20
MAX_ID = 16
NO_TEMP = -32768
NO_U16 = 0xFFFF

# Radio settings every board's config file must contain (values: ground_node/sensor_config.json,
# receiver/receiver_config.json; the Waveshare Pico-LoRa-SX1262 HAT has BUSY on GP2, not GP14).
RADIO_KEYS = ("lora_freq", "lora_bw", "lora_sf", "lora_cr", "lora_tx_power", "lora_sync_word", "lora_preamble",
              "lora_wake_preamble", "lora_tcxo_v", "lora_duty_cycle", "lora_spi", "lora_sck", "lora_mosi",
              "lora_miso", "lora_nss", "lora_reset", "lora_busy", "lora_dio1")

EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0
SYNCED_AFTER = 1704067200  # 2024-01-01: rp2 boots its RTC at 2021-01-01, so earlier stamps are unsynced


def unix_time():
    return int(time.time()) + EPOCH_OFFSET


def load_config(path, keys):
    """The board's JSON configuration; every key in `keys` must be present (there are no built-in defaults)."""
    with open(path) as f:
        cfg = json.load(f)
    missing = [k for k in keys if k not in cfg]
    if missing:
        raise ValueError("%s lacks %s" % (path, ", ".join(missing)))
    return cfg


# -- packets ------------------------------------------------------------------
def _header(kind, sid, node):
    nid = node.encode()[:MAX_ID]
    return struct.pack("<BBHB", VERSION, kind, sid & 0xFFFF, len(nid)) + nid


def wake(node, sid, utc=0):
    return _header(WAKE, sid, node) + struct.pack("<I", max(0, utc))


def ack(node, sid, seq):
    return _header(ACK, sid, node) + struct.pack("<B", seq & 0xFF)


def data(node, sid, seq, more, batt_mv, records):
    head = _header(DATA, sid, node) + struct.pack(
        "<BBHB", seq & 0xFF, MORE if more else 0, max(0, min(batt_mv, 0xFFFF)), len(records))
    return head + b"".join(records)


def _scaled(value, scale, lo, hi, missing):
    return missing if value is None else max(lo, min(hi, int(round(value * scale))))


def pack_record(ts, temp, hum, pres):
    return struct.pack(REC, max(0, ts),
                       _scaled(temp, 100, -32767, 32767, NO_TEMP),
                       _scaled(hum, 100, 0, 0xFFFE, NO_U16),
                       _scaled(pres, 10, 0, 0xFFFE, NO_U16))


def unpack_record(buf, off=0):
    ts, t, h, p = struct.unpack_from(REC, buf, off)
    return [ts, None if t == NO_TEMP else t / 100, None if h == NO_U16 else h / 100,
            None if p == NO_U16 else p / 10]


def decode(pkt):
    """Packet -> dict, or None for foreign or truncated frames."""
    try:
        ver, kind, sid, n = struct.unpack_from("<BBHB", pkt)
        if ver != VERSION or kind not in KINDS:
            return None
        off = 5 + n
        msg = {"t": KINDS[kind], "sid": sid, "node": bytes(pkt[5:off]).decode()}
        if kind == WAKE:
            msg["utc"] = struct.unpack_from("<I", pkt, off)[0]
        elif kind == ACK:
            msg["seq"] = pkt[off]
        else:
            seq, flags, batt, count = struct.unpack_from("<BBHB", pkt, off)
            off += 5
            if len(pkt) < off + count * REC_SIZE:
                return None
            msg.update(seq=seq, more=bool(flags & MORE), batt_mv=batt,
                       recs=[unpack_record(pkt, off + i * REC_SIZE) for i in range(count)])
        return msg
    except Exception:
        return None


# -- regulatory airtime budget ---------------------------------------------------
def duty_limit(freq_hz):
    """ETSI EN 300 220 / ERC/REC 70-03 duty cycle for the sub-band of freq_hz."""
    f = freq_hz / 1e6
    if 869.4 <= f <= 869.65:
        return 0.10
    if 868.7 <= f <= 869.2:
        return 0.001
    return 0.01


class DutyCycle:
    """Rolling one-hour transmit-time budget."""

    def __init__(self, ratio, window_ms=3600000):
        self.budget = ratio * window_ms
        self.window = window_ms
        self.log = []

    def used(self, now):
        self.log = [e for e in self.log if ticks_diff(now, e[0]) < self.window]
        return sum(e[1] for e in self.log)

    def allows(self, airtime_ms, now):
        return self.used(now) + airtime_ms <= self.budget

    def spend(self, airtime_ms, now):
        self.log.append((now, airtime_ms))


# -- radio --------------------------------------------------------------------
def open_radio(cfg):
    from sx1262 import SX1262
    sx = SX1262(spi_bus=cfg["lora_spi"], clk=cfg["lora_sck"], mosi=cfg["lora_mosi"],
                miso=cfg["lora_miso"], cs=cfg["lora_nss"], irq=cfg["lora_dio1"],
                rst=cfg["lora_reset"], gpio=cfg["lora_busy"])
    sx.begin(freq=cfg["lora_freq"] / 1e6, bw=cfg["lora_bw"] / 1e3, sf=cfg["lora_sf"],
             cr=cfg["lora_cr"], syncWord=cfg["lora_sync_word"], power=cfg["lora_tx_power"],
             currentLimit=140.0, preambleLength=cfg["lora_preamble"], implicit=False,
             crcOn=True, txIq=False, rxIq=False, tcxoVoltage=cfg["lora_tcxo_v"],
             useRegulatorLDO=False, blocking=True)
    return sx


class Link:
    """Radio + duty-cycle bookkeeping shared by both boards."""

    def __init__(self, radio, cfg):
        self.radio = radio
        self.preamble = cfg["lora_preamble"]
        ratio = cfg["lora_duty_cycle"]
        self.duty = DutyCycle(duty_limit(cfg["lora_freq"]) if ratio is None else ratio)
        self.tx_count = 0
        self.rx_count = 0

    def send(self, pkt, preamble=None):
        """Blocking transmit -> (ok, error, airtime_ms); error is None, 'duty' or 'tx'."""
        if preamble:
            self.radio.setPreambleLength(preamble)
        try:
            air = self.radio.getTimeOnAir(len(pkt)) / 1000
            if not self.duty.allows(air, ticks_ms()):
                return False, "duty", air
            try:
                ok = self.radio.transmit(pkt, len(pkt)) == 0
            except AssertionError:
                ok = False
            self.duty.spend(air, ticks_ms())
            self.tx_count += 1
            return ok, None if ok else "tx", air
        finally:
            if preamble:
                self.radio.setPreambleLength(self.preamble)

    def pending(self):
        return bool(self.radio.irq.value())

    def read(self):
        """Read the packet waiting in the radio -> (decoded msg or None, rssi, snr)."""
        n = self.radio.getPacketLength()
        buf = bytearray(n)
        try:
            self.radio.readData(memoryview(buf), n)
        except AssertionError:  # CRC or header error
            return None, 0, 0
        self.rx_count += 1
        return decode(buf), self.radio.getRSSI(), self.radio.getSNR()

    def recv(self, timeout_ms):
        """Blocking single receive -> decoded msg or None on timeout/garbage."""
        pkt, state = self.radio.recv(0, True, max(1, timeout_ms))
        if not pkt or state != 0:
            return None
        self.rx_count += 1
        return decode(pkt)
