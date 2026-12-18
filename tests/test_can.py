"""CAN 分析仪：slcan 编解码、SocketCAN 帧打包、CANable 自动识别、伪终端端到端（仿 CANable 固件）、模拟器与 HTTP 接口。"""

import os
import select
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import canbus  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402
from instruments.canbus import (CanAnalyzer, Frame, SocketCanBus, classify_slcan, format_cansend,  # noqa: E402
                                make_frame, parse_cansend, scan_can, slcan_decode, slcan_encode)


def wait_for(cond, timeout=3.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


class CodecTests(unittest.TestCase):
    def test_slcan_classic(self):
        self.assertEqual(slcan_encode(Frame(0x123, bytes.fromhex("1122"))), "t12321122")
        self.assertEqual(slcan_encode(Frame(0x18FEF100, b"\x00\xff", ext=True)), "T18FEF100200FF")
        self.assertEqual(slcan_encode(Frame(0x7DF, b"", rtr=True, dlc=8)), "r7DF8")
        f = slcan_decode("T18FEF1002AABB")
        self.assertEqual((f.id, f.ext, f.data), (0x18FEF100, True, b"\xaa\xbb"))
        f = slcan_decode("r1234")
        self.assertTrue(f.rtr)
        self.assertEqual(f.length, 4)
        self.assertIsNone(slcan_decode("V1013"))
        self.assertIsNone(slcan_decode(""))
        with self.assertRaises(ValueError):
            slcan_decode("t1234AA")                       # DLC 4 只有 1 字节数据
        with self.assertRaises(ValueError):
            slcan_decode("t1239" + "00" * 9)              # 经典帧 DLC > 8

    def test_slcan_fd(self):
        f = Frame(0x123, bytes(range(10)), fd=True, brs=True)
        s = slcan_encode(f)
        self.assertTrue(s.startswith("b1239"))            # 10 字节补到 12 字节，DLC 码 9
        self.assertEqual(len(s), 5 + 24)
        g = slcan_decode(s)
        self.assertTrue(g.fd and g.brs)
        self.assertEqual(g.data, bytes(range(10)) + b"\x00\x00")
        g = slcan_decode("D00000001F" + "AB" * 64)
        self.assertEqual((g.ext, g.fd, g.brs, len(g.data)), (True, True, False, 64))

    def test_cansend_syntax(self):
        f = parse_cansend("123#11.22.33")
        self.assertEqual((f.id, f.ext, f.data), (0x123, False, b"\x11\x22\x33"))
        self.assertTrue(parse_cansend("00000123#").ext)
        f = parse_cansend("7DF#R8")
        self.assertTrue(f.rtr)
        self.assertEqual(f.length, 8)
        f = parse_cansend("123##1" + "AA" * 9)
        self.assertTrue(f.fd and f.brs)
        self.assertEqual(len(f.data), 12)
        for bad in ("xyz", "123#1", "123#" + "00" * 9, "800#00"):
            with self.assertRaises(InstrumentError, msg=bad):
                parse_cansend(bad)
        for text in ("123#1122", "18FEF100#00FF", "7DF#R8"):
            self.assertEqual(format_cansend(parse_cansend(text)), text)
        self.assertEqual(format_cansend(parse_cansend("123##1AABB")), "123##1AABB")

    def test_make_frame(self):
        self.assertTrue(make_frame({"id": "800", "data": ""}).ext)          # 超过 7FF 自动扩展帧
        self.assertEqual(make_frame({"id": "1", "data": "0x11, 0x22"}).data, b"\x11\x22")
        self.assertEqual(make_frame({"id": 5, "data": [1, 2, 300]}).data, b"\x01\x02\x2c")
        with self.assertRaises(InstrumentError):
            make_frame({"id": "123", "data": "11 22 33 44 55 66 77 88 99"})
        with self.assertRaises(InstrumentError):
            make_frame({"id": "123", "fd": True, "rtr": True})
        with self.assertRaises(InstrumentError):
            make_frame({"id": "20000000", "ext": True})

    def test_socketcan_pack(self):
        for f in (Frame(0x123, b"\x01\x02"), Frame(0x1ABCDEF0, b"", ext=True), Frame(0x7DF, b"", rtr=True, dlc=8),
                  Frame(0x456, bytes(range(20)), fd=True, brs=True)):
            raw = SocketCanBus.pack(f)
            self.assertEqual(len(raw), 72 if f.fd else 16)
            g = SocketCanBus.unpack(raw, 1.0)
            self.assertEqual((g.id, g.ext, g.rtr, g.fd, g.brs, g.length), (f.id, f.ext, f.rtr, f.fd, f.brs, len(canbus.fd_pad(f.data)) if f.fd else f.length))
        import struct
        err = struct.pack("=IB3x8s", canbus.CAN_ERR_FLAG | 0x004 | 0x200, 8, bytes([0, 0x20, 0, 0, 0, 0, 130, 0]))
        g = SocketCanBus.unpack(err)
        self.assertTrue(g.err)
        self.assertIn("发送被动", g.note)
        self.assertIn("TEC=130", g.note)


class DetectTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify_slcan({"vid": "16d0", "pid": "117e", "product": "CANable2 b158aa7"})[1:], (True, "high"))
        self.assertEqual(classify_slcan({"vid": "ad50", "pid": "60c4", "product": "CANable abc"})[1:], (False, "high"))
        self.assertTrue(classify_slcan({"vid": "1234", "pid": "5678", "product": "CANable2 fork"})[1])
        self.assertEqual(classify_slcan({"vid": "0483", "pid": "5740", "product": "slcan adapter"})[2], "low")
        self.assertIsNone(classify_slcan({"vid": "0483", "pid": "5740", "product": "STM32 Virtual ComPort"}))
        self.assertIsNone(classify_slcan({"vid": "1a86", "pid": "7523", "product": "USB Serial"}))

    def _usb(self, root, name, vid, pid, product):
        d = root / "devices" / name
        d.mkdir(parents=True)
        (d / "idVendor").write_text(vid)
        (d / "idProduct").write_text(pid)
        (d / "product").write_text(product)
        (d / f"{name}:1.0").mkdir()
        return d

    def test_scan_fake_sysfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sysr, devr = Path(tmp) / "sys", Path(tmp) / "dev"
            devr.mkdir()
            v2 = self._usb(sysr, "1-1", "16d0", "117e", "CANable2 abc")
            v1 = self._usb(sysr, "1-2", "ad50", "60c4", "CANable def")
            other = self._usb(sysr, "1-3", "1a86", "7523", "USB Serial")
            gs = self._usb(sysr, "1-4", "1d50", "606f", "canable gs_usb")
            gs_nonet = self._usb(sysr, "1-5", "1d50", "606f", "candleLight USB to CAN adapter")
            tty = sysr / "class" / "tty"
            tty.mkdir(parents=True)
            for name, usb in (("ttyACM0", v1), ("ttyACM1", v2), ("ttyUSB0", other)):
                (tty / name).mkdir()
                os.symlink(usb / f"{usb.name}:1.0", tty / name / "device")
                (devr / name).write_text("")
            drv = sysr / "bus" / "usb" / "drivers" / "gs_usb"
            drv.mkdir(parents=True)
            os.symlink(drv, gs / "1-4:1.0" / "driver")
            net = sysr / "class" / "net"
            for name, typ in (("can0", "280"), ("eth0", "1"), ("vcan0", "280")):
                (net / name).mkdir(parents=True)
                (net / name / "type").write_text(typ)
            os.symlink(gs / "1-4:1.0", net / "can0" / "device")
            usbdevs = sysr / "bus" / "usb" / "devices"
            usbdevs.mkdir(parents=True)
            for u in (v1, v2, other, gs, gs_nonet):
                os.symlink(u, usbdevs / u.name)
            found = scan_can(str(sysr), str(devr), with_ip=False)
            kinds = [(c["kind"], c.get("path") or c.get("iface"), c["fd"], c["auto"]) for c in found]
            self.assertEqual(kinds[0], ("slcan", str(devr / "ttyACM0"), False, True))
            self.assertEqual(kinds[1], ("slcan", str(devr / "ttyACM1"), True, True))
            self.assertEqual(kinds[2][:2], ("socketcan", "can0"))
            self.assertIn("gs_usb", found[2]["label"])
            self.assertTrue(any(c["kind"] == "hint" and "gs_usb" in c["hint"] for c in found))
            vcan = next(c for c in found if c.get("iface") == "vcan0")
            self.assertFalse(vcan["auto"])
            self.assertFalse(any(c.get("path", "").endswith("ttyUSB0") for c in found))


class FakeCanable:
    """伪终端另一端扮演 CANable 2.0 slcan 固件：不回 ACK，V 回版本，打开后周期发帧。"""

    def __init__(self):
        import pty
        self.master, self.slave_fd = pty.openpty()
        self.path = os.ttyname(self.slave_fd)
        self.cmds: list[str] = []
        self.open = False
        self.stop = threading.Event()
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        buf = b""
        last = 0.0
        while not self.stop.is_set():
            r, _, _ = select.select([self.master], [], [], 0.01)
            if r:
                try:
                    buf += os.read(self.master, 1024)
                except OSError:
                    return
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    cmd = line.decode()
                    if not cmd:
                        continue
                    self.cmds.append(cmd)
                    if cmd == "V":
                        os.write(self.master, b"b158aa7 github.com/normaldotcom/canable2-fw.git\r")
                    elif cmd == "O":
                        self.open = True
                    elif cmd == "C":
                        self.open = False
                    elif cmd == "E":
                        os.write(self.master, b"CANable Error Register: 0")
            if self.open and time.monotonic() - last > 0.02:
                last = time.monotonic()
                os.write(self.master, b"t1232AABB\rT18FEF1001FF\rb1249" + b"00" * 12 + b"\r")

    def close(self):
        self.stop.set()
        self.t.join(1)
        os.close(self.master)
        os.close(self.slave_fd)


class SlcanEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.fw = FakeCanable()
        self.dev = CanAnalyzer(conn={"type": "serial", "serial_path": self.fw.path, "bitrate": 250000})

    def tearDown(self):
        self.dev.disconnect()
        self.fw.close()

    def test_open_receive_send(self):
        st = self.dev.connect()
        self.assertEqual(st["state"], "online", st["message"])
        self.assertIn("canable2-fw", self.dev.idn)
        self.assertTrue(wait_for(lambda: "O" in self.fw.cmds))
        cmds = self.fw.cmds
        self.assertIn("S5", cmds)
        self.assertIn("M0", cmds)
        self.assertLess(cmds.index("S5"), cmds.index("O"))
        self.assertTrue(wait_for(lambda: len(self.dev.id_table()) >= 2))
        self.assertTrue(wait_for(lambda: len(self.dev.id_table()) >= 3))
        ids = {(e["id"], e["ext"]) for e in self.dev.id_table()}
        self.assertIn((0x123, False), ids)
        self.assertTrue(next(e for e in self.dev.id_table() if e["id"] == 0x124)["flags"] & canbus.F_FD)
        self.assertIn((0x18FEF100, True), ids)
        e = next(e for e in self.dev.id_table() if e["id"] == 0x123)
        self.assertEqual(e["data"], "AABB")
        self.dev.send(make_frame({"id": "321", "data": "0102"}))
        self.assertTrue(wait_for(lambda: "t32120102" in self.fw.cmds))
        r = self.dev.scpi("7DF#02010C")
        self.assertIn("7DF#02010C", r["reply"])
        self.assertTrue(wait_for(lambda: "t7DF302010C" in self.fw.cmds))
        self.assertIn("Error Register", self.dev.scpi("E")["reply"])
        with self.assertRaises(InstrumentError):
            self.dev.scpi("X")
        # 未识别为 CANable 2.x（伪终端没有 USB 信息）时不允许 FD
        with self.assertRaises(InstrumentError):
            self.dev.send(make_frame({"id": "1", "fd": True, "data": "00"}))

    def test_listen_only_and_reconfigure(self):
        self.dev.connect()
        self.dev.reconfigure_bus({"bitrate": 1000000, "listen_only": True})
        self.assertTrue(wait_for(lambda: "M1" in self.fw.cmds and "S8" in self.fw.cmds))
        with self.assertRaises(InstrumentError):
            self.dev.send(make_frame({"id": "1", "data": "00"}))
        with self.assertRaises(InstrumentError):
            self.dev.reconfigure_bus({"bitrate": 800000})        # slcan 没有 800k

    def test_unplug_marks_error(self):
        self.dev.connect()
        self.fw.close()
        self.fw = type("Dummy", (), {"close": lambda s: None})()
        self.assertTrue(wait_for(lambda: self.dev.state == "error", 3))


class SimAnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.events = []
        self.dev = CanAnalyzer(conn={"type": "sim", "fd": True}, on_event=lambda e, d: self.events.append(e))
        self.dev.data_dir = Path(self.tmp.name)
        self.dev.connect()

    def tearDown(self):
        self.dev.disconnect()
        self.tmp.cleanup()

    def test_traffic_stats_obd(self):
        self.assertTrue(wait_for(lambda: len(self.dev.id_table()) >= 5))
        ids = {e["id"] for e in self.dev.id_table()}
        self.assertTrue({0x0C9, 0x1F5, 0x3E9, 0x18FEF100, 0x123} <= ids)
        self.assertTrue(wait_for(lambda: next(e for e in self.dev.id_table() if e["id"] == 0x0C9)["count"] > 20))
        e = next(e for e in self.dev.id_table() if e["id"] == 0x0C9)
        self.assertAlmostEqual(e["period"], 0.010, delta=0.008)
        time.sleep(0.6)
        st = self.dev.stats()
        self.assertGreater(st["rx_fps"], 100)
        self.assertGreater(st["bus_load"], 1)
        self.assertIn("can_frames", self.events)
        self.dev.send(parse_cansend("7DF#02010C"))
        self.assertTrue(wait_for(lambda: any(e["id"] == 0x7E8 for e in self.dev.id_table())))
        rows = self.dev.frames_since(0, 100000)
        self.assertTrue(any(r[2] == "tx" and r[3] == 0x7DF for r in rows))
        seq = rows[-1][0]
        time.sleep(0.1)
        newer = self.dev.frames_since(seq)
        self.assertTrue(newer and newer[0][0] == seq + 1)
        self.assertIn("seq,time,dir", self.dev.export_csv())
        self.dev.clear()
        self.assertLess(len(self.dev.frames_since(0)), 50)

    def test_periodic_record_replay(self):
        p = self.dev.periodic_add({"id": "555", "data": "00 10", "period_ms": 20, "counter": 0})
        self.assertTrue(wait_for(lambda: self.dev.periodic[0]["sent"] >= 5))
        self.assertNotEqual(self.dev.periodic[0]["data"], "0010")       # 计数字节在增加
        self.dev.periodic_update(p["pid"], {"enabled": False})
        n = self.dev.periodic[0]["sent"]
        time.sleep(0.1)
        self.assertLessEqual(self.dev.periodic[0]["sent"], n + 1)
        self.dev.periodic_remove(p["pid"])
        self.assertEqual(self.dev.periodic, [])

        self.dev.start_record()
        self.dev.send(parse_cansend("456#DEADBEEF"))
        time.sleep(0.2)
        rec = self.dev.stop_record()
        self.assertGreater(rec["count"], 10)
        path = self.dev.log_path(rec["name"])
        text = path.read_text()
        self.assertIn("456#DEADBEEF T", text)
        frames = CanAnalyzer.parse_log(text)
        self.assertTrue(any(f.id == 0x456 for _, f in frames))
        self.dev.clear()
        self.dev.start_replay(rec["name"], speed=5, only_dir="T")
        self.assertTrue(wait_for(lambda: not self.dev.replay["running"]))
        self.assertEqual(self.dev.replay["done"], 1)
        self.assertTrue(any(e["id"] == 0x456 and e["dir"] == "tx" for e in self.dev.id_table()))
        with self.assertRaises(InstrumentError):
            self.dev.log_path("../x.log")
        self.dev.delete_log(rec["name"])
        self.assertEqual(self.dev.list_logs(), [])


class CanApiTests(unittest.TestCase):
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
            if cls.client.post("/api/center/devices/can/connect").status_code == 200:
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def test_routes(self):
        c = self.client
        devs = {d["id"]: d for d in c.get("/api/center/devices").get_json()["devices"]}
        self.assertEqual(devs["can"]["state"], "online")
        st = c.get("/api/can/status").get_json()
        self.assertEqual(st["caps"]["backend"], "sim")
        self.assertIn(500000, st["caps"]["bitrates"])
        self.assertIsInstance(c.get("/api/can/scan").get_json()["devices"], list)
        r = c.post("/api/can/send", json={"id": "7DF", "data": "02 01 0D"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(c.post("/api/can/send", json={"frame": "123#11223344", "repeat": 3}).get_json()["count"], 3)
        self.assertEqual(c.post("/api/can/send", json={"id": "123", "data": "zz"}).status_code, 400)
        self.assertEqual(c.post("/api/can/send", json={"id": "1", "fd": True, "data": "00"}).status_code, 400)  # FD 未开
        time.sleep(0.3)
        ids = c.get("/api/can/ids").get_json()["ids"]
        self.assertTrue(any(e["id"] == 0x7E8 for e in ids))
        fr = c.get("/api/can/frames?limit=10").get_json()
        self.assertLessEqual(len(fr["frames"]), 10)
        r = c.post("/api/can/bus", json={"bitrate": 250000, "fd": True, "data_bitrate": 2000000})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["device"]["extra"]["bitrate"], 250000)
        self.assertTrue(r.get_json()["device"]["extra"]["fd"])
        self.assertEqual(c.post("/api/can/bus", json={"bitrate": 12345}).status_code, 400)
        r = c.post("/api/can/periodic", json={"action": "add", "id": "100", "data": "01", "period_ms": 50})
        pid = r.get_json()["item"]["pid"]
        self.assertEqual(c.post("/api/can/periodic", json={"action": "update", "pid": pid, "enabled": False}).status_code, 200)
        self.assertEqual(c.post("/api/can/periodic", json={"action": "clear"}).get_json()["periodic"], [])
        r = c.post("/api/can/record/start").get_json()
        self.assertTrue(r["recording"]["active"])
        time.sleep(0.2)
        r = c.post("/api/can/record/stop").get_json()
        name = r["recording"]["name"]
        dl = c.get(f"/api/can/logs/{name}/download")
        self.assertEqual(dl.status_code, 200)
        dl.close()
        self.assertEqual(c.post(f"/api/can/logs/{name}/delete").status_code, 200)
        self.assertEqual(c.get("/api/can/logs/nope.log/download").status_code, 404)
        csv = c.get("/api/can/export.csv")
        self.assertIn("seq,time,dir", csv.get_data(as_text=True))
        r = c.post("/api/center/devices/can/scpi", json={"command": "7DF#02010C"})
        self.assertIn("已发送", r.get_json()["reply"])
        self.assertEqual(c.post("/api/can/clear").status_code, 200)


if __name__ == "__main__":
    unittest.main()
