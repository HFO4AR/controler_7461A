"""调试中心：传输层、示波器/信号源驱动（模拟器）、波形算法、联合测量与 HTTP 接口。"""

import math
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import waveform as wf  # noqa: E402
from instruments.base import InstrumentError, scpi_key, parse_number  # noqa: E402
from instruments.dg1022u import DG1022U  # noqa: E402
from instruments.sds800x import SDS800XHD, build_preamble, decode_samples, parse_preamble  # noqa: E402
from instruments.simscpi import block  # noqa: E402
from instruments.transport import parse_block, parse_host  # noqa: E402


class TransportTests(unittest.TestCase):
    def test_parse_host(self):
        self.assertEqual(parse_host("http://192.168.6.167/welcome.php"), ("192.168.6.167", 5025))
        self.assertEqual(parse_host("192.168.6.167"), ("192.168.6.167", 5025))
        self.assertEqual(parse_host("192.168.6.167:5555"), ("192.168.6.167", 5555))
        self.assertEqual(parse_host(" scope.lan "), ("scope.lan", 5025))
        with self.assertRaises(ValueError):
            parse_host("")
        with self.assertRaises(ValueError):
            parse_host("bad host!")

    def test_parse_block(self):
        data = bytes(range(256)) * 3
        raw = block(data)
        got, end = parse_block(raw)
        self.assertEqual(got, data)
        self.assertEqual(raw[end:], b"\n\n")
        self.assertIsNone(parse_block(raw[:20]))            # 不完整
        self.assertEqual(parse_block(b"DAT2,#14abcd\n")[0], b"abcd")  # 带前缀

    def test_scpi_key(self):
        self.assertEqual(scpi_key(":CHANnel1:SCALe"), "CHAN1:SCAL")
        self.assertEqual(scpi_key("chan1:scal"), "CHAN1:SCAL")
        self.assertEqual(scpi_key(":TIMebase:DELay"), "TIM:DEL")
        self.assertEqual(scpi_key(":WAVeform:INTerval"), "WAV:INT")
        self.assertEqual(scpi_key("FUNCtion:SQUare:DCYCle:CH2"), "FUNC:SQU:DCYC:CH2")

    def test_parse_number(self):
        self.assertEqual(parse_number("1.00E+02"), 100.0)
        self.assertEqual(parse_number("CH2:1.000000e+03"), 1000.0)
        self.assertIsNone(parse_number("****"))
        self.assertIsNone(parse_number("9.9E+37"))


class WaveformTests(unittest.TestCase):
    def test_preamble_roundtrip(self):
        pre = build_preamble(word=True, points=1000, first=0, sparsing=4, vdiv=0.5, voffset=0.25,
                             code_per_div=7680.0, interval=1e-9, delay=2e-6, tdiv=1e-6,
                             probe=10.0, coupling=1, bw=1, source=3)
        self.assertEqual(len(pre), 346)
        p = parse_preamble(pre)
        self.assertEqual(p["points"], 1000)
        self.assertEqual(p["sparsing"], 4)
        self.assertAlmostEqual(p["vdiv"], 0.5, places=6)       # 已乘探头
        self.assertAlmostEqual(p["voffset"], 0.25, places=6)
        self.assertAlmostEqual(p["probe"], 10.0)
        self.assertEqual(p["coupling"], "AC")
        self.assertEqual(p["bwlimit"], "20M")
        self.assertEqual(p["source"], 3)
        self.assertAlmostEqual(p["tdiv"], 1e-6)
        import struct
        # code = (v + offset) / vdiv * cpd
        codes = [int((v + 0.25) / 0.5 * 7680) for v in (0.0, 1.0, -0.5)]
        volts = decode_samples(p, struct.pack("<3h", *codes))
        for got, want in zip(volts, (0.0, 1.0, -0.5)):
            self.assertAlmostEqual(got, want, places=3)

    def test_measure_sine_and_square(self):
        dt = 1e-6
        sine = [1.5 * math.sin(2 * math.pi * 1000 * i * dt) + 0.2 for i in range(5000)]
        m = wf.measure(sine, dt)
        self.assertAlmostEqual(m["freq"], 1000, delta=1)
        self.assertAlmostEqual(m["pkpk"], 3.0, places=2)
        self.assertAlmostEqual(m["mean"], 0.2, places=2)
        self.assertAlmostEqual(m["crms"], 1.5 / math.sqrt(2), places=2)
        sq = [3.3 if (i * dt * 2000) % 1 < 0.25 else 0.0 for i in range(5000)]
        m = wf.measure(sq, dt)
        self.assertAlmostEqual(m["freq"], 2000, delta=2)
        self.assertAlmostEqual(m["duty"], 25, delta=1)
        self.assertAlmostEqual(m["top"], 3.3, delta=0.05)
        self.assertAlmostEqual(m["base"], 0.0, delta=0.05)
        noise = [0.001 * ((i * 7919) % 13 - 6) for i in range(1000)]
        self.assertIsNone(wf.measure(noise, dt, min_swing=0.1)["freq"])

    def test_tone_phase(self):
        dt, f = 1e-7, 10e3
        a = [1.0 * math.cos(2 * math.pi * f * i * dt) for i in range(4000)]
        b = [0.5 * math.cos(2 * math.pi * f * i * dt - math.radians(60)) for i in range(4000)]
        ta, tb = wf.tone(a, dt, f), wf.tone(b, dt, f)
        self.assertAlmostEqual(tb["amp"] / ta["amp"], 0.5, places=3)
        self.assertAlmostEqual(wf.wrap_phase(tb["phase"] - ta["phase"]), -60, places=1)
        self.assertEqual(wf.wrap_phase(190), -170)


class DriverSimTests(unittest.TestCase):
    def test_scope_sim(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        self.assertEqual(s.state, "online")
        self.assertIn("SDS824X HD", s.idn)
        st = s.apply({"channels": {"3": {"on": True, "scale": 0.2, "coupling": "AC", "probe": 10}},
                      "timebase": {"scale": 5e-4}, "trigger": {"source": "C1", "level": 0.1}})
        self.assertTrue(st["channels"][3]["on"])
        self.assertAlmostEqual(st["channels"][3]["scale"], 0.2)
        self.assertEqual(st["channels"][3]["coupling"], "AC")
        self.assertEqual(st["channels"][3]["probe"], 10.0)
        self.assertAlmostEqual(st["timebase"]["scale"], 5e-4)
        self.assertAlmostEqual(st["trigger"]["level"], 0.1)
        w = s.fetch_waveforms([1], 1500)
        c1 = w["channels"]["1"]
        self.assertLessEqual(c1["n"], 1500)
        self.assertAlmostEqual(c1["measure"]["freq"], 1000, delta=5)
        self.assertEqual(s.action("stop")["trigger"]["status"], "Stop")
        with self.assertRaises(InstrumentError):
            s.apply({"channels": {"1": {"coupling": "XX"}}})
        with self.assertRaises(InstrumentError):
            s.apply({})
        self.assertEqual(s.scpi("*IDN?")["reply"], s.idn)
        self.assertTrue(s.screenshot().startswith(b"\x89PNG"))
        s.disconnect()
        with self.assertRaises(InstrumentError):
            s.fetch_waveforms([1])

    def test_awg_sim(self):
        a = DG1022U(conn={"type": "sim"})
        a.connect()
        st = a.set_channel(2, {"func": "SQU", "freq": 2500, "amp": 1.5, "duty": 30, "output": True})
        ch = st["channels"][2]
        self.assertEqual(ch["func"], "SQU")
        self.assertAlmostEqual(ch["freq"], 2500)
        self.assertAlmostEqual(ch["duty"], 30)
        self.assertTrue(ch["output"])
        with self.assertRaises(InstrumentError):
            a.set_channel(1, {"freq": 1e9})
        with self.assertRaises(InstrumentError):
            a.set_channel(1, {"amp": 100})
        with self.assertRaises(InstrumentError):
            a.set_channel(3, {"freq": 1})
        sw = a.set_sweep({"start": 10, "stop": 1e4, "time": 2, "spacing": "LOG", "on": True})["sweep"]
        self.assertTrue(sw["on"])
        self.assertEqual(sw["spacing"], "LOG")
        self.assertFalse(a.action("all_off")["channels"][2]["output"])
        a.disconnect()

    def test_lan_unreachable(self):
        s = SDS800XHD(conn={"type": "lan", "host": "127.0.0.1", "port": 1})
        with self.assertRaises(InstrumentError):
            s.connect()
        self.assertEqual(s.state, "error")

    def test_configure_validation(self):
        s = SDS800XHD()
        self.assertEqual(s.conn["host"], "192.168.6.167")
        s.configure({"type": "lan", "host": "http://10.0.0.5/welcome.php"})
        self.assertEqual(s.conn["host"], "10.0.0.5")
        self.assertEqual(s.web_url(), "http://10.0.0.5/welcome.php")
        with self.assertRaises(InstrumentError):
            s.configure({"type": "usb", "usb_path": "/etc/passwd"})
        with self.assertRaises(InstrumentError):
            DG1022U().configure({"type": "lan", "host": "1.2.3.4"})   # DG1022U 没有 LAN


class JointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from center import DeviceCenter
        cls._tmp = tempfile.TemporaryDirectory()
        cls.center = DeviceCenter(Path(cls._tmp.name), None, lab_sim=True)
        cls.center.connect("scope")
        cls.center.connect("awg")

    @classmethod
    def tearDownClass(cls):
        cls.center.stop()
        cls._tmp.cleanup()

    def wait(self, timeout=60):
        deadline = time.time() + timeout
        while self.center.joint.state()["running"] and time.time() < deadline:
            time.sleep(0.05)
        return self.center.joint.state(with_points=True)

    def test_bode_matches_rc(self):
        j = self.center.joint
        j.start("bode", {"start": 1e3, "stop": 1e5, "points": 5, "amplitude": 2})
        self.assertEqual(self.center.busy.get("scope"), "频率响应（波特图）")
        with self.assertRaises(InstrumentError):
            j.start("bode", {})
        st = self.wait()
        self.assertEqual(st["done"], 5, st["message"])
        self.assertEqual(self.center.busy, {})
        fc = 1 / (2 * math.pi * 1e3 * 10e-9)
        for p in st["points"]:
            r = p["freq"] / fc
            self.assertAlmostEqual(p["gain"], -10 * math.log10(1 + r * r), delta=0.15)
            self.assertAlmostEqual(p["phase"], -math.degrees(math.atan(r)), delta=1.5)
        self.assertTrue((Path(self._tmp.name) / "joint" / st["file"]).exists())
        self.assertEqual(j.file_data(st["file"])["type"], "bode")

    def test_sweep_and_monitor(self):
        j = self.center.joint
        self.center.get("awg").set_channel(1, {"func": "SIN", "freq": 1000})
        # 前一个波特图任务会改时基/档位，这里设回适合 1 kHz 的设置
        self.center.get("scope").apply({"timebase": {"scale": 1e-3},
                                        "channels": {"1": {"scale": 1.0, "offset": 0}}})
        j.start("sweep", {"param": "amp", "start": 1, "stop": 3, "points": 3, "settle": 0,
                          "probes": [{"type": "scope", "ch": 1, "item": "pkpk"}]})
        st = self.wait()
        self.assertEqual([round(p["c1_pkpk"], 1) for p in st["points"]], [1.0, 2.0, 3.0])
        j.start("monitor", {"interval": 0.1, "count": 3, "probes": [{"type": "scope", "ch": 1, "item": "freq"}]})
        st = self.wait()
        self.assertEqual(st["done"], 3)

    def test_validation(self):
        j = self.center.joint
        with self.assertRaises(InstrumentError):
            j.start("nope", {})
        with self.assertRaises(InstrumentError):
            j.start("sweep", {"probes": []})
        with self.assertRaises(InstrumentError):
            j.start("monitor", {"probes": [{"type": "dmm"}]})     # 没有万用表
        with self.assertRaises(InstrumentError):
            j.start("bode", {"in_ch": 1, "out_ch": 1})
        with self.assertRaises(InstrumentError):
            j.file_path("../../etc/passwd")


class CenterApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.appmod = appmod
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        appmod.DATA_DIR = base
        appmod.LOG_DIR = base / "logs"
        appmod.SETTINGS_FILE = base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = appmod.build(sim=True, lab_sim=True).test_client()
        deadline = time.time() + 5
        while time.time() < deadline:
            devs = cls.client.get("/api/center/devices").get_json()["devices"]
            if all(d["state"] == "online" for d in devs if d["id"] in ("scope", "awg")):
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def test_devices(self):
        d = self.client.get("/api/center/devices").get_json()
        ids = [x["id"] for x in d["devices"]]
        self.assertEqual(ids[:3], ["dmm", "scope", "awg"])
        self.assertTrue(d["lab_sim"])
        self.assertEqual(self.client.get("/api/center/usb").status_code, 200)
        self.assertEqual(self.client.post("/api/center/devices/nope/connect").status_code, 404)

    def test_scope_api(self):
        r = self.client.get("/api/scope/settings?refresh=1")
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/api/scope/settings", json={"timebase": {"scale": 1e-3}})
        self.assertAlmostEqual(r.get_json()["settings"]["timebase"]["scale"], 1e-3)
        self.assertEqual(self.client.post("/api/scope/settings", json={"channels": {"9": {"on": True}}}).status_code, 400)
        w = self.client.get("/api/scope/waveform?channels=1,2&points=1000").get_json()["waveform"]
        self.assertIn("1", w["channels"])
        r = self.client.get("/api/scope/screenshot")
        self.assertEqual(r.mimetype, "image/png")
        r = self.client.post("/api/center/devices/scope/scpi", json={"command": ":TIMebase:SCALe?"})
        self.assertEqual(r.get_json()["reply"], "1.000000E-03")
        log = self.client.get("/api/center/devices/scope/console").get_json()["entries"]
        self.assertTrue(any(e["text"] == ":TIMebase:SCALe?" for e in log))
        self.assertEqual(self.client.get("/api/scope/meta").status_code, 200)

    def test_awg_api_and_busy(self):
        r = self.client.post("/api/awg/channel/1", json={"freq": 1234.5, "output": True})
        self.assertEqual(r.status_code, 200)
        self.assertAlmostEqual(r.get_json()["settings"]["channels"]["1"]["freq"], 1234.5)
        self.assertEqual(self.client.post("/api/awg/channel/1", json={"amp": 999}).status_code, 400)
        r = self.client.post("/api/joint/start", json={"type": "bode", "params": {"start": 1e3, "stop": 1e4, "points": 30}})
        self.assertEqual(r.status_code, 200, r.get_json())
        # 任务运行中：单台仪器的修改被拒绝，但紧急关闭输出可用
        self.assertEqual(self.client.post("/api/awg/channel/1", json={"freq": 10}).status_code, 409)
        self.assertEqual(self.client.post("/api/awg/action", json={"name": "all_off"}).status_code, 200)
        self.client.post("/api/joint/stop")
        st = self.client.get("/api/joint/state").get_json()["state"]
        self.assertFalse(st["running"])
        files = self.client.get("/api/joint/files").get_json()["files"]
        if files:
            r = self.client.get(f"/api/joint/files/{files[0]['name']}/download")
            self.assertEqual(r.status_code, 200)
            r.close()
        self.assertIn(self.client.get("/api/joint/files/..%2Fx.csv/download").status_code, (400, 404))
        self.assertEqual(self.client.get("/api/joint/files/x.csv/download").status_code, 400)

    def test_mirror_page(self):
        r = self.client.get("/scope/mirror")                    # 模拟器：提示需要 LAN
        self.assertEqual(r.status_code, 200)
        self.assertIn("LAN", r.get_data(as_text=True))
        self.client.post("/api/center/devices/scope/config", json={"type": "lan", "host": "192.0.2.10"})
        try:
            html = self.client.get("/scope/mirror?view_only=1").get_data(as_text=True)
            self.assertIn("http://192.0.2.10/Instrument/novnc/include/util.js", html)
            self.assertIn('rfb.connect("192.0.2.10", 5900, "", "websockify")', html)
            self.assertIn("view_only: true", html)
            self.assertNotIn("__", html.replace("__proto__", ""))   # 模板占位符都已替换
        finally:
            self.client.post("/api/center/devices/scope/config", json={"type": "sim"})
            self.client.post("/api/center/devices/scope/connect")

    def test_config_persist_off_in_lab_sim(self):
        r = self.client.post("/api/center/devices/scope/config", json={"type": "lan", "host": "10.1.2.3"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse((Path(self._tmp.name) / "devices.json").exists())
        self.client.post("/api/center/devices/scope/config", json={"type": "sim"})
        self.client.post("/api/center/devices/scope/connect")


if __name__ == "__main__":
    unittest.main()


class ScopeDecodeTests(unittest.TestCase):
    def test_digitize(self):
        from instruments import digitize
        vals = [0.0] * 10 + [3.3] * 10 + [0.1] * 5 + [1.7, 1.6, 1.7] + [0.0] * 5
        init, edges = digitize.to_edges(vals, 1.65, 0.3)
        self.assertEqual(init, 0)
        self.assertEqual(edges, [10, 20])            # 回到 0.1 V 是下降沿；1.6~1.7 V 在迟滞带内，不产生边沿
        th, hy = digitize.auto_threshold([0.0] * 500 + [3.3] * 500)
        self.assertAlmostEqual(th, 1.65, delta=0.1)
        self.assertGreater(hy, 0.1)

    def test_fetch_for_decode_chunks(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        s.apply({"channels": {"3": {"on": True, "scale": 1.0}}, "timebase": {"scale": 2e-4}})
        r = s.fetch_for_decode([3], 200_000)
        self.assertEqual(r["n"], 200_000)
        self.assertAlmostEqual(r["dt"] * r["n"], 2e-3, delta=1e-6)
        with self.assertRaises(InstrumentError):
            s.fetch_for_decode([4], 1000)          # C4 默认关闭

    def test_uart_decode_on_scope(self):
        try:
            from instruments.srd import engine
        except ImportError:
            self.skipTest("解码引擎不可用")
        ok_, reason = engine.available()
        if not ok_:
            self.skipTest(reason)
        import app as appmod
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        appmod.DATA_DIR, appmod.LOG_DIR, appmod.SETTINGS_FILE = base, base / "logs", base / "settings.json"
        appmod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        client = appmod.build(sim=True, lab_sim=True).test_client()
        try:
            for _ in range(50):
                if client.post("/api/center/devices/scope/connect").status_code == 200:
                    break
                time.sleep(0.1)
            # 5 ms 窗口：报文周期 2 ms，窗口里至少有一条完整报文
            client.post("/api/scope/settings", json={"channels": {"3": {"on": True, "scale": 1.0}},
                                                     "timebase": {"scale": 5e-4}})
            ids = {d["id"] for d in client.get("/api/scope/decoders").get_json()["decoders"]}
            uart = next(i for i in ("1:uart", "0:uart", "uart") if i in ids)
            r = client.post("/api/scope/decode", json={
                "stack": [{"id": uart, "channels": {"rxtx": 3, "rx": 3},
                           "options": {"baudrate": 115200, "format": "ascii"}}],
                "points": 200000})
            d = r.get_json()
            self.assertEqual(r.status_code, 200, d)
            data_rows = {"rxtx-data", "rx-data", "data"}
            raw = bytearray()
            for a in d["result"]["annotations"]:
                if a.get("ann_id") not in data_rows:
                    continue
                if isinstance(a.get("value"), int):
                    raw.append(a["value"] & 0xFF)
                else:
                    raw.append(int(a["texts"][-1], 16) if len(a["texts"][-1]) == 2 else ord(a["texts"][-1][0]))
            self.assertIn(b"Hello SDS824X HD\r\n", bytes(raw))
            self.assertEqual(client.post("/api/scope/decode", json={"stack": []}).status_code, 400)
        finally:
            appmod.shutdown()
            tmp.cleanup()


class SerialTransportTests(unittest.TestCase):
    """用伪终端把模拟示波器接到串口上，验证驱动经串口的完整通信（含二进制波形块）。"""

    def setUp(self):
        import os
        import pty
        import threading
        from instruments.sds800x import SimSDS
        self.master, slave = pty.openpty()
        self.path = os.ttyname(slave)
        self._slave = slave
        self.sim = SimSDS()
        self.stop = threading.Event()

        def serve():
            buf = b""
            while not self.stop.is_set():
                import select
                r, _, _ = select.select([self.master], [], [], 0.05)
                if not r:
                    continue
                try:
                    buf += os.read(self.master, 4096)
                except OSError:
                    return
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self.sim.write(line.decode())
                    while self.sim.out:
                        item = self.sim.out.pop(0)
                        if item is None:
                            continue
                        os.write(self.master, item if isinstance(item, bytes) else (item + "\n").encode())
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()

    def tearDown(self):
        import os
        self.stop.set()
        self.thread.join(1)
        os.close(self.master)
        os.close(self._slave)

    def test_scope_over_serial(self):
        s = SDS800XHD()
        s.configure({"type": "serial", "serial_path": self.path, "baud": 921600})
        st = s.connect()
        self.assertEqual(st["state"], "online")
        self.assertIn("串口", st["message"])
        self.assertIn("SDS824X HD", s.idn)
        w = s.fetch_waveforms([1], 1000)
        self.assertAlmostEqual(w["channels"]["1"]["measure"]["freq"], 1000, delta=10)
        self.assertEqual(s.scpi(":TIMebase:SCALe?")["reply"], "2.000000E-04")
        s.disconnect()

    def test_serial_config_validation(self):
        s = SDS800XHD()
        with self.assertRaises(InstrumentError):
            s.configure({"type": "serial", "serial_path": ""})
        with self.assertRaises(InstrumentError):
            s.configure({"type": "serial", "serial_path": "/dev/ttyUSB0", "baud": 12345})
        with self.assertRaises(InstrumentError):
            DG1022U().configure({"type": "serial", "serial_path": "/dev/ttyUSB0"})


class ScopeGentleTests(unittest.TestCase):
    """实机问题回归：采集未完成时不读数据；描述块为空（count=0、vdiv=0）时安全返回。"""

    def test_live_waits_while_armed(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        s.apply({"timebase": {"scale": 0.1}})          # 一帧 1 s，单次触发期间状态为 Ready
        s.send([":TRIGger:MODE SINGle"])
        n_before = s.console[-1]["seq"]
        w = s.fetch_waveforms([1], 1000, live=True)
        self.assertTrue(w.get("waiting"))
        self.assertEqual(w["channels"], {})
        self.assertEqual(s.console[-1]["seq"], n_before)   # 没有发送任何命令

    def test_empty_preamble(self):
        import json
        from instruments.simscpi import block as mkblock
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        sim = s.transport
        orig = sim.handle

        def handle(key, arg, is_query):
            if key == "WAV:PRE" and is_query:      # 模拟实机：采集一直未完成时的描述块
                return mkblock(build_preamble(word=True, points=0, first=0, sparsing=1, vdiv=0.0,
                                              voffset=0.0, code_per_div=0.0, interval=float("inf"),
                                              delay=0.0, tdiv=1e-3, probe=10.0, coupling=0, bw=0,
                                              source=1))
            if key == "WAV:DATA" and is_query:
                raise AssertionError("描述块为空时不应再读 DATA?")
            return orig(key, arg, is_query)
        sim.handle = handle
        w = s.fetch_waveforms([1], 1000)
        self.assertTrue(w["channels"]["1"]["pending"])
        json.dumps(w, allow_nan=False)                  # 不能出现 Infinity/NaN
        with self.assertRaises(InstrumentError):
            s.fetch_for_decode([1], 1000, freeze=False)

    def test_transfer_params_cached(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        s.fetch_waveforms([1], 1000)
        seq = s.console[-1]["seq"] if s.console else 0
        s._log("tx", "marker")
        s.fetch_waveforms([1], 1000)
        sent = [e["text"] for e in s.console if e["seq"] > seq]
        self.assertEqual(sent, ["marker"])              # 波形读取不进日志，也不重复发送传输参数
        self.assertEqual(s._wav_cfg[1], math.ceil(s.settings["acquire"]["points"] / 1000))


class ScopeNoWedgeTests(unittest.TestCase):
    """实机问题回归：SDS824X HD（固件 4.8.12）运行中读 DATA? 会卡死；所有读取路径都必须先停止。"""

    def setUp(self):
        self.s = SDS800XHD(conn={"type": "sim"})
        self.s.connect()
        self.sim = self.s.transport

    def assertNotWedged(self):
        self.assertFalse(self.sim.wedged, "示波器模拟器被卡死：有代码在运行中读取了波形数据")
        self.assertTrue(self.sim.running, "读完后应恢复运行")

    def test_emulation_wedges_on_running_read(self):
        # 确认模拟器真的复现了实机行为
        self.sim.write(":WAVeform:SOURce C1")
        self.sim.query_block(":WAVeform:DATA?")
        self.assertTrue(self.sim.wedged)
        self.assertEqual(self.sim.query(":TRIGger:STATus?"), "Arm")
        self.sim.write(":TRIGger:STOP")
        self.sim.write(":TRIGger:RUN")
        self.assertEqual(self.sim.query(":TRIGger:STATus?"), "Arm")   # STOP/RUN 也救不回来

    def test_all_read_paths_stop_first(self):
        s = self.s
        s.apply({"channels": {"3": {"on": True}}, "timebase": {"scale": 2e-4}})
        w = s.fetch_waveforms([1, 2, 3], 2000, live=True)
        self.assertIn("1", w["channels"])
        self.assertNotWedged()
        s.fetch_waveforms([1], 2000)
        self.assertNotWedged()
        s.fetch_for_decode([3], 100_000, freeze=False, resume=True)      # freeze=False 也必须先停止
        self.assertNotWedged()
        self.assertTrue(s.screenshot().startswith(b"\x89PNG"))
        self.assertNotWedged()
        r = s.fetch_for_decode([3], 50_000, resume=False)               # 解码后保持停止
        self.assertEqual(r["n"], 50_000)
        self.assertFalse(self.sim.wedged)
        self.assertEqual(s.query(":TRIGger:STATus?"), "Stop")
        s.action("run")
        s.single_fetch([1, 2], 2000)                                    # 单次触发后读取
        self.assertFalse(self.sim.wedged)

    def test_joint_paths_do_not_wedge(self):
        from center import DeviceCenter
        tmp = tempfile.TemporaryDirectory()
        c = DeviceCenter(Path(tmp.name), None, lab_sim=True)
        try:
            c.connect("scope")
            c.connect("awg")
            c.joint.start("sweep", {"param": "amp", "start": 1, "stop": 2, "points": 2, "settle": 0,
                                    "probes": [{"type": "scope", "ch": 1, "item": "pkpk"},
                                               {"type": "scope", "ch": 1, "item": "freq", "mode": "hw"}]})
            while c.joint.state()["running"]:
                time.sleep(0.05)
            c.joint.start("bode", {"start": 1e3, "stop": 1e4, "points": 2})
            while c.joint.state()["running"]:
                time.sleep(0.05)
            self.assertEqual(c.joint.state()["done"], 2, c.joint.state()["message"])
            self.assertFalse(c.get("scope").transport.wedged)
        finally:
            c.stop()
            tmp.cleanup()


class ReleaseOnDisconnectTests(unittest.TestCase):
    def test_scope_releases_remote(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        sim = s.transport
        sim.store["SYST:REM"] = "ON"
        s.disconnect()
        self.assertEqual(sim.store["SYST:REM"], "OFF")
        self.assertTrue(any(e["text"] == ":SYSTem:REMote OFF" for e in s.console))


class ScopeFullWindowTests(unittest.TestCase):
    """实机问题回归：10M 存储时一次 DATA? 只覆盖 500 万原始点，必须分段读满整个屏幕。"""

    def test_live_read_covers_full_window(self):
        s = SDS800XHD(conn={"type": "sim"})
        s.connect()
        s.apply({"timebase": {"scale": 5e-4}, "acquire": {"mdepth": "10M"}})
        total = int(s.settings["acquire"]["points"])
        self.assertGreater(total, 5_000_000)
        w = s.fetch_waveforms([1], 2000, live=True)
        c = w["channels"]["1"]
        span = c["n"] * c["dt"]
        self.assertGreaterEqual(c["n"], 1990)
        self.assertAlmostEqual(span, 10 * 5e-4, delta=5e-6)       # 覆盖整整 10 格
        self.assertFalse(s.transport.wedged)


class UsbtmcGuardTests(unittest.TestCase):
    """防止信号源/示波器在 /dev/usbtmcN 节点号漂移时误连 7461A 万用表（触发 Err-113）。"""

    def test_saved_usbtmc_path_will_not_hijack_dmm(self):
        from unittest.mock import patch
        from instruments.transport import TransportError, resolve_usbtmc
        only_dmm = [{"path": "/dev/usbtmc0", "vid": "1334", "pid": "0201",
                     "vendor": "ADCMT", "product": "AD7461A"}]
        with patch("instruments.transport.scan_usbtmc", return_value=only_dmm):
            self.assertIsNone(resolve_usbtmc("", ("1ab1", "0400")))
            with self.assertRaises(TransportError):
                resolve_usbtmc("/dev/usbtmc0", ("1ab1", "0400"), vendor_name="RIGOL DG1022U")
            with patch("instruments.base.UsbtmcTransport") as mock_tmc:
                awg = DG1022U(conn={"type": "usb", "usb_path": "/dev/usbtmc0"})
                with self.assertRaises(InstrumentError):
                    awg.connect()
                mock_tmc.assert_not_called()

    def test_saved_usbtmc_path_redirects_when_plug_order_changes(self):
        from unittest.mock import patch
        from instruments.transport import resolve_usbtmc
        swapped = [
            {"path": "/dev/usbtmc0", "vid": "1334", "pid": "0201", "vendor": "ADCMT", "product": "AD7461A"},
            {"path": "/dev/usbtmc1", "vid": "1ab1", "pid": "0588", "vendor": "RIGOL", "product": "DG1022U"},
        ]
        with patch("instruments.transport.scan_usbtmc", return_value=swapped):
            self.assertEqual(resolve_usbtmc("/dev/usbtmc0", ("1ab1", "0400")), "/dev/usbtmc1")

    def test_idn_guard_aborts_before_scpi_queries(self):
        for fake_idn in ("DCVN +024.5913E-03", "ADC Corp.,7461A,362600403,D00"):
            sent = []

            class FakeTransport:
                def describe(self):
                    return "fake"

                def query(self, cmd, timeout=None):
                    sent.append(cmd)
                    return fake_idn

                def write(self, cmd):
                    sent.append(cmd)

                def close(self):
                    pass

            awg = DG1022U(conn={"type": "usb"})
            awg._open_transport = FakeTransport
            with self.assertRaises(InstrumentError):
                awg.connect()
            self.assertEqual(sent, ["*IDN?"], f"误连万用表时不应继续发送 SCPI 命令: {sent}")
