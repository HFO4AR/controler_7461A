#!/usr/bin/env python3
"""停止后读取波形，再恢复运行：python3 tools/scope_stopread.py [IP]"""
import socket
import struct
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
s = socket.create_connection((HOST, 5025), timeout=8)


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
                if len(buf) >= i + 2 + nd + ln + 1:
                    rest = buf[i + 2 + nd + ln:]
                    if rest.count(b"\n") < 2:
                        time.sleep(0.05)
                        try:
                            s.settimeout(0.2)
                            s.recv(4)
                        except socket.timeout:
                            pass
                        s.settimeout(8)
                    return buf[i + 2 + nd:i + 2 + nd + ln]


def show(tag):
    s.sendall(b":WAVeform:SOURce C1\n:WAVeform:STARt 0\n:WAVeform:INTerval 5000\n:WAVeform:POINt 2000\n:WAVeform:WIDTh WORD\n")
    pre = block(":WAVeform:PREamble?")
    f = lambda o: struct.unpack_from("<f", pre, o)[0]
    i = lambda o: struct.unpack_from("<i", pre, o)[0]
    h = lambda o: struct.unpack_from("<h", pre, o)[0]
    d = lambda o: struct.unpack_from("<d", pre, o)[0]
    print(f"[{tag}] count={i(0x74)} bytes={i(0x3c)} sparse={i(0x88)} vdiv={f(0x9c)} off={f(0xa0)} cpd={f(0xa4)} "
          f"adc={h(0xac)} interval={f(0xb0)} delay={d(0xb4)} tdiv_idx={h(0x144)} probe={f(0x148)}")
    data = block(":WAVeform:DATA?")
    vals = struct.unpack(f"<{len(data)//2}h", data[:len(data)//2*2]) if data else ()
    print(f"[{tag}] DATA {len(data)} 字节；前 8 个码值 {vals[:8]}；min/max {min(vals) if vals else None}/{max(vals) if vals else None}")
    return pre


print("状态:", line(":TRIGger:STATus?"))
s.sendall(b":TRIGger:STOP\n")
time.sleep(0.6)
print("STOP 后:", line(":TRIGger:STATus?"))
pre = show("停止")
print("描述块 0x60-0xC0:", pre[0x60:0xC0].hex(" "))
s.sendall(b":TRIGger:RUN\n")
time.sleep(0.3)
print("已恢复 RUN:", line(":TRIGger:STATus?"))
s.close()
