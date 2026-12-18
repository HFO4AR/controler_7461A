#!/usr/bin/env python3
"""等价于面板上按 STOP 再按 RUN，然后观察采集状态：python3 tools/scope_kick.py [IP]"""
import socket
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
s = socket.create_connection((HOST, 5025), timeout=5)


def line(cmd):
    s.sendall((cmd + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()


print("之前:", line(":TRIGger:STATus?"), line(":TRIGger:MODE?"), "MEASure:", line(":MEASure?"))
s.sendall(b":TRIGger:STOP\n")
time.sleep(0.5)
print("STOP 后:", line(":TRIGger:STATus?"))
s.sendall(b":TRIGger:RUN\n")
for i in range(8):
    time.sleep(0.75)
    print(f"RUN 后 {0.75 * (i + 1):.1f}s:", line(":TRIGger:STATus?"))
print("ACQ:POIN", line(":ACQuire:POINts?"), "SRAT", line(":ACQuire:SRATe?"), "TIM", line(":TIMebase:SCALe?"),
      "ACQ:MODE", line(":ACQuire:MODE?") if True else "")
s.close()
