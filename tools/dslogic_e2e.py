#!/usr/bin/env python3
"""DSLogic 端到端自检：python3 tools/dslogic_e2e.py [demo|auto]

打开设备（demo = DSView 演示设备），采集，测量，再用解码引擎解码一个协议。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from instruments.logic import LogicAnalyzer  # noqa: E402

mode = sys.argv[1] if len(sys.argv) > 1 else "demo"
la = LogicAnalyzer(conn={"type": "dslogic", "dsl_device": mode})
t = time.time()
print("连接:", la.connect()["message"], "|", la.idn, f"({time.time() - t:.2f}s)")
print("设备选项:", [(o["key"], o.get("value")) for o in la.get_settings()["device_options"]])
la.update_settings({"samples": 200_000})
t = time.time()
summ = la.capture_now()
print(f"采集: {summ['samples']} 点 @ {summ['samplerate'] / 1e6:g} MHz, {len(la.capture.names)} 通道, {time.time() - t:.2f}s",
      "| 警告:", la.warning or "无")
for i in la.capture.indices[:4]:
    m = la.measure_channel(i, capture_first=False)
    print(f"  D{i}: 边沿 {m.get('edges')} 频率 {m.get('freq')}")
from instruments.srd import engine  # noqa: E402
cap = la.capture
chans = {cap.indices[k]: (cap.init[k], cap.trans[k]) for k in range(cap.nch)}
res = engine.run(cap.samplerate, cap.samples, chans,
                 [{"id": "1:uart", "channels": {"rxtx": cap.indices[0]}, "options": {"baudrate": 115200}}])
print("解码(1:uart on D%d): %d 条注释, 错误 %s, %.2fs" % (cap.indices[0], len(res["annotations"]), res["errors"][:1], res["elapsed_s"]))
la.disconnect()
from instruments.dslogic import DSLogicNative  # noqa: E402
DSLogicNative.shutdown()
print("完成")
