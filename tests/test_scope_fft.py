"""示波器 FFT：频谱算法（幅度、频率、谐波、THD / SNR）与模拟示波器上的连续采样读取。"""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from instruments import scopefft  # noqa: E402
from instruments.sds800x import SDS800XHD  # noqa: E402


class SpectrumTests(unittest.TestCase):
    def setUp(self):
        fs, n = 1e6, 65536
        t = np.arange(n) / fs
        rng = np.random.default_rng(0)
        self.fs = fs
        self.x = (np.sin(2 * np.pi * 12345.6 * t) + 0.01 * np.sin(2 * np.pi * 24691.2 * t)
                  + 0.003 * np.sin(2 * np.pi * 50e3 * t) + 0.2 + rng.standard_normal(n) * 1e-3)

    def test_levels_units_and_pooling(self):
        r = scopefft.spectrum(self.x, 1 / self.fs, "flattop", "dbv", 4096)
        self.assertLessEqual(r["n_bins"], 4096)
        self.assertAlmostEqual(max(r["values"]), -3.01, delta=0.05)               # 1 Vpk 正弦 = 0.707 Vrms
        hann = scopefft.spectrum(self.x, 1 / self.fs, "hann", "dbv", 4096)
        self.assertAlmostEqual(hann["values"][0], 20 * math.log10(0.2), delta=0.1)  # 直流 0.2 V
        self.assertAlmostEqual(r["rbw"], 3.77 * self.fs / 65536, delta=1)
        dbm = scopefft.spectrum(self.x, 1 / self.fs, "flattop", "dbm", 4096)
        self.assertAlmostEqual(max(dbm["values"]), 10 * math.log10(0.5 / 50 / 1e-3), delta=0.05)  # ≈ 10 dBm
        v = scopefft.spectrum(self.x, 1 / self.fs, "flattop", "vrms", 4096)
        self.assertAlmostEqual(max(v["values"]), 0.7071, delta=0.005)
        with self.assertRaises(ValueError):
            scopefft.spectrum(self.x, 1 / self.fs, "nope")

    def test_distortion_analysis(self):
        snr_true = 10 * math.log10(0.5 / (1e-6 + 0.003 ** 2 / 2))
        for win in ("hann", "blackman", "bh4", "flattop"):
            a = scopefft.spectrum(self.x, 1 / self.fs, win)["analysis"]
            self.assertAlmostEqual(a["freq"], 12345.6, delta=2, msg=win)
            self.assertAlmostEqual(a["level"], -3.01, delta=0.02, msg=win)
            self.assertAlmostEqual(a["thd_pct"], 1.0, delta=0.02, msg=win)
            self.assertAlmostEqual(a["harmonics"][0]["dbc"], -40, delta=0.2, msg=win)
            self.assertAlmostEqual(a["snr_db"], snr_true, delta=1.0, msg=win)
            self.assertAlmostEqual(a["sfdr_dbc"], 40, delta=0.3, msg=win)
            self.assertAlmostEqual(a["spur_freq"], 24691.2, delta=20, msg=win)
            self.assertAlmostEqual(a["enob"], (a["sinad_db"] - 1.76) / 6.02, delta=0.01)


class ScopeFetchTests(unittest.TestCase):
    def setUp(self):
        self.s = SDS800XHD(conn={"type": "sim"})
        self.s.connect()

    def tearDown(self):
        self.s.disconnect()

    def test_fft_uses_contiguous_samples(self):
        s = self.s
        s.apply({"channels": {"4": {"on": True}}, "acquire": {"mdepth": "100k"}, "timebase": {"scale": 1e-3}})
        w = s.fetch_waveforms([1], 2000, fft={"channels": [1], "points": 16384})
        f = w["fft"]
        self.assertEqual(f["points"], 16384)
        self.assertGreater(f["total"], 16384)
        self.assertEqual(f["start"], (f["total"] - 16384) // 2)                    # 指定点数：取存储中间一段
        w = s.fetch_waveforms([1, 4], 2000, fft={"channels": [1, 4], "points": 0, "window": "hann", "unit": "dbv"})
        f = w["fft"]
        self.assertEqual((f["points"], f["start"]), (f["total"], 0))              # 整屏：整个存储
        c1, c4 = f["channels"]["1"], f["channels"]["4"]
        self.assertAlmostEqual(c1["fs"], w["srate"], delta=w["srate"] * 1e-6)      # 按示波器采样率，不抽点
        self.assertEqual(c1["n"], f["total"])
        a1 = c1["analysis"]
        self.assertAlmostEqual(a1["freq"], 1000, delta=5)                           # C1：1 kHz、1 V 正弦
        self.assertAlmostEqual(a1["level"], -3.01, delta=0.3)
        self.assertLess(a1["thd_pct"], 2)
        a4 = c4["analysis"]                                                          # C4：1 kHz 方波，只有奇次谐波
        self.assertAlmostEqual(a4["freq"], 1000, delta=5)
        h = {x["n"]: x["dbc"] for x in a4["harmonics"]}
        self.assertAlmostEqual(h[3], 20 * math.log10(1 / 3), delta=0.6)
        self.assertAlmostEqual(h[5], 20 * math.log10(1 / 5), delta=0.8)
        self.assertLess(h.get(2, -60), -30)
        self.assertEqual(sorted(h)[:4], [2, 3, 4, 5])
        self.assertAlmostEqual(a4["thd_pct"], 100 * math.sqrt(sum(1 / k ** 2 for k in (3, 5, 7, 9))), delta=1.5)   # 到 10 次 ≈ 42.9 %
        self.assertEqual(c1["color"], "#f2c522")

    def test_fft_reuses_display_read_when_not_decimated(self):
        s = self.s
        s.apply({"acquire": {"mdepth": "10k"}})
        total = s.fetch_waveforms([1], 200000)["total_points"]
        w = s.fetch_waveforms([1], 200000, fft={"channels": [1], "points": 1048576})
        self.assertEqual(w["fft"]["points"], total)                                  # 点数不超过存储深度
        self.assertEqual(w["fft"]["channels"]["1"]["n"], total)
        w = s.fetch_waveforms([1], 2000, fft={"channels": [3]})                      # 未读取的通道不做
        self.assertEqual(w["fft"]["channels"], {})


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "需要 Flask（项目虚拟环境）")
class ScopeFftApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        import time
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()
        for _ in range(50):
            if cls.client.post("/api/center/devices/scope/connect").status_code == 200:
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def test_fft_endpoint(self):
        c = self.client
        m = c.get("/api/scope/fft/meta").get_json()
        self.assertIn("hann", m["windows"])
        self.assertEqual(m["points"][0], 0)
        r = c.get("/api/scope/waveform?channels=1&points=1000&fft=1&fft_ch=1&fft_win=bh4&fft_unit=dbm").get_json()
        self.assertTrue(r["ok"], r)
        sp = r["waveform"]["fft"]["channels"]["1"]
        self.assertEqual((sp["window"], sp["unit"]), ("bh4", "dbm"))
        self.assertAlmostEqual(sp["analysis"]["freq"], 1000, delta=5)
        self.assertEqual(c.get("/api/scope/waveform?fft=1&fft_win=xx").status_code, 400)
        self.assertNotIn("fft", c.get("/api/scope/waveform?channels=1&points=500").get_json()["waveform"])


if __name__ == "__main__":
    unittest.main()
