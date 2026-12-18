"""信号源任意波：数据解析 / 公式 / 重采样、驱动下载（模拟器）、存储槽、HTTP 接口。"""

import io
import math
import struct
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import arbwave  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402
from instruments.dg1022u import DG1022U  # noqa: E402


class ArbDataTests(unittest.TestCase):
    def test_parse_csv_one_and_two_columns(self):
        r = arbwave.parse_file("a.csv", "值\n0\n1\n0.5\n-1\n".encode())
        self.assertEqual(r["samples"], [0, 1, 0.5, -1])
        self.assertIsNone(r["freq"])
        text = "时间,电压\n" + "\n".join(f"{i * 1e-6},{math.sin(2 * math.pi * i / 100)}" for i in range(100))
        r = arbwave.parse_file("b.csv", text.encode())
        self.assertEqual(r["count"], 100)
        self.assertAlmostEqual(r["freq"], 1 / (100e-6), delta=1)      # 100 点 × 1 µs = 一个周期 100 µs
        r = arbwave.parse_file("c.txt", "1\t2\n2\t4\n3\t6\n".encode())
        self.assertEqual(r["samples"], [2, 4, 6])
        with self.assertRaises(InstrumentError):
            arbwave.parse_file("d.csv", "abc\n".encode())

    def test_parse_wav(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(struct.pack("<4h", 0, 1000, 0, -1000))
        r = arbwave.parse_file("x.wav", buf.getvalue())
        self.assertEqual(r["samples"], [0, 1000, 0, -1000])
        self.assertAlmostEqual(r["freq"], 2000)

    def test_formula_presets_resample_dac(self):
        s = arbwave.from_formula("sin(2*pi*x)", 4)
        self.assertAlmostEqual(s[1], 1.0)
        self.assertEqual(arbwave.from_formula("(x<0.5)", 4), [1, 1, 0, 0])
        self.assertEqual(arbwave.from_formula("x^2", 2), [0, 0.25])
        for key in arbwave.PRESETS:
            self.assertEqual(len(arbwave.from_preset(key, 256)), 256, key)
        self.assertEqual(arbwave.resample([0, 10], 4), [0, 5, 10, 10])
        self.assertEqual(len(arbwave.resample(list(range(10000)), 4096)), 4096)
        codes = arbwave.to_dac([-1, 0, 1])
        self.assertEqual(codes, [0, 8192, 16383])
        self.assertEqual(arbwave.to_dac([3, 3]), [8191, 8191])

    def test_presets_grouped(self):
        self.assertGreaterEqual(len(arbwave.PRESETS), 40)
        for key, (label, formula, group) in arbwave.PRESETS.items():
            self.assertIn(group, arbwave.PRESET_GROUPS, key)
            v = arbwave.from_preset(key, 512)
            self.assertTrue(all(math.isfinite(x) for x in v), key)
            if key not in ("noise", "noise_gauss", "sine_noise"):
                self.assertGreater(max(v) - min(v), 1e-6, key)     # 不是一条直线

    def test_sines_hz_mode_finds_fundamental(self):
        r = arbwave.from_sines([{"freq": 1000, "amp": 1}, {"freq": 1500, "amp": 0.5, "phase": 90}], 4096, "hz")
        self.assertAlmostEqual(r["freq"], 500)
        self.assertEqual(r["harmonics"], [2, 3])
        s = r["samples"]
        # 单频 DFT：第 2、3 次谐波幅度比 2:1，其它基本为 0
        def mag(k):
            re = sum(v * math.cos(2 * math.pi * k * i / len(s)) for i, v in enumerate(s))
            im = sum(v * math.sin(2 * math.pi * k * i / len(s)) for i, v in enumerate(s))
            return 2 * math.hypot(re, im) / len(s)
        self.assertAlmostEqual(mag(2), 1.0, places=6)
        self.assertAlmostEqual(mag(3), 0.5, places=6)
        self.assertLess(mag(1), 1e-9)
        self.assertAlmostEqual(s[0], 0.5, places=9)       # 第二个分量 90° 相位：sin(90°)·0.5

    def test_sines_harmonic_mode_and_limits(self):
        sq = arbwave.from_sines([{"freq": k, "amp": 1 / k} for k in (1, 3, 5, 7)], 1024, "harmonic")
        self.assertIsNone(sq["freq"])
        self.assertEqual(sq["note"], "")
        frac = arbwave.from_sines([{"freq": 1.5, "amp": 1}], 256, "harmonic")
        self.assertIn("非整数倍", frac["note"])
        skip = arbwave.from_sines([{"freq": 100, "amp": 1}, {"freq": 300, "amp": 0}], 256, "hz")
        self.assertEqual(skip["freq"], 100)                # 幅度 0 的分量不参与求基频
        with self.assertRaises(InstrumentError) as cm:     # 697 与 1209 公约数 1 Hz，需要 4836 点
            arbwave.from_sines([{"freq": 697, "amp": 1}, {"freq": 1209, "amp": 1}], 4096, "hz")
        self.assertIn("公共基频", str(cm.exception))
        for bad in ([], [{"freq": -1}], [{"freq": "x"}], [{"freq": 1, "amp": 0}], [{"freq": 1}] * 65):
            with self.assertRaises(InstrumentError):
                arbwave.from_sines(bad, 1024, "hz")
        with self.assertRaises(InstrumentError):
            arbwave.from_sines([{"freq": 1}], 1024, "db")

    def test_formula_security(self):
        for bad in ("__import__('os').system('ls')", "open('/etc/passwd')", "x.__class__", "[1,2]",
                    "lambda: 1", "2**1000", "y+1", "'abc'", "exec('1')"):
            with self.assertRaises(InstrumentError, msg=bad):
                arbwave.from_formula(bad, 8)


class ArbDriverTests(unittest.TestCase):
    def setUp(self):
        self.a = DG1022U(conn={"type": "sim"})
        self.a.connect()

    def test_upload_limits_and_slots(self):
        a = self.a
        r = a.upload_arb(1, arbwave.from_preset("gauss", 5000), freq=2000, amp=3, offset=0.5, slot="B")
        ch = r["settings"]["channels"][1]
        self.assertEqual(ch["func"], "USER")
        self.assertAlmostEqual(ch["freq"], 2000)
        self.assertAlmostEqual(ch["amp"], 3)
        self.assertEqual(r["arb"]["points"], 4096)                # 超过 4096 自动重采样
        self.assertEqual(r["arb"]["name"], "B")
        sim = a.transport
        self.assertEqual(len(sim.volatile), 4096)
        self.assertEqual(max(sim.volatile), 16383)
        self.assertEqual(min(sim.volatile), 0)
        self.assertEqual(a.arb_catalog()["names"], ["B"])
        with self.assertRaises(InstrumentError):
            a.upload_arb(2, [0, 1] * 600, points=2048)              # CH2 最多 1024 点
        r2 = a.upload_arb(2, [0, 1] * 600, freq=1000, amp=1)
        self.assertEqual(r2["arb"]["points"], 1024)
        with self.assertRaises(InstrumentError):
            a.upload_arb(1, [1], freq=1000)                           # 点数太少
        with self.assertRaises(InstrumentError):
            a.upload_arb(1, [0, 1, 0, 1, 0, 1, 0, 1], slot="Z")
        with self.assertRaises(InstrumentError):
            a.upload_arb(1, [0, 1] * 10, freq=1e9)                   # 任意波最高 5 MHz
        a.select_arb(2, "B")
        self.assertEqual(sim.store["FUNC:USER:CH2"], "B")
        a.delete_arb("B")
        self.assertEqual(a.arb_catalog()["names"], [])


class ArbApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()
        for dev in ("awg", "scope", "logic"):
            for _ in range(50):
                if cls.client.post(f"/api/center/devices/{dev}/connect").status_code == 200:
                    break
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def test_generate_upload_and_scope_sees_it(self):
        c = self.client
        info = c.get("/api/awg/arb").get_json()
        self.assertEqual(info["max_points"]["1"], 4096)
        self.assertIn("sinc", [p["key"] for p in info["presets"]])
        self.assertIn("基础", info["preset_groups"])
        self.assertTrue(all(p["group"] for p in info["presets"]))
        sn = c.post("/api/awg/arb/generate", json={"sines": [{"freq": 1000, "amp": 1}, {"freq": 1500, "amp": 1}],
                                                   "mode": "hz", "points": 4096}).get_json()
        self.assertTrue(sn["ok"], sn)
        self.assertEqual((sn["count"], sn["freq"], sn["harmonics"]), (4096, 500, [2, 3]))
        bad = c.post("/api/awg/arb/generate", json={"sines": [{"freq": 697}, {"freq": 1209}], "mode": "hz"})
        self.assertEqual(bad.status_code, 400)
        g = c.post("/api/awg/arb/generate", json={"formula": "floor(x*4)/3", "points": 1000}).get_json()
        self.assertEqual(g["count"], 1000)
        self.assertEqual(c.post("/api/awg/arb/generate", json={"formula": "open(1)"}).status_code, 400)
        r = c.post("/api/awg/arb/upload", json={"ch": 1, "samples": g["samples"], "points": 1000, "freq": 1000,
                                                 "amp": 3, "offset": 0, "slot": "C", "output": True})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["arb"]["name"], "C")
        # 示波器 C1 上应看到 4 级阶梯、峰峰 3 V、1 kHz
        c.post("/api/scope/settings", json={"timebase": {"scale": 2e-4}, "channels": {"1": {"scale": 1.0, "offset": 0}}})
        w = c.get("/api/scope/waveform?channels=1&points=2000").get_json()["waveform"]["channels"]["1"]
        self.assertAlmostEqual(w["measure"]["pkpk"], 3.0, delta=0.08)
        self.assertAlmostEqual(w["measure"]["freq"], 1000, delta=5)
        levels = {round((v + 1.5) / 3 * 3) for v in w["values"]}
        self.assertEqual(levels, {0, 1, 2, 3})
        cat = c.get("/api/awg/arb").get_json()["catalog"]
        self.assertIn("C", cat["names"])

    def test_parse_and_sources(self):
        c = self.client
        data = {"file": (io.BytesIO(b"0\n1\n0\n-1\n"), "w.csv")}
        r = c.post("/api/awg/arb/parse", data=data, content_type="multipart/form-data").get_json()
        self.assertEqual(r["samples"], [0, 1, 0, -1])
        s = c.post("/api/awg/arb/from_scope", json={"channel": 1}).get_json()
        self.assertTrue(s["ok"], s)
        self.assertGreater(s["count"], 100)
        self.assertIn("freq", s)
        self.assertFalse(self.appmod.api_center.center().get("scope").transport.wedged)   # 读取前已先停止
        c.post("/api/logic/capture", json={"samplerate": 1e6, "samples": 20000})
        lg = c.post("/api/awg/arb/from_logic", json={"channel": 7, "points": 1000}).get_json()   # D7 1 kHz 时钟
        self.assertEqual(set(lg["samples"]), {0.0, 1.0})
        self.assertAlmostEqual(lg["freq"], 1e6 / 20000)

    def test_busy_rejects_upload(self):
        center = self.appmod.api_center.center()
        center.busy["awg"] = "测试任务"
        try:
            r = self.client.post("/api/awg/arb/upload", json={"ch": 1, "samples": [0, 1] * 8, "freq": 1000})
            self.assertEqual(r.status_code, 409)
        finally:
            center.busy.pop("awg", None)


if __name__ == "__main__":
    unittest.main()
