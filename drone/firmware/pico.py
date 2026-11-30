#!/usr/bin/env python3
"""Find, flash and bench-test the AgriDrone boards from a PC (uses mpremote + pyserial).

  python firmware/pico.py detect                       which USB device is which
  python firmware/pico.py flash receiver --port /dev/ttyACM0
  python firmware/pico.py flash node --port /dev/ttyACM1 --node-id sensor_01
  python firmware/pico.py flash node --port /dev/ttyACM1 --tx-power 2   bench test, boards side by side
  python firmware/pico.py flash node --port /dev/ttyACM1 --no-low-power   USB-powered bench node (no light sleep)
  python firmware/pico.py i2c --port /dev/ttyACM1      BME280 check (expects 0x77)
  python firmware/pico.py wake sensor_01 --port /dev/ttyACM0   full LoRa round trip, no Pi needed
  python firmware/pico.py monitor --port /dev/ttyACM0  print the board's serial output

Install: pip install mpremote pyserial  (MicroPython itself: flash the RPI_PICO2_W
v1.29.0 .uf2 by holding BOOTSEL; `detect` prints the download link).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import serial
from serial.tools import list_ports

FW = os.path.dirname(os.path.abspath(__file__))   # this folder: firmware, configs, fetch_libs.py
sys.path.insert(0, FW)
import fetch_libs  # noqa: E402  (pinned third-party drivers, see firmware/libs.lock)
UF2 = "https://micropython.org/resources/firmware/RPI_PICO2_W-20260824-v1.29.0.uf2"
ROLES = {
    "node": ("ground_node/main.py", "ground_node/sensor_config.json", "sensor_config.json",
             ["agdlink", "_sx126x", "sx126x", "sx1262", "bme280_float"]),
    "receiver": ("receiver/main.py", "receiver/receiver_config.json", "receiver_config.json",
                 ["agdlink", "_sx126x", "sx126x", "sx1262"]),
}
PROBE = ("import os,sys,machine,binascii;f=os.listdir();"
         "print('AGD',binascii.hexlify(machine.unique_id()).decode(),"
         "'.'.join(str(x) for x in sys.implementation.version[:3]),"
         "'node' if 'sensor_config.json' in f else 'receiver' if 'receiver_config.json' in f else 'empty',"
         "os.uname().machine)")


def mpremote(port, *args, check=True, timeout=120):
    for _ in range(20):  # a board that was just reset needs a moment to re-enumerate on USB
        if os.path.exists(port) or not port.startswith("/dev/"):
            break
        time.sleep(0.5)
    cmd = ["mpremote", "connect", port, *args]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and out.returncode != 0:
        sys.exit("mpremote failed: %s\n%s\n(a ground node in low-power mode ignores USB input: replug it and run "
                 "this command within 15 s)" % (" ".join(cmd), out.stderr.strip()))
    return out.stdout


def detect(_args):
    found = False
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        vid, pid = p.vid or 0, p.pid or 0
        if vid == 0x2E8A and pid == 0x0005:
            found = True
            try:
                # probing stops main.py (and its watchdog keeps running): restart the board right after
                line = [ln for ln in mpremote(p.device, "exec", PROBE, "+", "reset", timeout=20).splitlines()
                        if ln.startswith("AGD")][0].split(" ", 3)
                uid, ver, rest = line[1], line[2], line[3]
                role, machine_name = rest.split(" ", 1)
                print("%-14s MicroPython board %s  uid=%s  fw=%s  role=%s" % (
                    p.device, machine_name, uid, ver, role))
                if role == "empty":
                    print("%-14s   -> not flashed yet: run `flash node` or `flash receiver`" % "")
            except (IndexError, subprocess.TimeoutExpired):
                print("%-14s MicroPython board (busy: a node in low-power mode ignores USB input; replug it and run the command within 15 s)" % p.device)
        elif vid in (0x0525, 0x1D6B):
            found = True
            print("%-14s Linux USB gadget serial (likely the Raspberry Pi 5): %s" % (p.device, p.description))
        elif vid == 0x2E8A:
            found = True
            print("%-14s Raspberry Pi device %04x:%04x %s" % (p.device, vid, pid, p.description))
    for base in ("/media/%s" % os.environ.get("USER", ""), "/run/media/%s" % os.environ.get("USER", "")):
        if os.path.isdir(base):
            for d in os.listdir(base):
                if os.path.exists(os.path.join(base, d, "INFO_UF2.TXT")):
                    found = True
                    print("%-14s board in BOOTSEL mode: copy MicroPython onto it:\n    %s" % (
                        os.path.join(base, d), UF2))
    for name in sorted(os.listdir("/sys/class/net")):
        driver = os.path.realpath("/sys/class/net/%s/device/driver" % name)
        if os.path.basename(driver) in ("cdc_ether", "rndis_host", "cdc_ncm"):
            found = True
            print("%-14s USB network gadget (Raspberry Pi 5 over USB-C?): try ssh <user>@raspberrypi.local" % name)
    if not found:
        print("No boards found. Check the USB cables are data cables and the boards are powered.")


def build(role, node_id, out, tx_power=None, low_power=None):
    main, cfg, cfg_name, libs = ROLES[role]
    os.makedirs(os.path.join(out, "lib"))
    fetch_libs.fetch()
    cross = shutil.which("mpy-cross") or os.path.expanduser("~/.cache/agd/micropython/mpy-cross/build/mpy-cross")
    for lib in libs:
        src = os.path.join(FW, "lib", lib + ".py")
        if os.path.exists(cross):  # precompiled bytecode loads faster and saves RAM on the Pico
            subprocess.run([cross, "-o", os.path.join(out, "lib", lib + ".mpy"), src], check=True)
        else:
            shutil.copy(src, os.path.join(out, "lib"))
    shutil.copy(os.path.join(FW, main), os.path.join(out, "main.py"))
    with open(os.path.join(FW, cfg)) as f:
        conf = json.load(f)
    if node_id:
        conf["node_id"] = node_id
    if tx_power is not None:
        conf["lora_tx_power"] = tx_power
    if low_power is not None:
        conf["low_power"] = low_power
    with open(os.path.join(out, cfg_name), "w") as f:
        json.dump(conf, f, indent=4)
    return conf


def flash(args):
    with tempfile.TemporaryDirectory() as tmp:
        conf = build(args.role, args.node_id, tmp, args.tx_power, args.low_power)
        mk = "import os\ntry:\n os.mkdir('lib')\nexcept OSError:\n pass"
        cmds = ["exec", mk]
        for name in sorted(os.listdir(os.path.join(tmp, "lib"))):
            cmds += ["+", "fs", "cp", os.path.join(tmp, "lib", name), ":lib/" + name]
        for name in sorted(os.listdir(tmp)):
            if name != "lib":
                cmds += ["+", "fs", "cp", os.path.join(tmp, name), ":" + name]
        mpremote(args.port, *cmds, "+", "reset")
    print("Flashed %s on %s%s at %d dBm. Antenna on before it transmits!" % (
        args.role, args.port, " as %s" % conf.get("node_id") if args.role == "node" else "", conf["lora_tx_power"]))
    if conf["lora_tx_power"] < 22:
        print("Reduced power for the bench: flash again without --tx-power before field use.")


def i2c(args):
    out = mpremote(args.port, "exec",
                   "from machine import I2C,Pin;print('I2C',I2C(0,sda=Pin(4),scl=Pin(5),freq=100000).scan())",
                   "+", "reset")
    addrs = json.loads(out.split("I2C", 1)[1].strip())
    print("I2C0 devices:", [hex(a) for a in addrs])
    print("BME280 OK at 0x%02x" % ([a for a in addrs if a in (0x76, 0x77)] or [0])[0]
          if set(addrs) & {0x76, 0x77} else "No BME280: check SDA->D/4, SCL->C/5, VCC->3V3, GND")


def open_port(port):
    ser = serial.serial_for_url(port, 115200, timeout=0.2)
    ser.reset_input_buffer()
    return ser


def wake(args):
    """Send WAKE like the Pi bridge does (repeat until the node answers) and print the result."""
    ser = open_port(args.port)
    sid = int(time.time()) & 0xFFFF
    for attempt in range(1, args.attempts + 1):
        ser.write((json.dumps({"cmd": "wake", "node": args.node, "sid": sid, "utc": int(time.time())}) + "\n").encode())
        end = time.time() + 4
        while time.time() < end:
            line = ser.readline().decode(errors="replace").strip()
            if not line:
                continue
            print(line)
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("ev") == "data":
                end = time.time() + 4  # node is uploading; wait for its last packet
                if not ev.get("more"):
                    print("Round trip OK after %d WAKE(s): %s sent %d records, RSSI %s dBm, SNR %s dB" % (
                        attempt, ev["node"], len(ev["recs"]), ev["rssi"], ev["snr"]))
                    return
    sys.exit("No data from %s after %d WAKEs (node powered? same lora_freq? antennas on?)" % (
        args.node, args.attempts))


def monitor(args):
    ser = open_port(args.port)
    while True:
        line = ser.readline()
        if line:
            print(line.decode(errors="replace").rstrip())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("detect").set_defaults(fn=detect)
    f = sub.add_parser("flash")
    f.add_argument("role", choices=sorted(ROLES))
    f.add_argument("--port", required=True)
    f.add_argument("--node-id")
    f.add_argument("--tx-power", type=int, choices=range(-9, 23), metavar="DBM",
                   help="override lora_tx_power (-9..22); e.g. 2 when both boards sit side by side")
    f.add_argument("--low-power", action=argparse.BooleanOptionalAction,
                   help="node: machine.lightsleep between radio checks (default from sensor_config.json: on)")
    f.set_defaults(fn=flash)
    for name, fn in (("i2c", i2c), ("monitor", monitor)):
        p = sub.add_parser(name)
        p.add_argument("--port", required=True)
        p.set_defaults(fn=fn)
    w = sub.add_parser("wake")
    w.add_argument("node")
    w.add_argument("--port", required=True)
    w.add_argument("--attempts", type=int, default=6)
    w.set_defaults(fn=wake)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
