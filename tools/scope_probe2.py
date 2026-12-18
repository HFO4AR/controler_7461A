#!/usr/bin/env python3
"""找出这台示波器能安全读取波形数据的方式（只在刚重启、采集正常时运行）。

依次尝试：A 停止→读→运行；B 运行中不抽点读；遇到卡住时自动尝试几种恢复命令。
python3 tools/scope_probe2.py [IP]
"""
import socket
import struct
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
for _ in range(45):
    try:
        s = socket.create_connection((HOST, 5025), timeout=8)
        break
    except OSError:
        time.sleep(2)
else:
    print("连不上示波器 5025 端口")
    sys.exit(1)


def w(cmd):
    s.sendall((cmd + "\n").encode())


def line(cmd):
    w(cmd)
    buf = b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()


def block(cmd, label):
    """读完整个应答（含块后所有字节，读到 0.5 s 无新数据为止），打印头尾。"""
    w(cmd)
    buf = b""
    s.settimeout(0.5)
    t0 = time.time()
    while time.time() - t0 < 15:
        try:
            chunk = s.recv(1 << 20)
        except socket.timeout:
            if buf:
                break
            continue
        if not chunk:
            break
        buf += chunk
    s.settimeout(8)
    i = buf.find(b"#")
    nd = buf[i + 1] - 48 if i >= 0 else 0
    ln = int(buf[i + 2:i + 2 + nd]) if i >= 0 and nd > 0 else -1
    body = buf[i + 2 + nd:i + 2 + nd + ln] if ln >= 0 else b""
    tail = buf[i + 2 + nd + ln:] if ln >= 0 else b""
    print(f"    {label}: 共收到 {len(buf)} 字节，头 {buf[:i + 2 + nd]!r}，块长 {ln}，块后剩余 {len(tail)} 字节 {tail[:20]!r}")
    return body


def healthy(tag, secs=4.0):
    """secs 秒内出现过非 Arm 的触发状态（Trig'd / Auto / Ready），就认为示波器在正常采集。"""
    seen = []
    t0 = time.time()
    while time.time() - t0 < secs:
        st = line(":TRIGger:STATus?")
        seen.append(st)
        if st.lower() != "arm":
            print(f"  [{tag}] 正常（状态 {st}，远程 {line(':SYSTem:REMote?')}）", flush=True)
            return True
        time.sleep(0.3)
    print(f"  [{tag}] ⚠ 卡住（{secs:.0f} 秒内状态一直是 {sorted(set(seen))}，远程 {line(':SYSTem:REMote?')}）", flush=True)
    return False


def recover():
    print("  尝试恢复：")
    for tag, cmds in [("*CLS", ["*CLS"]), (":SYSTem:REMote OFF", [":SYSTem:REMote OFF"]),
                      ("STOP→RUN", [":TRIGger:STOP", ":TRIGger:RUN"]),
                      ("MODE NORMal→AUTO", [":TRIGger:MODE NORMal", ":TRIGger:MODE AUTO"]),
                      ("SINGle→AUTO", [":TRIGger:MODE SINGle", ":TRIGger:MODE AUTO"])]:
        for c in cmds:
            w(c)
            time.sleep(0.3)
        if healthy("恢复 " + tag, 3):
            return True
    return False


def show_pre(pre):
    if len(pre) < 346:
        print("    描述块太短")
        return
    f = lambda o: struct.unpack_from("<f", pre, o)[0]
    i = lambda o: struct.unpack_from("<i", pre, o)[0]
    h = lambda o: struct.unpack_from("<h", pre, o)[0]
    print(f"    描述块: comm_type={h(0x20)} 字节数={i(0x3c)} 点数={i(0x74)} first={i(0x84)} 间隔={i(0x88)} "
          f"vdiv={f(0x9c):.4g} offset={f(0xa0):.4g} code/div={f(0xa4):.4g} adc_bit={h(0xac)} interval={f(0xb0):.4g}")


print("IDN:", line("*IDN?"))
print("时基:", line(":TIMebase:SCALe?"), " 存储:", line(":ACQuire:POINts?"), " MAXPoint:", line(":WAVeform:MAXPoint?"))
if not healthy("基线", 5):
    print("示波器已经卡住，请先断电重启。")
    sys.exit(2)

print("触发状态:", line(":TRIGger:STATus?"), " 触发方式:", line(":TRIGger:MODE?"))

# A：停止 → 读 1000 点（不抽点）→ 运行
print("\n== A：STOP → 读 1000 点 → RUN")
for c in [":WAVeform:SOURce C1", ":WAVeform:STARt 0", ":WAVeform:INTerval 1", ":WAVeform:POINt 1000", ":WAVeform:WIDTh WORD"]:
    w(c)
w(":TRIGger:STOP")
time.sleep(0.3)
show_pre(block(":WAVeform:PREamble?", "PREamble"))
data = block(":WAVeform:DATA?", "DATA")
w(":TRIGger:RUN")
time.sleep(0.3)
okA = healthy("A 读后恢复 RUN")
if not okA:
    recover()
    print("\n结论：停止后读取也会卡住。")
    sys.exit(3)

# A2：停止 → 抽点读 2000 点 → 运行
total = int(float(line(":ACQuire:POINts?")))
sparse = max(1, -(-total // 2000))
print(f"\n== A2：STOP → 抽点（间隔 {sparse}）读 2000 点 → RUN")
for c in [":WAVeform:STARt 0", f":WAVeform:INTerval {sparse}", ":WAVeform:POINt 2000"]:
    w(c)
w(":TRIGger:STOP")
time.sleep(0.3)
show_pre(block(":WAVeform:PREamble?", "PREamble"))
block(":WAVeform:DATA?", "DATA")
w(":TRIGger:RUN")
time.sleep(0.3)
if not healthy("A2 读后恢复 RUN"):
    recover()
    print("\n结论：停止后不抽点可以，抽点读取会卡住。")
    sys.exit(4)

# 连续 5 次 A2，确认稳定
for k in range(5):
    w(":TRIGger:STOP")
    time.sleep(0.2)
    block(":WAVeform:PREamble?", f"PREamble#{k}")
    block(":WAVeform:DATA?", f"DATA#{k}")
    w(":TRIGger:RUN")
    time.sleep(0.5)
if not healthy("A2 连续 5 次"):
    recover()
    sys.exit(5)

# B：运行中不抽点读 1000 点
print("\n== B：运行中读 1000 点（不抽点）")
for c in [":WAVeform:STARt 0", ":WAVeform:INTerval 1", ":WAVeform:POINt 1000"]:
    w(c)
block(":WAVeform:DATA?", "DATA")
if not healthy("B 运行中读取"):
    recover()
    print("\n结论：必须先停止再读；停止→读→运行 是安全的。")
    sys.exit(6)
print("\n结论：停止→读→运行 与运行中不抽点读取都正常。")
