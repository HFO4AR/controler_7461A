"""nanoSDR / PlutoSDR iiod 协议探测：版本、XML、属性读写、缓冲区读取吞吐。只接收，不发射。"""
import re
import socket
import sys
import time

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.2.1"
s = socket.create_connection((HOST, 30431), timeout=5)
f = s.makefile("rb")


def line():
    return f.readline().decode(errors="replace").rstrip("\r\n")


def integer():
    while True:
        ln = line()
        if ln.strip():
            return int(ln.strip())


def cmd(c):
    s.sendall((c + "\r\n").encode())


def read_attr(c):
    cmd(c)
    n = integer()
    if n < 0:
        return f"<错误 {n}>"
    return f.read(n + 1)[:-1].decode(errors="replace")


cmd("VERSION")
print("VERSION:", line())
cmd("PRINT")
n = integer()
xml = f.read(n + 1).decode(errors="replace")
print("XML 长度", n)
devs = re.findall(r'<device id="([^"]+)" name="([^"]*)"', xml)
print("设备:", devs)
for m in re.finditer(r'<context-attribute name="([^"]+)" value="([^"]*)"', xml):
    print("  上下文", m.group(1), "=", m.group(2))
for d in ("ad9361-phy", "cf-ad9361-lpc"):
    blk = xml.split(f'name="{d}"')[1].split("</device>")[0]
    chans = re.findall(r'<channel id="([^"]+)"(?: name="([^"]*)")? type="(input|output)"', blk)
    print(d, "通道:", chans)
    if d == "cf-ad9361-lpc":
        print("   格式:", re.findall(r'<scan-element index="(\d+)" format="([^"]+)"', blk))
print("RX LO   ", read_attr("READ ad9361-phy OUTPUT altvoltage0 frequency"))
print("采样率  ", read_attr("READ ad9361-phy INPUT voltage0 sampling_frequency"))
print("可用采样", read_attr("READ ad9361-phy INPUT voltage0 sampling_frequency_available"))
print("带宽    ", read_attr("READ ad9361-phy INPUT voltage0 rf_bandwidth"))
print("增益模式", read_attr("READ ad9361-phy INPUT voltage0 gain_control_mode"), read_attr("READ ad9361-phy INPUT voltage0 hardwaregain"))
print("端口    ", read_attr("READ ad9361-phy INPUT voltage0 rf_port_select"))
print("LO 范围 ", read_attr("READ ad9361-phy OUTPUT altvoltage0 frequency_available"))
print("温度    ", read_attr("READ ad9361-phy INPUT temp0 input"))
print("ENSM    ", read_attr("READ ad9361-phy ensm_mode"))
print("FIR     ", read_attr("READ ad9361-phy INPUT voltage0 filter_fir_en"), read_attr("READ ad9361-phy in_voltage_filter_fir_en"))
print("TX 衰减 ", read_attr("READ ad9361-phy OUTPUT voltage0 hardwaregain"))
for ch in ("altvoltage0", "altvoltage1", "altvoltage2", "altvoltage3"):
    print("DDS", ch, read_attr(f"READ cf-ad9361-dds-core-lpc OUTPUT {ch} raw"), read_attr(f"READ cf-ad9361-dds-core-lpc OUTPUT {ch} frequency"), read_attr(f"READ cf-ad9361-dds-core-lpc OUTPUT {ch} scale"))

# 缓冲区：2 个通道（I/Q），每次 32768 个采样
cmd("TIMEOUT 3000"); print("TIMEOUT ->", integer())
NS = 32768
cmd(f"OPEN cf-ad9361-lpc {NS} 00000003"); print("OPEN ->", integer())
total = 0
t0 = time.time()
first = True
while time.time() - t0 < 3:
    want = NS * 4
    cmd(f"READBUF cf-ad9361-lpc {want}")
    got = 0
    mask_read = False
    while got < want:
        k = integer()
        if k < 0:
            print("READBUF 错误", k); break
        if k == 0:
            break
        if not mask_read:
            mk = line(); mask_read = True
            if first:
                print("掩码行:", mk)
        buf = f.read(k)
        got += len(buf)
        if first:
            import struct
            print("前 4 个 IQ:", struct.unpack("<8h", buf[:16]))
            first = False
    total += got
dt = time.time() - t0
cmd("CLOSE cf-ad9361-lpc"); print("CLOSE ->", integer())
print("吞吐 %.2f MB/s = %.2f MS/s" % (total / dt / 1e6, total / 4 / dt / 1e6))
