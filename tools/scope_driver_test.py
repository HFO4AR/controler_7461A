#!/usr/bin/env python3
"""用软件里真实的示波器驱动对实机做读取测试，每步之后检查示波器是否仍在正常采集。

python3 tools/scope_driver_test.py [IP]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from instruments.sds800x import SDS800XHD  # noqa: E402

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.6.167"
s = SDS800XHD(conn={"type": "lan", "host": HOST, "port": 5025})


def healthy(tag, secs=4.0):
    seen = []
    t0 = time.time()
    while time.time() - t0 < secs:
        st = s.query(":TRIGger:STATus?").strip()
        seen.append(st)
        if st.lower() != "arm":
            print(f"  [{tag}] 示波器正常（状态 {st}，远程 {s.query(':SYSTem:REMote?')}）", flush=True)
            return True
        time.sleep(0.3)
    print(f"  [{tag}] ⚠ 示波器卡住（{secs:.0f} 秒内一直 {sorted(set(seen))}）", flush=True)
    sys.exit(1)


print("连接:", s.connect()["message"], s.idn)
st = s.settings
print("时基", st["timebase"], "触发", st["trigger"]["mode"], st["trigger"]["status"])
print("通道:", {n: (c["on"], c["scale"], c["probe"]) for n, c in st["channels"].items()})
healthy("连接并读取设置后")
for i in range(10):
    w = s.fetch_waveforms([1, 2, 3, 4], 2000, live=True)
    if w.get("waiting"):
        print(f"  第 {i + 1} 次：采集未完成（{w['status']}），跳过")
    else:
        for k, c in w["channels"].items():
            if c.get("pending"):
                print(f"  第 {i + 1} 次 C{k}：没有数据")
                continue
            m = c["measure"]
            print(f"  第 {i + 1} 次 C{k}：{c['n']} 点 dt={c['dt']:.3g}s t0={c['t0']:.3g}s "
                  f"峰峰 {m['pkpk']:.4g} V 平均 {m['mean']:.4g} V 频率 {m['freq']}")
    time.sleep(1.0)
healthy("连续实时读取 10 次后")
on = [n for n, c in s.settings["channels"].items() if c["on"]]
r = s.fetch_for_decode(on[:1], 200_000, resume=True)
v = r["channels"][on[0]]["values"]
print(f"  解码读取 C{on[0]}：{r['n']} 点 dt={r['dt']:.3g}s，范围 {min(v):.4g} ~ {max(v):.4g} V")
healthy("解码读取后")
png = s.screenshot()
print(f"  截图 {len(png)} 字节")
healthy("截图后")
s.disconnect()
print("全部通过：新驱动读取不会卡住示波器。")
