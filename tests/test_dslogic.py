"""DSLogic 原生驱动（native/build/libdslcap.so）测试。

没有编译驱动库时自动跳过（编译：bash tools/build_dslogic.sh）。
采集测试使用 libsigrok4DSL 自带的演示设备，不需要接实物。
"""

import struct
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import dslogic  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402

LIB_OK = dslogic.LIB_DEFAULT.exists()


def pack_cross(signals: dict, n_samples: int) -> bytes:
    """按 LA_CROSS_DATA 打包：每 64 个样本为一块，块内各启用通道依次一个小端 uint64。"""
    chans = sorted(signals)
    out = bytearray()
    for base in range(0, n_samples, 64):
        for c in chans:
            w = 0
            for i in range(64):
                s = base + i
                if s < n_samples and signals[c](s):
                    w |= 1 << i
            out += struct.pack("<Q", w)
    return bytes(out)


class ModeLabelTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(dslogic._mode_label("Use Channels 0~3 (Max 400MHz)"), "400 MHz × 4 通道")
        self.assertEqual(dslogic._mode_label("Use Channels 0~15 (Max 100MHz)"), "100 MHz × 16 通道")
        self.assertEqual(dslogic._mode_label("Use 3 Channels (Max 100MHz)"), "100 MHz × 3 通道")
        self.assertEqual(dslogic._mode_label("weird"), "weird")

    def test_missing_library(self):
        d = dslogic.DSLogicNative(lib_path="/nonexistent/libdslcap.so")
        ok, why = d.available()
        self.assertFalse(ok)
        self.assertIn("build_dslogic.sh", why)


@unittest.skipUnless(LIB_OK, "未编译 native/build/libdslcap.so")
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = dslogic.DSLogicNative()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.dev.close()
        except InstrumentError:
            pass

    def test_cross_conversion(self):
        n = 300
        sq = lambda s: (s // 10) % 2 == 0           # noqa: E731  高电平开始，每 10 点翻转
        step = lambda s: s >= 70                     # noqa: E731
        burst = lambda s: s in (63, 64, 127, 128)   # noqa: E731  跨块边界的脉冲
        data = pack_cross({0: sq, 2: step, 5: burst}, n)
        r = self.dev.test_convert([0, 2, 5], n, data)
        self.assertEqual(r["samples"], n)       # 按块对齐收到 320 点，截到 limit
        ch = r["channels"]
        self.assertEqual(ch[0]["init"], 1)
        self.assertEqual(ch[0]["edges"], list(range(10, n, 10)))
        self.assertEqual(ch[2]["init"], 0)
        self.assertEqual(ch[2]["edges"], [70])
        self.assertEqual(ch[5]["edges"], [63, 65, 127, 129])

    def test_limit_clamp(self):
        data = pack_cross({1: lambda s: (s // 5) % 2 == 1}, 128)
        r = self.dev.test_convert([1], 50, data)
        self.assertTrue(all(e < 50 for e in r["channels"][1]["edges"]))
        self.assertEqual(r["channels"][1]["edges"], [5, 10, 15, 20, 25, 30, 35, 40, 45])

    def test_demo_capture(self):
        devs = self.dev.scan()
        self.assertTrue(any(d["demo"] for d in devs))
        if not any(not d["demo"] for d in devs):
            with self.assertRaises(InstrumentError):   # 没接实物时不允许静默打开演示设备
                self.dev.open(None, allow_demo=False)
        info = self.dev.open(None, allow_demo=True)
        self.assertEqual(info["dev_type"], "demo")
        self.assertTrue(info["samplerates"])
        self.dev.configure(samplerate=1_000_000, samples=100_000, channels=[0, 1, 2],
                           trigger={"type": "none"})
        res = self.dev.capture(timeout_s=20)
        self.assertEqual(res["samples"], 100_000)
        self.assertEqual(sorted(res["channels"]), [0, 1, 2])
        total = 0
        for c in res["channels"].values():
            e = c["edges"]
            self.assertEqual(e, sorted(e))
            self.assertTrue(all(0 < x < 100_000 for x in e))
            total += len(e)
        self.assertGreater(total, 0)
        opts = self.dev.device_options()
        self.assertTrue(any(o["key"] == "samplerate" for o in opts))
        with self.assertRaises(InstrumentError):
            self.dev.configure(samplerate=123)
        with self.assertRaises(InstrumentError):
            self.dev.configure(vth=9)


    def _demo(self):
        info = self.dev.open(None, allow_demo=True)
        self.assertEqual(info["dev_type"], "demo")
        return info

    def test_trigger_encoding(self):
        self._demo()
        # 简单触发：多通道组合
        self.dev.set_trigger({"mode": "simple", "position": 30, "simple": {"3": "R", "5": "1"}})
        d = self.dev.trigger_dump()
        self.assertEqual((d["en"], d["mode"], d["pos"]), (1, 0, 30))
        self.assertEqual(d["simple"][3], "R")
        self.assertEqual(d["simple"][5], "1")
        self.assertEqual(d["simple"][0], "X")
        # 高级触发：2 级，与 DSView 的编码一致（logic = 连续×2 + 与=1/或=0）
        self.dev.set_trigger({"mode": "advanced", "position": 50, "advanced": {"stages": 2, "list": [
            {"value0": "R", "value1": "XX1", "logic": "or", "inv1": True, "count0": 3, "contiguous": True},
            {"value0": "XF", "logic": "and"}]}})
        d = self.dev.trigger_dump()
        self.assertEqual((d["en"], d["mode"], d["stages"]), (1, 1, 1))
        st0, st1 = d["list"][0], d["list"][1]
        self.assertEqual(st0["v0"][0], "R")
        self.assertEqual(st0["v1"][2], "1")
        self.assertEqual((st0["logic"], st0["inv0"], st0["inv1"], st0["count0"]), (2, 0, 1, 3))
        self.assertEqual((st1["v0"][1], st1["logic"]), ("F", 1))
        # 串行触发：起始/停止/时钟、数据通道掩码、数据值（第 i 个字符 = 第 i 位）
        self.dev.set_trigger({"mode": "serial", "serial": {"start": {"6": "F"}, "stop": {"6": "R"},
                                                           "clock": {"3": "R"}, "data_channel": 4,
                                                           "bits": 8, "value": 0xA5}})
        d = self.dev.trigger_dump()
        self.assertEqual(d["mode"], 2)
        self.assertEqual((d["list"][0]["v0"][6], d["list"][0]["v1"][6]), ("F", "R"))
        self.assertEqual((d["list"][1]["v0"][3], d["list"][1]["count0"]), ("R", 1))
        self.assertEqual(d["list"][2]["v0"][4], "0")
        self.assertEqual(d["list"][3]["v0"][:8], "10100101")
        self.assertEqual(d["list"][3]["count0"], 7)
        # 立即采集 / 不触发：关闭触发
        self.dev.set_trigger({"mode": "simple", "simple": {"0": "R"}}, instant=True)
        self.assertEqual(self.dev.trigger_dump()["en"], 0)

    def test_options_status_and_stop(self):
        self._demo()
        opts = self.dev.options()
        self.assertIn("supported", opts)
        keys = {o["key"] for o in self.dev.device_options()}
        self.assertIn("samples", keys)                       # 采样深度列表
        depths = self.dev.depth_list()
        self.assertEqual(depths, sorted(depths))
        self.dev.configure(samplerate=1_000_000, samples=20_000_000, channels=[0, 1])
        self.dev.set_trigger({"mode": "none"})
        self.dev.start_capture()
        time.sleep(0.6)
        st = self.dev.status()
        self.assertTrue(st.get("collecting") or st.get("received", 0) > 0, st)
        self.dev.stop()
        self.dev.wait(5000)
        res = self.dev.collect()
        self.assertGreater(res["samples"], 0)                 # 中止后保留已采数据
        self.assertLess(res["samples"], 20_000_000)

    def test_logic_analyzer_async_demo(self):
        from instruments import logic as lg
        ev = []
        la = lg.LogicAnalyzer(conn={"type": "dslogic", "dsl_device": "demo"}, on_event=lambda e, d: ev.append(e))
        la.connect()
        la.update_settings({"samplerate": 1e6, "samples": 200_000, "capture_mode": "repeat", "repeat_interval": 0.1,
                            "trigger": {"mode": "none"}})
        la.start_capture()
        t0 = time.time()
        while la.capture_status()["count"] < 2 and time.time() - t0 < 20:
            time.sleep(0.05)
        st = la.stop_capture()
        self.assertGreaterEqual(st["count"], 2, st)
        self.assertEqual(st["state"], "stopped")
        self.assertIn("logic_capture", ev)
        self.assertEqual(la.capture.samples, 200_000)
        la.disconnect()


if __name__ == "__main__":
    unittest.main()
