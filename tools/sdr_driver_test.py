"""NanoSDR 实机驱动自测（只接收，不发射）：参数读写、传感器、连续接收吞吐、解调、电脑端自检。"""
import struct
import sys
import time
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np  # noqa: E402
from instruments.plutosdr import NanoSDR, selftest  # noqa: E402

d = NanoSDR(conn={"type": "net", "host": sys.argv[1] if len(sys.argv) > 1 else "192.168.2.1"})
d.connect()
print("识别:", d.idn)
print("信息:", d.info)
old = dict(d.rf)
print("原参数:", {k: v for k, v in old.items() if k != "dds"}, "DDS", old["dds"])
m = d.meta()
print("范围: LO", m["lo_range"], "增益", m["gain_range"], "带宽", m["bw_range"], "端口", m["ports"][:4], "模式", [g["value"] for g in m["gain_modes"]])
print("传感器:", d.sensors())
try:
    for fs in (2.4e6, 4e6):
        d.apply({"rx_lo": 915e6, "fs": fs, "rx_bw": min(fs, 4e6)})
        d.set_dsp({"mode": "nfm", "offset": 100e3, "fft_size": 2048})
        q = d.stream_subscribe()
        t0 = time.time(); kinds = {}; audio = 0; stat = None; spec = None
        while time.time() - t0 < 4:
            fr = q.get(timeout=5)
            if fr is None:
                break
            k, n = struct.unpack("<B3xI", fr[:8]); kinds[k] = kinds.get(k, 0) + 1
            if k == 3: audio += struct.unpack("<II", fr[8:16])[1]
            elif k == 4: stat = json.loads(fr[8:])
            elif k == 1: spec = np.frombuffer(fr[28:], np.float32)
        d.stream_unsubscribe(q)
        time.sleep(2.5)
        print(f"采样率 {fs/1e6} MS/s：帧 {kinds}，实收 {stat.get('rate', 0)/1e6:.2f} MS/s，音频 {audio/4:.0f} 点/秒，"
              f"信道电平 {stat.get('level')} dBFS，频谱底噪 {np.median(spec):.1f} dBFS 峰值 {spec.max():.1f} dBFS，"
              f"已自动停止 {not d.streamer.running}")
finally:
    restore = {k: old[k] for k in ("rx_lo", "fs", "rx_bw") if old.get(k)}
    restore["gain_mode"] = old["gain_mode"]
    d.apply(restore)
    print("已恢复:", {k: d.rf[k] for k in ("rx_lo", "fs", "rx_bw", "gain_mode")})
r = selftest(d, loopback=False)
for it in r["items"]:
    print(" ", {True: "✓", False: "✗", None: "○"}[it["ok"]], it["title"], "—", it["detail"])
print("自检通过:", r["passed"])
d.disconnect()
