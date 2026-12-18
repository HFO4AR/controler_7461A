"""固纬 GPD-3303S：STATUS? 解析、模拟器、伪终端串口端到端、HTTP 接口与型号切换。"""

import os
import select
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments.base import InstrumentError  # noqa: E402
from instruments.gpd3303s import GPD3303S, SimGPD3303S, parse_status  # noqa: E402


class StatusParseTests(unittest.TestCase):
    def test_bits(self):
        # 左起第 1 个字符是 bit0：CH1 CV、CH2 CC、独立、蜂鸣器开、输出开、9600
        s = parse_status("10011110")
        self.assertEqual(s["modes"], ["CV", "CC"])
        self.assertEqual(s["track"], "indep")
        self.assertTrue(s["beep"])
        self.assertTrue(s["output"])
        self.assertEqual(s["baud"], 9600)
        self.assertEqual(parse_status("11110000")["track"], "series")
        self.assertEqual(parse_status("11100100")["track"], "parallel")
        self.assertEqual(parse_status("11010000")["baud"], 115200)
        self.assertEqual(parse_status("11010001")["baud"], 57600)
        with self.assertRaises(InstrumentError):
            parse_status("Invalid Character.")


class GPDSimTests(unittest.TestCase):
    def setUp(self):
        self.p = GPD3303S(conn={"type": "sim"})
        self.p.connect()

    def test_identify_and_two_channels(self):
        p = self.p
        self.assertIn("GPD-3303S", p.idn)
        p.set_channel(1, voltage=12, current=2)
        p.set_channel(2, voltage=5, current=0.1)          # 20 Ω 负载需要 0.25 A → CC
        st = p.set_output(True)
        c1, c2 = st["channels"]
        self.assertEqual((c1["mode"], c2["mode"]), ("CV", "CC"))
        self.assertAlmostEqual(c1["vout"], 12.0, delta=0.01)
        self.assertAlmostEqual(c1["iout"], 1.2, delta=0.005)     # 10 Ω
        self.assertAlmostEqual(c2["iout"], 0.1, delta=0.005)
        self.assertAlmostEqual(c2["vout"], 2.0, delta=0.01)
        self.assertEqual((st["vout"], st["channel"]), (c1["vout"], 1))   # 主通道 CH1
        self.assertFalse(p.set_output(False)["output"])

    def test_limits_and_unsupported(self):
        p = self.p
        with self.assertRaises(InstrumentError):
            p.set_voltage(33)
        with self.assertRaises(InstrumentError):
            p.set_current(3.3)
        with self.assertRaises(InstrumentError):
            p.set_channel(3, voltage=5)
        with self.assertRaises(InstrumentError):
            p.set_protection({"ovp": 10})
        self.assertFalse(p.protection()["supported"])

    def test_tracking(self):
        p = self.p
        p.set_channel(1, voltage=10, current=1)
        st = p.set_track("series")
        self.assertEqual(st["track"], "series")
        with self.assertRaises(InstrumentError):
            p.set_channel(2, voltage=3)                   # 跟踪时 CH2 不能单独设定
        st = p.set_output(True)
        self.assertAlmostEqual(st["combined"]["vset"], 20.0, delta=0.001)
        st = p.set_track("indep")
        self.assertIsNone(st["combined"])

    def test_main_channel_setpoints(self):
        p = GPD3303S(conn={"type": "sim", "channel": 2})
        p.connect()
        p.read_status()
        p.write_setpoints(7.5, 0.4)
        st = p.read_status()
        self.assertAlmostEqual(st["channels"][1]["vset"], 7.5)
        self.assertAlmostEqual(st["channels"][1]["iset"], 0.4)
        self.assertEqual((st["channel"], st["vset"]), (2, 7.5))

    def test_memory_beep_console(self):
        p = self.p
        p.set_channel(1, voltage=3.3, current=0.5)
        p.write_group(2)
        p.set_channel(1, voltage=9)
        st = p.recall_group(2)
        self.assertAlmostEqual(st["channels"][0]["vset"], 3.3)
        with self.assertRaises(InstrumentError):
            p.recall_group(5)
        self.assertFalse(p.set_misc({"buzzer": False})["beep"])
        self.assertEqual(p.scpi("VSET1?")["reply"], "3.300")
        self.assertIn("OK", p.scpi("BEEP1")["reply"])
        self.assertEqual(len(p.scpi("STATUS?")["reply"]), 8)
        with self.assertRaises(InstrumentError):
            p.scpi("A" * 16)
        p.disconnect()
        self.assertEqual(p.state, "offline")

    def test_soft_channel_off_on(self):
        p = self.p
        p.set_channel(1, voltage=12, current=2)
        p.set_channel(2, voltage=5, current=1)
        p.set_output(True)
        st = p.set_channel_enable(2, False)
        c1, c2 = st["channels"]
        self.assertTrue(c1["enabled"])
        self.assertFalse(c2["enabled"])
        self.assertEqual((c2["vset"], c2["iset"]), (0.0, 0.0))
        self.assertEqual(c2["saved"], {"vset": 5.0, "iset": 1.0})
        self.assertAlmostEqual(c2["vout"], 0.0, delta=0.01)
        self.assertAlmostEqual(c1["vout"], 12.0, delta=0.01)          # CH1 不受影响
        st = p.set_channel(2, voltage=6)                               # 关断中修改只改记下的值
        self.assertEqual(st["channels"][1]["vset"], 0.0)
        self.assertEqual(st["channels"][1]["saved"]["vset"], 6.0)
        with self.assertRaises(InstrumentError):
            p.set_track("series")                                       # 有关断通道时不能进跟踪
        st = p.set_channel_enable(2, True)
        c2 = st["channels"][1]
        self.assertTrue(c2["enabled"])
        self.assertEqual((c2["vset"], c2["iset"]), (6.0, 1.0))
        self.assertAlmostEqual(c2["vout"], 6.0, delta=0.01)

    def test_soft_off_guards_automation(self):
        p = self.p
        p.read_status()
        p.set_channel_enable(1, False)
        with self.assertRaises(InstrumentError) as cm:
            p.write_setpoints(3.0, 0.5)
        self.assertEqual(cm.exception.code, "soft_off")
        with self.assertRaises(InstrumentError):
            p.set_voltage(3.0)
        with self.assertRaises(InstrumentError):
            p.check_automation()
        p.set_channel_enable(1, True)
        p.check_automation()

    def test_panel_change_exits_soft_off(self):
        p = self.p
        p.set_channel_enable(1, False)
        self.p.sim.vset[0] = 4.0                                       # 模拟面板上旋了电压
        st = p.read_status()
        self.assertTrue(st["channels"][0]["enabled"])
        self.assertIn("CH1", p.warning)
        p.set_channel_enable(2, False)
        p.write_group(1)
        st = p.recall_group(1)                                         # 调用存储取消软件关断
        self.assertTrue(all(c["enabled"] for c in st["channels"]))

    def test_sequence(self):
        p = self.p
        p.set_channel(1, voltage=3.3, current=1)
        p.set_channel(2, voltage=5, current=1)
        t0 = time.monotonic()
        st = p.run_sequence(True, [1, 2], 0.2)
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        self.assertTrue(st["output"])
        self.assertTrue(all(c["enabled"] for c in st["channels"]))
        self.assertAlmostEqual(st["channels"][1]["vout"], 5.0, delta=0.01)
        st = p.run_sequence(False, [2, 1], 0.0)
        self.assertFalse(st["output"])
        self.assertFalse(any(c["enabled"] for c in st["channels"]))
        st = p.run_sequence(True, [2, 1], 0.0)                          # 下电后再上电恢复原设定
        self.assertEqual([c["vset"] for c in st["channels"]], [3.3, 5.0])
        with self.assertRaises(InstrumentError):
            p.run_sequence(True, [1, 1], 0.1)
        with self.assertRaises(InstrumentError):
            p.run_sequence(True, [1, 3], 0.1)
        with self.assertRaises(InstrumentError):
            p.run_sequence(True, [1, 2], 9)

    def test_config_validation(self):
        p = GPD3303S()
        with self.assertRaises(InstrumentError):
            p.configure({"type": "serial", "serial_path": ""})
        with self.assertRaises(InstrumentError):
            p.configure({"type": "serial", "serial_path": "/dev/ttyACM0", "baud": 38400})
        with self.assertRaises(InstrumentError):
            p.configure({"type": "serial", "serial_path": "/dev/ttyACM0", "channel": 3})
        c = p.configure({"type": "serial", "serial_path": "/dev/ttyACM0", "baud": "57600", "channel": "2"})
        self.assertEqual((c["baud"], c["channel"], c["model"]), (57600, 2, "gpd3303s"))

    def test_release_to_local_and_resume(self):
        p = self.p
        self.assertTrue(p.sim.remote)
        # 交还面板：发 LOCAL、关闭端口、进入 local 状态，轮询与写入都不再重新锁死面板
        st = p.release_to_local()
        self.assertEqual(p.state, "local")
        self.assertTrue(p.local_mode)
        self.assertIsNone(p.port)
        self.assertFalse(p.online)
        self.assertFalse(p.sim.remote)
        self.assertTrue(st["local_mode"])
        p.poll()
        self.assertFalse(p.sim.remote)
        for fn in (lambda: p.set_channel(1, voltage=5), lambda: p.set_output(True),
                   lambda: p.scpi("*IDN?"), lambda: p.check_automation()):
            with self.assertRaises(InstrumentError) as cm:
                fn()
            self.assertEqual(cm.exception.code, "local_mode")
        self.assertFalse(p.sim.remote)
        # 面板手动改电压后点恢复控制，同步回最新设定
        p.sim.vset[0] = 9.5
        st = p.resume_remote()
        self.assertEqual(p.state, "online")
        self.assertFalse(p.local_mode)
        self.assertTrue(p.sim.remote)
        self.assertAlmostEqual(st["channels"][0]["vset"], 9.5)
        # set_misc({"local": True}) 不应再发 read_status 把面板锁回去
        p.set_misc({"local": True})
        self.assertEqual(p.state, "local")
        self.assertFalse(p.sim.remote)
        p.set_misc({"remote": True})
        self.assertEqual(p.state, "online")
        self.assertTrue(p.sim.remote)


class GPDSerialTests(unittest.TestCase):
    """伪终端一端接模拟器（按行应答，结尾 CR LF），另一端用真实串口驱动通信。"""

    def setUp(self):
        import pty
        import termios
        import tty
        self.master, self.slave_fd = pty.openpty()
        tty.setraw(self.master)
        attrs = termios.tcgetattr(self.slave_fd)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(self.slave_fd, termios.TCSANOW, attrs)
        self.path = os.ttyname(self.slave_fd)
        self.sim = SimGPD3303S()
        self.stop = threading.Event()

        def serve():
            buf = b""
            while not self.stop.is_set():
                r, _, _ = select.select([self.master], [], [], 0.05)
                if not r:
                    continue
                try:
                    buf += os.read(self.master, 1024)
                except OSError:
                    return
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip(b"\r ").decode()
                    if not line:
                        continue
                    for reply in self.sim.handle(line):
                        os.write(self.master, reply.encode() + b"\r\n")
        self.t = threading.Thread(target=serve, daemon=True)
        self.t.start()

    def tearDown(self):
        self.stop.set()
        self.t.join(1)
        os.close(self.master)
        os.close(self.slave_fd)

    def test_serial_end_to_end(self):
        p = GPD3303S()
        p.configure({"type": "serial", "serial_path": self.path, "baud": 9600})
        st = p.connect()
        self.assertEqual(st["state"], "online", st["message"])
        p.set_channel(1, voltage=5, current=1)
        s = p.set_output(True)
        self.assertTrue(s["output"])
        self.assertAlmostEqual(s["vout"], 5.0, delta=0.01)
        self.assertAlmostEqual(s["iout"], 0.5, delta=0.005)
        self.assertEqual(self.sim.vset[0], 5.0)
        self.assertIn("VSET<X>", p.scpi("HELP?")["reply"])      # 多行应答
        # 软件关断记录写到 data_dir，重新连接后仍然有效
        with tempfile.TemporaryDirectory() as d:
            p.data_dir = Path(d)
            p.set_channel_enable(2, False)
            self.assertTrue((Path(d) / "gpd3303s_soft_off.json").exists())
            p.disconnect()
            p.connect()
            st = p.read_status()
            self.assertFalse(st["channels"][1]["enabled"])
            self.assertEqual(st["channels"][1]["saved"]["vset"], 12.0)
            p.set_channel_enable(2, True)
            self.assertEqual(self.sim.vset[1], 12.0)
            # 交还面板：串口确实送达 LOCAL 并关闭端口，且状态持久化防止重启后自动抢占
            self.assertTrue(self.sim.remote)
            p.release_to_local()
            self.assertEqual(p.state, "local")
            self.assertIsNone(p.port)
            self.assertFalse(self.sim.remote)
            self.assertTrue((Path(d) / "gpd3303s_local.json").exists())
            p2 = GPD3303S(conn={"type": "serial", "serial_path": self.path, "baud": 9600})
            p2.data_dir = Path(d)
            p2.restore_state()
            self.assertEqual(p2.state, "local")
            self.assertTrue(p2.local_mode)
            self.assertFalse(self.sim.remote)
            p.resume_remote()
            self.assertTrue(self.sim.remote)
            self.assertFalse((Path(d) / "gpd3303s_local.json").exists())
        p.disconnect()
        self.assertFalse(self.sim.remote)


class GPDApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def _connect(self):
        for _ in range(50):
            if self.client.post("/api/center/devices/psu/connect").status_code == 200:
                return
            time.sleep(0.1)

    def test_switch_model_and_routes(self):
        c = self.client
        r = c.post("/api/center/devices/psu/config", json={"type": "sim", "model": "gpd3303s"})
        self.assertEqual(r.status_code, 200, r.get_json())
        dev = r.get_json()["device"]
        self.assertEqual((dev["model"], dev["family"]), ("GPD-3303S", "gpd"))
        self.assertEqual(c.post("/api/center/devices/psu/config", json={"model": "nope"}).status_code, 400)
        self._connect()
        meta = c.get("/api/psu/meta").get_json()
        self.assertEqual((meta["family"], meta["limits"]["voltage"]), ("gpd", 32.0))
        st = c.post("/api/psu/set", json={"channel": 2, "voltage": 6, "current": 1}).get_json()["status"]
        self.assertAlmostEqual(st["channels"][1]["vset"], 6.0)
        self.assertEqual(c.post("/api/psu/set", json={"voltage": 33}).status_code, 400)
        st = c.post("/api/psu/track", json={"mode": "parallel"}).get_json()["status"]
        self.assertEqual(st["track"], "parallel")
        c.post("/api/psu/track", json={"mode": "indep"})
        self.assertEqual(c.post("/api/psu/groups/1").status_code, 200)
        self.assertEqual(c.post("/api/psu/groups/1/recall").status_code, 200)
        self.assertEqual(c.post("/api/psu/protection", json={"ovp": 5}).status_code, 400)
        st = c.post("/api/psu/channel_output", json={"channel": 1, "on": False}).get_json()["status"]
        self.assertFalse(st["channels"][0]["enabled"])
        r = c.post("/api/psu/program/start", json={"program": {"kind": "steps", "steps": [{"v": 1, "duration": 1}]}})
        self.assertEqual(r.status_code, 400)                          # 主通道软件关断 → 不允许运行
        self.assertEqual(c.post("/api/psu/channel_output", json={"channel": 1, "on": True}).status_code, 200)
        st = c.post("/api/psu/sequence", json={"on": True, "order": [2, 1], "delay": 0.05}).get_json()["status"]
        self.assertTrue(st["output"])
        c.post("/api/psu/output", json={"on": False})
        r = c.post("/api/center/devices/psu/scpi", json={"command": "*IDN?"})
        self.assertIn("GW INSTEK", r.get_json()["reply"])
        # 可编程输出按 GPD 的 32 V 上限校验
        r = c.post("/api/psu/program/preview", json={"program": {"kind": "steps", "steps": [{"v": 35, "i": 1, "duration": 1}]}})
        self.assertEqual(r.status_code, 400)
        # 联合测量电源扫描在 GPD 主通道上照常工作
        r = c.post("/api/joint/start", json={"type": "sweep", "params": {
            "param": "psu_voltage", "start": 2, "stop": 8, "points": 4, "settle": 0, "output_off": True,
            "probes": [{"type": "psu", "item": "iout"}, {"type": "psu", "item": "vout"}]}})
        self.assertEqual(r.status_code, 200, r.get_json())
        for _ in range(100):
            js = c.get("/api/joint/state").get_json()["state"]
            if not js["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(len(js["points"]), 4, js["message"])
        for p in js["points"]:                               # CH1 10 Ω 模拟负载
            self.assertAlmostEqual(p["psu_iout"], p["x"] / 10, delta=0.01)
        # 交还面板 / 恢复控制接口，且状态查询不触发重锁
        r = c.get("/api/psu/status")                         # 不带 refresh 也应正常返回（回归 _bus 修复）
        self.assertEqual(r.status_code, 200, r.get_json())
        r = c.post("/api/psu/release")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["device"]["state"], "local")
        r = c.get("/api/psu/status?refresh=1")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["local_mode"])
        self.assertEqual(c.post("/api/psu/set", json={"channel": 1, "voltage": 5}).status_code, 409)
        self.assertEqual(c.post("/api/psu/program/start", json={"program": {"kind": "steps", "steps": [{"v": 1, "duration": 1}]}}).status_code, 409)
        r = c.post("/api/psu/resume")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["device"]["state"], "online")
        # 换回 SK120，release/resume 返回 unsupported
        r = c.post("/api/center/devices/psu/config", json={"type": "sim", "model": "sk120"})
        self.assertEqual(r.get_json()["device"]["model"], "SK120")
        self.assertEqual(c.post("/api/psu/release").status_code, 400)


if __name__ == "__main__":
    unittest.main()
