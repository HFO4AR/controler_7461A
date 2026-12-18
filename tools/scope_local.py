#!/usr/bin/env python3
"""解除示波器远程锁定（:SYSTem:REMote OFF）并观察采集状态：python3 tools/scope_local.py [IP]"""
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


print("远程状态:", line(":SYSTem:REMote?"), " 触发状态:", line(":TRIGger:STATus?"))
s.sendall(b":SYSTem:REMote OFF\n")
time.sleep(0.5)
print("发送 :SYSTem:REMote OFF 后:", line(":SYSTem:REMote?"))
for i in range(10):
    time.sleep(0.5)
    print(f"  {0.5 * (i + 1):.1f}s 触发状态:", line(":TRIGger:STATus?"))
s.close()
