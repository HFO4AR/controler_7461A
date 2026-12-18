#!/usr/bin/env python3
"""快速查看示波器采集是否在进行：python3 tools/scope_state.py [IP] [秒数]"""
import socket
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
SECS = float(sys.argv[2]) if len(sys.argv) > 2 else 3
s = socket.create_connection((HOST, 5025), timeout=5)


def q(c):
    s.sendall((c + "\n").encode())
    b = b""
    while not b.endswith(b"\n"):
        b += s.recv(65536)
    return b.decode(errors="replace").strip()


t0 = time.time()
while time.time() - t0 < SECS:
    print(f"{time.time() - t0:4.1f}s 采集计数={q(':ACQuire:NUMAcq?')} 状态={q(':TRIGger:STATus?')} 远程={q(':SYSTem:REMote?')}")
    time.sleep(0.5)
print("时基", q(":TIMebase:SCALe?"), "触发", q(":TRIGger:MODE?"), "存储", q(":ACQuire:MDEPth?"),
      "采集方式", q(":ACQuire:TYPE?"), "触发源", q(":TRIGger:EDGE:SOURce?"), "电平", q(":TRIGger:EDGE:LEVel?"))
s.close()
