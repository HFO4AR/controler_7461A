#!/usr/bin/env python3
"""示波器波形读取诊断：python3 tools/scope_diag.py [IP] [端口]

只读查询 + 修改波形传输参数（:WAVeform:*），不改变测量设置。打印原始描述块，便于核对格式。
"""
import socket
import struct
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 5025

s = socket.create_connection((HOST, PORT), timeout=5)
s.settimeout(5)


def w(cmd):
    s.sendall((cmd + "\n").encode())


def line(cmd):
    w(cmd)
    buf = b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()


def raw(cmd, wait=3.0):
    w(cmd)
    buf = b""
    deadline = time.time() + wait
    s.settimeout(0.5)
    while time.time() < deadline:
        try:
            chunk = s.recv(1 << 20)
        except socket.timeout:
            if buf:
                # 有块头时读够为止
                i = buf.find(b"#")
                if i >= 0 and len(buf) > i + 2:
                    nd = buf[i + 1] - 48
                    if 0 < nd <= 9 and len(buf) >= i + 2 + nd:
                        ln = int(buf[i + 2:i + 2 + nd])
                        if len(buf) >= i + 2 + nd + ln:
                            break
                else:
                    break
            continue
        if not chunk:
            break
        buf += chunk
    s.settimeout(5)
    return buf


def hexdump(b, n=400):
    for o in range(0, min(len(b), n), 16):
        seg = b[o:o + 16]
        print(f"  {o:04x}: {seg.hex(' '):<48} {''.join(chr(c) if 32 <= c < 127 else '.' for c in seg)}")


print("IDN:", line("*IDN?"))
for q in [":TRIGger:STATus?", ":TRIGger:MODE?", ":TIMebase:SCALe?", ":ACQuire:POINts?", ":ACQuire:SRATe?",
          ":ACQuire:MDEPth?", ":CHANnel1:SWITch?", ":CHANnel1:SCALe?", ":WAVeform:SOURce?", ":WAVeform:STARt?",
          ":WAVeform:INTerval?", ":WAVeform:POINt?", ":WAVeform:MAXPoint?", ":WAVeform:WIDTh?", ":FORMat:DATA?"]:
    try:
        print(f"{q:<22} -> {line(q)}")
    except Exception as e:  # noqa: BLE001
        print(f"{q:<22} -> 失败 {e}")

for label, cmds in [
    ("A：默认传输参数", [":WAVeform:SOURce C1"]),
    ("B：STARt 0 / INTerval 1 / POINt 1000 / WORD", [":WAVeform:SOURce C1", ":WAVeform:STARt 0", ":WAVeform:INTerval 1", ":WAVeform:POINt 1000", ":WAVeform:WIDTh WORD"]),
    ("C：INTerval 5000 / POINt 2000 / WORD", [":WAVeform:SOURce C1", ":WAVeform:STARt 0", ":WAVeform:INTerval 5000", ":WAVeform:POINt 2000", ":WAVeform:WIDTh WORD"]),
    ("D：POINt 2000 再 INTerval 5000", [":WAVeform:SOURce C1", ":WAVeform:STARt 0", ":WAVeform:POINt 2000", ":WAVeform:INTerval 5000", ":WAVeform:WIDTh WORD"]),
]:
    print("\n=====", label)
    for c in cmds:
        w(c)
    time.sleep(0.1)
    print("  POINt?", line(":WAVeform:POINt?"), " INTerval?", line(":WAVeform:INTerval?"), " WIDTh?", line(":WAVeform:WIDTh?"))
    pre = raw(":WAVeform:PREamble?")
    print(f"  PREamble 应答 {len(pre)} 字节，开头 {pre[:16]!r}")
    i = pre.find(b"#")
    body = pre[i + 2 + (pre[i + 1] - 48):] if i >= 0 else pre
    hexdump(body)
    if len(body) >= 346:
        f = lambda o: struct.unpack_from("<f", body, o)[0]
        I = lambda o: struct.unpack_from("<i", body, o)[0]
        h = lambda o: struct.unpack_from("<h", body, o)[0]
        d = lambda o: struct.unpack_from("<d", body, o)[0]
        print(f"  comm_type={h(0x20)} wave_array_1={I(0x3c)} count={I(0x74)} first={I(0x84)} sparse={I(0x88)}")
        print(f"  vdiv={f(0x9c)} offset={f(0xa0)} code/div={f(0xa4)} adc_bit={h(0xac)} interval={f(0xb0)} delay={d(0xb4)}")
        print(f"  tdiv_idx={h(0x144)} coupling={h(0x146)} probe={f(0x148)} bw={h(0x14e)} source={h(0x158)}")
    dat = raw(":WAVeform:DATA?", wait=6.0)
    print(f"  DATA 应答 {len(dat)} 字节，开头 {dat[:24]!r}，结尾 {dat[-4:]!r}")

print("\n结束：", line(":TRIGger:STATus?"))
s.close()
