"""电源可编程输出：程序展开、执行（模拟电源）、保护中止、占用保护、程序保存。"""

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import psu_program as pp  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402

VMAX, IMAX = 36.0, 6.0


class ExpandTests(unittest.TestCase):
    def test_steps(self):
        plan = pp.expand({"kind": "steps", "interval": 0.1, "steps": [
            {"v": 5, "i": 1, "duration": 1}, {"v": 12, "duration": 2}, {"v": 3.3, "duration": 0.5, "ramp": True}]},
            VMAX, IMAX)
        self.assertAlmostEqual(plan["duration"], 3.5)
        self.assertEqual(plan["points"][0], [0.0, 5.0, 1.0])
        self.assertEqual(plan["points"][1], [1.0, 12.0, None])
        ramp = [p for p in plan["points"] if p[0] >= 3.0]
        self.assertEqual(len(ramp), 5)                       # 0.5 s ÷ 0.1 s
        self.assertAlmostEqual(ramp[-1][1], 3.3)
        self.assertTrue(all(a[1] > b[1] for a, b in zip(ramp, ramp[1:])))   # 单调下降

    def test_ramp_stair_wave(self):
        r = pp.expand({"kind": "ramp", "v_start": 0, "v_end": 10, "duration": 2, "interval": 0.5}, VMAX, IMAX)
        self.assertEqual([p[1] for p in r["points"]], [0.0, 2.5, 5.0, 7.5, 10.0])
        s = pp.expand({"kind": "stair", "v_start": 1, "v_end": 2, "v_step": 0.3, "dwell": 1}, VMAX, IMAX)
        self.assertEqual([p[1] for p in s["points"]], [1.0, 1.3, 1.6, 1.9, 2.0])
        self.assertAlmostEqual(s["duration"], 5.0)
        s2 = pp.expand({"kind": "stair", "v_start": 1, "v_end": 2, "v_step": 0.5, "dwell": 1, "both_ways": True},
                       VMAX, IMAX)
        self.assertEqual([p[1] for p in s2["points"]], [1.0, 1.5, 2.0, 1.5, 1.0])
        w = pp.expand({"kind": "wave", "shape": "sine", "center": 6, "amplitude": 2, "period": 2,
                       "duration": 4, "interval": 0.1}, VMAX, IMAX)
        vals = [p[1] for p in w["points"]]
        self.assertEqual(len(vals), 40)
        self.assertAlmostEqual(max(vals), 8.0, places=2)
        self.assertAlmostEqual(min(vals), 4.0, places=1)
        sq = pp.expand({"kind": "wave", "shape": "square", "center": 5, "amplitude": 5, "period": 1,
                        "duration": 1, "interval": 0.1}, VMAX, IMAX)
        self.assertEqual(sorted({p[1] for p in sq["points"]}), [0.0, 10.0])

    def test_validation(self):
        bad = [
            {"kind": "nope"},
            {"kind": "steps", "steps": []},
            {"kind": "steps", "steps": [{"v": 50, "duration": 1}]},           # 超过 36 V
            {"kind": "steps", "steps": [{"v": 5, "i": 9, "duration": 1}]},    # 超过 6 A
            {"kind": "steps", "interval": 0.01, "steps": [{"v": 5, "duration": 1}]},   # 间隔太短
            {"kind": "wave", "center": 1, "amplitude": 2, "period": 2},        # 低于 0 V
            {"kind": "wave", "center": 5, "amplitude": 1, "period": 0.2, "interval": 0.1},   # 周期太短
            {"kind": "ramp", "v_start": 0, "v_end": 5, "duration": 100000, "interval": 0.1},  # 点数过多
        ]
        for prog in bad:
            with self.assertRaises(InstrumentError, msg=str(prog)):
                pp.expand(prog, VMAX, IMAX)


class RunnerTests(unittest.TestCase):
    """用调试中心 + 模拟电源实际执行程序。"""

    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()
        for _ in range(50):
            if cls.client.post("/api/center/devices/psu/connect").status_code == 200:
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def wait_done(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.client.get("/api/psu/program").get_json()["state"]
            if not st["running"]:
                return st
            time.sleep(0.05)
        self.fail("程序没有在规定时间内结束")

    def psu(self):
        return self.appmod.api_center.center().get("psu")

    def test_run_steps_and_end_off(self):
        writes = []
        dev = self.psu()
        orig = dev.write_setpoints

        def spy(v=None, a=None):
            writes.append((round(v, 3) if v is not None else None, a))
            return orig(v, a)
        dev.write_setpoints = spy
        try:
            r = self.client.post("/api/psu/program/start", json={"name": "测试", "program": {
                "kind": "steps", "interval": 0.1, "repeat": 2, "output_on": True, "end_action": "off",
                "steps": [{"v": 3, "i": 1, "duration": 0.3}, {"v": 6, "duration": 0.3}]}})
            self.assertEqual(r.status_code, 200, r.get_json())
            # 运行中手动修改被拒绝（关闭输出除外）
            self.assertEqual(self.client.post("/api/psu/set", json={"voltage": 1}).status_code, 409)
            st = self.wait_done()
        finally:
            dev.write_setpoints = orig
        self.assertEqual(st["message"], "完成")
        self.assertEqual(st["loop"], 2)
        self.assertEqual([w[0] for w in writes], [3.0, 3.0, 6.0, 3.0, 6.0])   # 预写一次 + 两轮
        status = self.client.get("/api/psu/status?refresh=1").get_json()["status"]
        self.assertFalse(status["output"])                                      # 结束后关闭输出
        self.assertNotIn("psu", self.appmod.api_center.center().busy)
        plan = self.client.get("/api/psu/program").get_json()["state"]["plan"]
        self.assertEqual(plan["kind"], "steps")

    def test_stop_and_output_off_stops_program(self):
        r = self.client.post("/api/psu/program/start", json={"program": {
            "kind": "wave", "shape": "triangle", "center": 5, "amplitude": 2, "period": 1,
            "duration": 1, "interval": 0.1, "repeat": 0}})
        self.assertEqual(r.status_code, 200, r.get_json())
        time.sleep(0.4)
        self.assertTrue(self.client.get("/api/psu/program").get_json()["state"]["running"])
        self.client.post("/api/psu/output", json={"on": False})          # 手动关输出 → 程序停止
        st = self.wait_done()
        self.assertEqual(st["message"], "已停止")
        r = self.client.post("/api/psu/program/start", json={"program": {
            "kind": "ramp", "v_start": 1, "v_end": 5, "duration": 5, "interval": 0.2}})
        self.assertEqual(r.status_code, 200)
        time.sleep(0.3)
        self.client.post("/api/psu/program/stop", json={"output_off": True})
        self.assertEqual(self.wait_done()["message"], "已停止")
        self.assertFalse(self.client.get("/api/psu/status?refresh=1").get_json()["status"]["output"])

    def test_protect_aborts(self):
        dev = self.psu()
        dev.set_output(False)
        dev.clear_protect()
        dev.set_protection({"ocp": 0.2})             # 模拟负载 10 Ω：5 V → 0.5 A 触发过流保护
        try:
            r = self.client.post("/api/psu/program/start", json={"program": {
                "kind": "steps", "interval": 0.1, "steps": [{"v": 1, "i": 2, "duration": 0.6},
                                                            {"v": 5, "duration": 3}]}})
            self.assertEqual(r.status_code, 200, r.get_json())
            st = self.wait_done(10)
            self.assertIn("保护", st["message"])
        finally:
            dev.clear_protect()
            dev.set_protection({"ocp": 6.2})

    def test_save_load_delete(self):
        prog = {"kind": "stair", "v_start": 1, "v_end": 3, "v_step": 1, "dwell": 1}
        r = self.client.post("/api/psu/program/save", json={"name": "阶梯测试", "program": prog}).get_json()
        self.assertIn("阶梯测试", [p["name"] for p in r["saved"]])
        got = self.client.get("/api/psu/program/load?name=阶梯测试").get_json()["program"]
        self.assertEqual(got, prog)
        self.assertEqual(self.client.post("/api/psu/program/save",
                                          json={"name": "../x", "program": prog}).status_code, 400)
        p = self.client.post("/api/psu/program/preview", json={"program": prog}).get_json()
        self.assertEqual(p["count"], 3)
        self.client.post("/api/psu/program/delete", json={"name": "阶梯测试"})
        self.assertEqual(self.client.get("/api/psu/program/load?name=阶梯测试").status_code, 404)


if __name__ == "__main__":
    unittest.main()
