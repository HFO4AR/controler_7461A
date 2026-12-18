"""SK120 电源：Modbus RTU 帧、模拟器 CV/CC 行为、HTTP 接口、联合测量、串口端到端。"""

import os
import select
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments.base import InstrumentError  # noqa: E402
from instruments.modbus import (ModbusError, ModbusRTU, check_crc, crc16, frame_length,  # noqa: E402
                                handle_request, with_crc)
from instruments.sk120 import SK120, LoopbackPort, SimSK120  # noqa: E402


class ModbusFrameTests(unittest.TestCase):
    def test_crc(self):
        # 标准示例：01 03 00 00 00 01 → CRC 84 0A
        self.assertEqual(with_crc(bytes.fromhex("010300000001")).hex(), "010300000001840a")
        self.assertTrue(check_crc(bytes.fromhex("010300000001840a")))
        self.assertFalse(check_crc(bytes.fromhex("010300000001840b")))
        self.assertEqual(crc16(b"123456789"), 0x4B37)        # CRC-16/MODBUS 校验值

    def test_frame_length(self):
        self.assertEqual(frame_length(bytes([1, 3, 4])), 9)
        self.assertEqual(frame_length(bytes([1, 6, 0])), 8)
        self.assertEqual(frame_length(bytes([1, 0x83, 2])), 5)
        self.assertEqual(frame_length(bytes([1, 0x10, 0, 0, 0, 2, 4]), request=True), 13)

    def test_slave_handler_and_exceptions(self):
        regs = [0] * 0x100
        regs[5] = 1234
        resp = handle_request(with_crc(struct.pack(">BBHH", 1, 3, 5, 1)), 1, regs)
        self.assertEqual(struct.unpack(">H", resp[3:5])[0], 1234)
        self.assertIsNone(handle_request(with_crc(struct.pack(">BBHH", 2, 3, 5, 1)), 1, regs))   # 地址不符
        resp = handle_request(with_crc(struct.pack(">BBHH", 1, 3, 0xFF, 5)), 1, regs)
        self.assertEqual(resp[1], 0x83)
        self.assertEqual(resp[2], 2)

    def test_master_over_loopback(self):
        sim = SimSK120()
        bus = ModbusRTU(LoopbackPort(sim), 1)
        self.assertEqual(bus.read_holding(0x00, 2), [500, 1000])
        bus.write_single(0x00, 1250)
        bus.write_multiple(0x00, [1300, 2000])
        self.assertEqual(bus.read_holding(0x00, 2), [1300, 2000])
        with self.assertRaises(ModbusError):
            bus.write_single(0x02, 1)                  # 只读寄存器 → 异常 2
        bad = ModbusRTU(LoopbackPort(sim), 7, timeout=0.05, retries=0)
        with self.assertRaises(ModbusError) as cm:
            bad.read_holding(0, 1)                     # 地址 7 没有设备 → 超时
        self.assertEqual(cm.exception.code, "timeout")


class SK120SimTests(unittest.TestCase):
    def setUp(self):
        self.p = SK120(conn={"type": "sim"})
        self.p.connect()

    def test_cv_cc_switching(self):
        p = self.p
        p.set_voltage(12)
        p.set_current(2)
        st = p.set_output(True)
        self.assertEqual(st["mode"], "CV")
        self.assertAlmostEqual(st["vout"], 12.0, delta=0.05)
        self.assertAlmostEqual(st["iout"], 1.2, delta=0.01)      # 10 Ω 负载
        self.assertAlmostEqual(st["power"], 14.4, delta=0.2)
        p.sim.load_ohm = 3.0
        st = p.read_status()
        self.assertEqual(st["mode"], "CC")
        self.assertAlmostEqual(st["iout"], 2.0, delta=0.01)
        self.assertAlmostEqual(st["vout"], 6.0, delta=0.05)
        self.assertFalse(p.set_output(False)["output"])

    def test_protection_latch_and_clear(self):
        p = self.p
        p.set_voltage(12)
        p.set_current(3)
        p.set_protection({"ocp": 1.0})
        p.set_output(True)
        st = p.read_status()
        self.assertEqual(st["protect"], 2)
        self.assertFalse(st["output"])
        self.assertIn("过流", st["protect_text"])
        self.assertEqual(p.clear_protect()["protect"], 0)
        self.assertAlmostEqual(p.protection()["ocp"], 1.0)

    def test_groups_misc_console(self):
        p = self.p
        g = p.write_group(4, {"vset": 9.5, "iset": 0.75})
        self.assertAlmostEqual(g["vset"], 9.5)
        st = p.recall_group(4)
        self.assertAlmostEqual(st["vset"], 9.5)
        self.assertAlmostEqual(st["iset"], 0.75)
        self.assertEqual(len(p.read_groups()), 10)
        st = p.set_misc({"backlight": 2, "sleep": 3, "lock": True})
        self.assertEqual((st["backlight"], st["sleep"], st["lock"]), (2, 3, True))
        self.assertIn("0x0000=950", p.scpi("R 0 2")["reply"])
        self.assertEqual(p.scpi("W 0x12 1")["reply"], "OK")
        with self.assertRaises(InstrumentError):
            p.scpi("hello")
        with self.assertRaises(InstrumentError):
            p.set_voltage(50)
        p.disconnect()
        self.assertEqual(p.sim.regs[0x0F], 0)          # 断开时解除面板锁

    def test_energy_counters(self):
        p = self.p
        p.set_voltage(10)
        p.set_current(5)
        p.set_output(True)
        time.sleep(1.2)
        st = p.read_status()
        self.assertGreater(st["wh"], 0)
        self.assertGreaterEqual(st["time_s"], 1)

    def test_config_validation(self):
        p = SK120()
        with self.assertRaises(InstrumentError):
            p.configure({"type": "serial", "serial_path": ""})
        with self.assertRaises(InstrumentError):
            p.configure({"type": "serial", "serial_path": "/dev/ttyUSB0", "slave": 300})
        c = p.configure({"type": "serial", "serial_path": "/dev/ttyUSB0", "slave": "5", "current_scale": "100"})
        self.assertEqual((c["slave"], c["current_scale"]), (5, 100))


class SK120SerialTests(unittest.TestCase):
    """伪终端一端接模拟器，另一端用真实串口驱动通信。"""

    def setUp(self):
        import pty
        self.master, self.slave_fd = pty.openpty()
        self.path = os.ttyname(self.slave_fd)
        self.sim = SimSK120(slave=3)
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
                while True:
                    n = frame_length(buf, request=True)
                    if n is None or len(buf) < n:
                        break
                    frame, buf = buf[:n], buf[n:]
                    resp = self.sim.handle(frame)
                    if resp:
                        os.write(self.master, resp)
        self.t = threading.Thread(target=serve, daemon=True)
        self.t.start()

    def tearDown(self):
        self.stop.set()
        self.t.join(1)
        os.close(self.master)
        os.close(self.slave_fd)

    def test_serial_end_to_end(self):
        p = SK120()
        p.configure({"type": "serial", "serial_path": self.path, "baud": 115200, "slave": 3})
        st = p.connect()
        self.assertEqual(st["state"], "online")
        self.assertIn("串口", st["message"])
        p.set_voltage(5)
        p.set_current(1)
        s = p.set_output(True)
        self.assertAlmostEqual(s["vout"], 5.0, delta=0.05)
        self.assertAlmostEqual(s["iout"], 0.5, delta=0.01)
        p.disconnect()


class PsuApiTests(unittest.TestCase):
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

    def test_routes(self):
        c = self.client
        ids = [d["id"] for d in c.get("/api/center/devices").get_json()["devices"]]
        self.assertIn("psu", ids)
        self.assertEqual(c.get("/api/psu/meta").get_json()["limits"]["voltage"], 36.0)
        st = c.post("/api/psu/set", json={"voltage": 6, "current": 1}).get_json()["status"]
        self.assertAlmostEqual(st["vset"], 6.0)
        st = c.post("/api/psu/output", json={"on": True}).get_json()["status"]
        self.assertTrue(st["output"])
        self.assertEqual(c.post("/api/psu/set", json={"voltage": 99}).status_code, 400)
        self.assertEqual(c.post("/api/psu/set", json={}).status_code, 400)
        self.assertIn("ovp", c.get("/api/psu/protection").get_json()["protection"])
        self.assertEqual(len(c.get("/api/psu/groups").get_json()["groups"]), 10)
        self.assertEqual(c.post("/api/psu/groups/2/recall").status_code, 200)
        self.assertEqual(c.post("/api/psu/settings", json={"backlight": 3}).get_json()["status"]["backlight"], 3)
        time.sleep(1.2)                                       # 后台轮询写入历史
        self.assertTrue(c.get("/api/psu/history?seconds=60").get_json()["history"])
        r = c.post("/api/center/devices/psu/scpi", json={"command": "R 0x00 2"})
        self.assertIn("0x0000=", r.get_json()["reply"])
        c.post("/api/psu/output", json={"on": False})

    def test_joint_psu_sweep(self):
        c = self.client
        meta = c.get("/api/joint/meta").get_json()
        self.assertIn("psu_voltage", [p["key"] for p in meta["sweep_params"]])
        r = c.post("/api/joint/start", json={"type": "sweep", "params": {
            "param": "psu_voltage", "start": 2, "stop": 8, "points": 4, "settle": 0, "output_off": True,
            "probes": [{"type": "psu", "item": "iout"}, {"type": "psu", "item": "vout"}]}})
        self.assertEqual(r.status_code, 200, r.get_json())
        for _ in range(100):
            st = c.get("/api/joint/state").get_json()["state"]
            if not st["running"]:
                break
            time.sleep(0.05)
        pts = st["points"]
        self.assertEqual(len(pts), 4, st["message"])
        for p in pts:                                        # 10 Ω 模拟负载：I = V / 10
            self.assertAlmostEqual(p["psu_vout"], p["x"], delta=0.05)
            self.assertAlmostEqual(p["psu_iout"], p["x"] / 10, delta=0.01)
        self.assertFalse(c.get("/api/psu/status?refresh=1").get_json()["status"]["output"])


if __name__ == "__main__":
    unittest.main()
