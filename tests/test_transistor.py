"""晶体管特性测试：器件模型、虚拟夹具、参数校验、联合测量端到端（模拟器）、参数提取。"""

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import transistor as tr  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402


class ModelTests(unittest.TestCase):
    def test_fixture_npn_solution(self):
        c = tr.parse({"dut": "npn", "base_src": "awg1", "coll_src": "psu", "rb": 10e3, "re": 10, "ic_src": "scope_shunt",
                      "ch_base": 1, "ch_coll": 2, "ch_emit": 3})
        fx = tr.Fixture(c)
        fx.psu = {"on": True, "vset": 5.0, "iset": 1.0}
        st = fx.state({1: {"output": True, "offset": 2.0}})
        ib = (2.0 - st["base"]) / (10e3 + tr.AWG_R)
        self.assertAlmostEqual(st["ib"], ib, delta=1e-8)
        self.assertGreater(st["ic"] / st["ib"], 150)
        self.assertAlmostEqual(st["emit"], (st["ib"] + st["ic"]) * 10, delta=1e-6)
        self.assertAlmostEqual(st["psu_v"], 5.0)
        fx.psu = {"on": True, "vset": 5.0, "iset": 0.001}           # 限流
        st2 = fx.state({1: {"output": True, "offset": 2.0}})
        self.assertTrue(st2["cc"])
        self.assertAlmostEqual(st2["ic"], 0.001, delta=2e-5)
        self.assertLess(st2["psu_v"], 5.0)

    def test_pnp_mirrors_signs(self):
        c = tr.parse({"dut": "pnp", "rb": 10e3, "re": 10, "ic_src": "scope_shunt", "ch_emit": 3})
        fx = tr.Fixture(c)
        fx.psu = {"on": True, "vset": 5.0, "iset": 1.0}
        st = fx.state({1: {"output": True, "offset": -2.0}})
        self.assertLess(st["base"], 0)
        self.assertLess(st["coll"], 0)
        self.assertGreater(st["ic"], 1e-4)

    def test_parse_validation(self):
        bad = [
            {"dut": "xx"},
            {"dut": "npn", "base_src": "psu", "coll_src": "psu"},
            {"dut": "npn", "rb": 10},
            {"dut": "npn", "ic_src": "scope_shunt", "re": 0},
            {"dut": "npn", "ic_src": "psu", "coll_src": "awg2"},
            {"dut": "npn", "vb_src": "dmm", "ic_src": "dmm"},
            {"dut": "npn", "ch_base": 1, "ch_coll": 1},
            {"dut": "npn", "s_stop": 1e-3, "rb": 10e3},              # 信号源需要超过 10 V
        ]
        for p in bad:
            with self.assertRaises(InstrumentError, msg=p):
                tr.parse(p)
        c = tr.parse({"dut": "diode", "rb": 1000})
        self.assertEqual(tr.devices_for(c), ["awg", "scope"])
        c = tr.parse({"dut": "nmos", "base_src": "psu", "coll_src": "awg1", "ic_src": "dmm", "ch_coll": 0, "ch_base": 0})
        self.assertEqual(tr.devices_for(c), ["awg", "dmm", "psu"])

    def test_summary_diode_fit(self):
        import math
        pts = [{"vd": 1.9 * tr.VT * math.log(i / 2e-9 + 1), "id": i} for i in (1e-5, 3e-5, 1e-4, 3e-4, 1e-3, 3e-3)]
        s = {x["label"]: x["value"] for x in tr.summarize({"dut": "diode"}, pts)}
        self.assertAlmostEqual(s["理想因子 n"], 1.9, delta=0.02)
        self.assertAlmostEqual(s["饱和电流 Is"], 2e-9, delta=2e-10)


class JointTransistorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()
        for dev in ("awg", "scope", "psu"):
            for _ in range(50):
                if cls.client.post(f"/api/center/devices/{dev}/connect").status_code == 200:
                    break
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def _run(self, params):
        r = self.client.post("/api/joint/start", json={"type": "transistor", "params": params})
        self.assertEqual(r.status_code, 200, r.get_json())
        for _ in range(600):
            st = self.client.get("/api/joint/state").get_json()["state"]
            if not st["running"]:
                break
            time.sleep(0.1)
        st = self.client.get("/api/joint/state?points=1").get_json()["state"]
        self.assertIsNone(st["error"], st)
        return st, {x["label"]: x["value"] for x in st["summary"]}

    def test_npn_output_family(self):
        st, s = self._run({"dut": "npn", "test": "output", "rb": 10e3, "re": 10, "ic_src": "scope_shunt",
                           "ch_base": 1, "ch_coll": 2, "ch_emit": 3, "v_start": 0, "v_stop": 8, "v_points": 9,
                           "s_start": 10e-6, "s_stop": 30e-6, "s_count": 3, "settle": 0.05})
        self.assertEqual(st["plot"]["group"], "step")
        pts = st["points"]
        self.assertEqual(len(pts), 27)
        for p in pts:
            if p["vce"] > 1:
                self.assertAlmostEqual(p["ib"], p["step"], delta=p["step"] * 0.05)     # 每条曲线 Ib 恒定
                self.assertTrue(120 < p["hfe"] < 260, p)
        self.assertAlmostEqual(s["厄利电压 VA（平均）"], 80, delta=15)
        psu = self.appmod.api_center.center().get("psu")
        self.assertFalse(psu.read_status()["output"])                                  # 结束后关闭输出
        from instruments.bench import BENCH
        self.assertIsNone(BENCH.fixture)

    def test_nmos_transfer_and_limits(self):
        st, s = self._run({"dut": "nmos", "test": "transfer", "rb": 100, "re": 0, "ic_src": "psu", "ch_base": 1,
                           "ch_coll": 2, "ch_emit": 0, "v_fixed": 5, "x_start": 1.5, "x_stop": 3.6, "x_points": 22,
                           "spacing": "lin", "i_max": 0.15, "settle": 0.05})
        self.assertAlmostEqual(s["阈值电压 Vth（Id = 1 mA）"], 2.1, delta=0.15)
        self.assertIn("note", st["points"][-1])                    # 到达限流后提前结束
        self.assertLess(len(st["points"]), 22)

    def test_diode(self):
        st, s = self._run({"dut": "diode", "rb": 1000, "ch_base": 1, "x_start": 20e-6, "x_stop": 5e-3, "x_points": 8,
                           "settle": 0.05})
        self.assertEqual(len(st["points"]), 8)
        ids = [p["id"] for p in st["points"]]
        self.assertEqual(ids, sorted(ids))
        self.assertAlmostEqual(s["理想因子 n"], 1.9, delta=0.2)
        self.assertTrue(0.55 < s["Vf @ 1 mA"] < 0.75)

    def test_bad_params_rejected(self):
        r = self.client.post("/api/joint/start", json={"type": "transistor", "params": {"dut": "npn", "rb": 1}})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
