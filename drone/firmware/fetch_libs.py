"""Fetch the pinned third-party MicroPython drivers listed in libs.lock into lib/ (standard library only).

    python firmware/fetch_libs.py

Files already present with the right SHA-256 are kept; a download with another checksum is refused.
pico.py flash calls fetch() itself.
"""
import hashlib
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")


def pins():
    with open(os.path.join(HERE, "libs.lock")) as f:
        return [line.split() for line in f if line.strip() and not line.startswith("#")]


def fetch():
    for sha, name, url in pins():
        dest = os.path.join(LIB, name)
        if os.path.exists(dest):
            with open(dest, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() == sha:
                    continue
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != sha:
            sys.exit("fetch_libs: checksum mismatch for %s" % url)
        with open(dest, "wb") as f:
            f.write(data)
        print("fetched lib/%s" % name)


if __name__ == "__main__":
    fetch()
