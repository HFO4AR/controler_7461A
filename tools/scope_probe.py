#!/usr/bin/env python3
"""逐步复现软件的命令序列，每步之后检查示波器是否还在正常采集，找出让它卡住的那一步。

python3 tools/scope_probe.py [IP]
"""
import socket
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
s = socket.create_connection((HOST, 5025), timeout=8)


def w(cmd):
    s.sendall((cmd + "\n").encode())


def line(cmd):
    w(cmd)
    buf = b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()


def block(cmd):
    w(cmd)
    buf = b""
    while True:
        buf += s.recv(1 << 20)
        i = buf.find(b"#")
        if i >= 0 and len(buf) > i + 2:
            nd = buf[i + 1] - 48
            if len(buf) >= i + 2 + nd:
                ln = int(buf[i + 2:i + 2 + nd])
                if len(buf) >= i + 2 + nd + ln:
                    time.sleep(0.05)
                    s.settimeout(0.2)
                    try:
                        s.recv(16)
                    except socket.timeout:
                        pass
                    s.settimeout(8)
                    return buf[i + 2 + nd:i + 2 + nd + ln]


def healthy(tag, secs=4.0):
    """在 secs 秒内只要看到一次非 Arm 状态，就认为采集正常。"""
    seen = []
    t0 = time.time()
    while time.time() - t0 < secs:
        st = line(":TRIGger:STATus?")
        seen.append(st)
        if st.lower() not in ("arm",):
            print(f"  [{tag}] 正常（状态 {st}，远程 {line(':SYSTem:REMote?')}）", flush=True)
            return True
        time.sleep(0.3)
    print(f"  [{tag}] ⚠ 卡住：{secs:.0f} 秒内状态一直是 {sorted(set(seen))}，远程 {line(':SYSTem:REMote?')}", flush=True)
    return False


QUERIES = []
for n in range(1, 5):
    p = f":CHANnel{n}"
    QUERIES += [f"{p}:SWITch?", f"{p}:SCALe?", f"{p}:OFFSet?", f"{p}:COUPling?", f"{p}:PROBe?", f"{p}:BWLimit?", f"{p}:INVert?"]
QUERIES += [":ACQuire:TYPE?", ":TIMebase:SCALe?", ":TIMebase:DELay?", ":TRIGger:MODE?", ":TRIGger:TYPE?",
            ":TRIGger:EDGE:SOURce?", ":TRIGger:EDGE:LEVel?", ":TRIGger:EDGE:SLOPe?", ":TRIGger:EDGE:COUPling?",
            ":ACQuire:MDEPth?", ":ACQuire:SRATe?", ":ACQuire:POINts?", ":TRIGger:STATus?"]

print("IDN:", line("*IDN?"))
print("时基:", line(":TIMebase:SCALe?"), " 触发方式:", line(":TRIGger:MODE?"), " 存储:", line(":ACQuire:POINts?"))
if not healthy("0 基线：只查询状态", 5):
    print("\n示波器现在已经卡住，请先断电重启再运行本脚本。")
    sys.exit(1)

# 1. 连接时的全部设置查询，逐条执行并在可疑处检查
for q in QUERIES:
    try:
        line(q)
    except socket.timeout:
        print(f"  ⚠ 查询 {q} 没有应答")
        sys.exit(2)
if not healthy("1 读取全部设置（41 条查询）"):
    sys.exit(3)

total = int(float(line(":ACQuire:POINts?")))
sparse = max(1, -(-total // 2000))
count = -(-total // sparse)
steps = [
    ("2a :WAVeform:STARt 0", [":WAVeform:STARt 0"]),
    (f"2b :WAVeform:INTerval {sparse}", [f":WAVeform:INTerval {sparse}"]),
    (f"2c :WAVeform:POINt {count}", [f":WAVeform:POINt {count}"]),
    ("2d :WAVeform:WIDTh WORD", [":WAVeform:WIDTh WORD"]),
    ("2e :WAVeform:SOURce C1", [":WAVeform:SOURce C1"]),
]
for tag, cmds in steps:
    for c in cmds:
        w(c)
    time.sleep(0.1)
    if not healthy(tag):
        sys.exit(4)

pre = block(":WAVeform:PREamble?")
print(f"  描述块 {len(pre)} 字节")
if not healthy("3 :WAVeform:PREamble?"):
    sys.exit(5)
data = block(":WAVeform:DATA?")
print(f"  波形数据 {len(data)} 字节")
if not healthy("4 :WAVeform:DATA?"):
    sys.exit(6)

for i in range(6):
    w(":WAVeform:SOURce C1")
    block(":WAVeform:PREamble?")
    block(":WAVeform:DATA?")
    time.sleep(0.5)
if not healthy("5 连续读波形 6 次（间隔 0.5 s）"):
    sys.exit(7)
for i in range(8):
    for c in (":CHANnel1:SWITch?", ":CHANnel2:SWITch?", ":CHANnel3:SWITch?", ":CHANnel4:SWITch?",
              ":ACQuire:POINts?", ":TIMebase:SCALe?", ":ACQuire:SRATe?", ":TRIGger:STATus?"):
        line(c)
    time.sleep(0.3)
if not healthy("6 网页刷新前的查询，重复 8 次"):
    sys.exit(8)
print("\n全部步骤后示波器仍然正常。")
