import hashlib
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "idle"

if mode == "idle":
    while True:
        time.sleep(1)
elif mode == "active":
    mib = int(sys.argv[2]) if len(sys.argv) > 2 else 96
    buf = bytearray(mib * 1024 * 1024)
    while True:
        hashlib.sha256(buf).digest()
else:
    raise SystemExit(f"unknown mode: {mode}")
