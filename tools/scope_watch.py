#!/usr/bin/env python3
"""观察示波器采集状态（只读）：python3 tools/scope_watch.py [IP] [秒数] [查询间隔]"""
import socket
import struct
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
SECS = float(sys.argv[2]) if len(sys.argv) > 2 else 8
GAP = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
s = socket.create_connection((HOST, 5025), timeout=5)


def line(cmd):
    s.sendall((cmd + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()


def block(cmd):
    s.sendall((cmd + "\n").encode())
    buf = b""
    while True:
        buf += s.recv(1 << 20)
        i = buf.find(b"#")
        if i >= 0 and len(buf) > i + 2:
            nd = buf[i + 1] - 48
            if len(buf) >= i + 2 + nd:
                ln = int(buf[i + 2:i + 2 + nd])
                if len(buf) >= i + 2 + nd + ln:
                    body = buf[i + 2 + nd:i + 2 + nd + ln]
                    time.sleep(0.05)
                    s.setblocking(False)
                    try:
                        s.recv(16)
                    except BlockingIOError:
                        pass
                    s.setblocking(True)
                    s.settimeout(5)
                    return body


t0 = time.time()
while time.time() - t0 < SECS:
    st = line(":TRIGger:STATus?")
    print(f"{time.time() - t0:5.1f}s  status={st}", flush=True)
    time.sleep(GAP)
pre = block(":WAVeform:PREamble?")
print("count@0x74 =", struct.unpack_from("<i", pre, 0x74)[0], " vdiv@0x9c =", struct.unpack_from("<f", pre, 0x9C)[0])
s.close()
