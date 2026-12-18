import io
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import logic as lg  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402


def uart_capture(data: bytes, baud=115200, sr=2e6, parity="none"):
    """手工生成 UART 波形（8N1 / 8E1），返回 Capture。"""
    bp = sr / baud
    ev = []
    t = 100.0
    for b in data:
        bits = [0] + [(b >> k) & 1 for k in range(8)]
        if parity == "even":
            bits.append(bin(b).count("1") % 2)
        bits.append(1)
        for k, bit in enumerate(bits):
            ev.append((int(t + k * bp), bit))
        t += (len(bits) + 2) * bp
    return lg.from_changes([ev], [1], sr, int(t + 50), ["RX"])


class CaptureTests(unittest.TestCase):
    def test_level_and_crop(self):
        cap = lg.from_samples([0b00, 0b01, 0b01, 0b11, 0b10, 0b00], 2, 1e6)
        self.assertEqual(cap.trans, [[1, 4], [3, 5]])
        self.assertEqual([cap.level_at(0, i) for i in range(6)], [0, 1, 1, 1, 0, 0])
        c2 = cap.crop(2, 5)
        self.assertEqual(c2.samples, 3)
        self.assertEqual(c2.init, [1, 0])
        self.assertEqual(c2.trans, [[2], [1]])

    def test_stats(self):
        # 周期 10 采样、高 3 低 7 的方波
        ev = []
        for k in range(20):
            ev += [(k * 10 + 5, 1), (k * 10 + 8, 0)]
        cap = lg.from_changes([ev], [0], 1000.0, 210, ["CLK"])
        st = lg.channel_stats(cap, 0)
        self.assertAlmostEqual(st["freq"], 100.0)
        self.assertAlmostEqual(st["duty"], 30.0, places=3)
        self.assertEqual(st["edges"], 40)

    def test_window_decimates(self):
        ev = [(i, i % 2) for i in range(1, 100001)]
        cap = lg.from_changes([ev], [0], 1e6, 100002, ["FAST"])
        w = lg.window(cap, 0, cap.samples, 1000)
        ch = w["channels"][0]
        self.assertTrue(ch["decimated"])
        self.assertLessEqual(len(ch["items"]), 1000)
        small = lg.window(cap, 0, 200, 1000)["channels"][0]
        self.assertFalse(small["decimated"])
        self.assertEqual(small["items"][:3], [1, 2, 3])


class DecoderTests(unittest.TestCase):
    def test_uart_round_trip_and_autobaud(self):
        msg = b"Hi\x00\xffLAB\r\n"
        cap = uart_capture(msg)
        ann, rows, info = lg.decode(cap, "uart", {"rx": 0}, {"baud": "auto"})
        self.assertEqual(info["baud"], 115200)
        self.assertEqual(bytes(r["value"] for r in rows), msg)
        self.assertTrue(all(not r["info"] for r in rows))

    def test_uart_parity_error(self):
        cap = uart_capture(b"\x55", parity="even")
        _, rows, _ = lg.decode(cap, "uart", {"rx": 0}, {"baud": 115200, "parity": "odd"})
        self.assertIn("校验错误", rows[0]["info"])

    def test_uart_low_samplerate(self):
        cap = uart_capture(b"A", sr=200e3)
        with self.assertRaises(InstrumentError):
            lg.decode(cap, "uart", {"rx": 0}, {"baud": 115200})

    def test_sim_protocols(self):
        cap, _ = lg.sim_capture(10e6, 100000)
        _, rows, info = lg.decode(cap, "uart", {"rx": 0}, {})
        self.assertIn("Hello LAB", info["text"])
        _, rows, _ = lg.decode(cap, "i2c", {"scl": 1, "sda": 2}, {})
        # 模拟器的时间原点随机，采集可能从一次读事务中间开始：从第一个写地址字节开始比较
        k = next(i for i, r in enumerate(rows) if r["value"] == 0x50 << 1)
        rows = rows[k:]
        vals = [r["value"] for r in rows[:5]]
        self.assertEqual(vals[0], 0x50 << 1)
        self.assertEqual(vals[1], 0x10)
        self.assertEqual(vals[2], (0x50 << 1) | 1)
        self.assertEqual(vals[4], 0x5A)
        self.assertIn("NACK", rows[4]["info"])
        _, rows, _ = lg.decode(cap, "spi", {"sck": 3, "mosi": 4, "miso": 5, "cs": 6}, {"mode": 0})
        self.assertEqual(rows[0]["hex"], "MOSI 0x9F / MISO 0xFF")
        self.assertEqual(rows[1]["hex"], "MOSI 0x00 / MISO 0xEF")
        st = lg.channel_stats(cap, 7)
        self.assertAlmostEqual(st["freq"], 1000.0, delta=1)

    def test_sim_trigger(self):
        cap, note = lg.sim_capture(1e6, 20000, {"type": "rising", "channel": 7}, 10)
        self.assertEqual(note, "")
        self.assertEqual(cap.trigger_pos, 2000)
        self.assertEqual(cap.level_at(7, 1999), 0)
        self.assertEqual(cap.level_at(7, 2000), 1)

    def test_missing_channel(self):
        cap, _ = lg.sim_capture(1e6, 1000)
        with self.assertRaises(InstrumentError):
            lg.decode(cap, "i2c", {"scl": 1}, {})


class ImportTests(unittest.TestCase):
    def test_csv_samples(self):
        text = "D0,D1\n0,1\n1,1\n1,0\n0,0\n"
        cap = lg.parse_csv(text, 1e3)
        self.assertEqual(cap.names, ["D0", "D1"])
        self.assertEqual(cap.samples, 4)
        self.assertEqual(cap.trans, [[1, 3], [2]])

    def test_csv_time_and_roundtrip(self):
        cap, _ = lg.sim_capture(1e6, 5000)
        text = lg.export_csv(cap)
        back = lg.parse_file("x.csv", ("﻿" + text).encode())
        self.assertEqual(back.samplerate, 1e6)
        self.assertEqual(back.names, cap.names)
        self.assertEqual(back.trans, cap.trans)

    def test_vcd(self):
        vcd = """$timescale 1ns $end
$scope module top $end
$var wire 1 ! clk $end
$var wire 2 " bus [1:0] $end
$upscope $end
$enddefinitions $end
#0
0!
b00 "
#10
1!
#20
0!
b11 "
#30
1!
"""
        cap = lg.parse_vcd(vcd)
        self.assertEqual(cap.names, ["clk", "bus[1]", "bus[0]"])
        self.assertAlmostEqual(cap.samplerate, 1e8)
        self.assertEqual(cap.trans[0], [1, 2, 3])
        self.assertEqual(cap.trans[1], [2])

    def test_sr(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("version", "2")
            z.writestr("metadata", "[global]\nsigrok version=0.5\n\n[device 1]\ncapturefile=logic-1\n"
                                   "total probes=8\nsamplerate=1 MHz\nprobe1=A\nprobe3=C\nunitsize=1\n")
            z.writestr("logic-1-1", bytes([0b000, 0b001, 0b101]))
            z.writestr("logic-1-2", bytes([0b100, 0b000]))
        cap = lg.parse_file("t.sr", buf.getvalue())
        self.assertEqual(cap.names, ["A", "C"])
        self.assertEqual(cap.samplerate, 1e6)
        self.assertEqual(cap.samples, 5)
        self.assertEqual(cap.trans, [[1, 3], [2, 4]])


class DeviceTests(unittest.TestCase):
    def test_sim_device(self):
        events = []
        la = lg.LogicAnalyzer(conn={"type": "sim"}, on_event=lambda e, d: events.append(e))
        la.connect()
        self.assertTrue(la.online)
        la.update_settings({"samplerate": 1e6, "samples": 10000,
                            "channels": [{"index": 1, "enabled": False}, {"index": 0, "name": "TX"}]})
        s = la.capture_now()
        self.assertEqual(s["samples"], 10000)
        self.assertEqual(la.capture.nch, 15)          # 16 通道，关掉 1 个
        self.assertEqual(la.capture.names[0], "TX")
        self.assertIn("logic_capture", events)
        m = la.measure_channel(7, capture_first=False)
        self.assertAlmostEqual(m["freq"], 1000.0, delta=1)
        m = la.measure_channel(8, capture_first=False)     # D8 PWM 20 kHz 25%
        self.assertAlmostEqual(m["freq"], 20000.0, delta=50)
        self.assertAlmostEqual(m["duty"], 25.0, delta=1)
        m = la.measure_channel(9, capture_first=False)     # D9 计数器最低位：5 kHz
        self.assertAlmostEqual(m["freq"], 5000.0, delta=20)

    def test_default_16_channels(self):
        la = lg.LogicAnalyzer(conn={"type": "dslogic"})
        names = [c["name"] for c in la.settings["channels"]]
        self.assertEqual(len(names), 16)
        self.assertEqual(names[0], "D0")
        self.assertEqual(names[15], "D15")
        la.configure({"type": "sim"})
        self.assertEqual(la.settings["channels"][0]["name"], "UART_TX")
        self.assertEqual(len(la.settings["channels"]), 16)
        with self.assertRaises(InstrumentError):
            la.scpi("*IDN?")

    def test_sigrok_missing(self):
        la = lg.LogicAnalyzer(conn={"type": "sigrok", "driver": "fx2lafw"})
        old = lg.sigrok_path
        lg.sigrok_path = lambda: None
        try:
            with self.assertRaises(InstrumentError) as cm:
                la.connect()
            self.assertIn("sigrok-cli", str(cm.exception))
            self.assertEqual(la.state, "error")
            self.assertGreater(la.next_retry, 0)
        finally:
            lg.sigrok_path = old

    def test_configure_validation(self):
        la = lg.LogicAnalyzer()
        with self.assertRaises(InstrumentError):
            la.configure({"driver": "fx2; rm -rf /"})
        la.configure({"type": "file"})
        st = la.connect()
        self.assertEqual(st["state"], "online")
        with self.assertRaises(InstrumentError):
            la.capture_now()
        self.assertTrue(any(f["key"] == "driver" for f in st["conn_fields"]))


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "需要 Flask")
class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from flask import Flask
        try:
            import instruments.joint  # noqa: F401
        except ImportError:
            stub = types.ModuleType("instruments.joint")

            class JointRunner:
                last_waveform = None

                def __init__(self, *a, **k):
                    pass

                def state(self):
                    return {"running": False}

                def stop(self, wait=0):
                    pass
            stub.JointRunner = JointRunner
            sys.modules["instruments.joint"] = stub
        import api_center
        import api_logic
        import center
        cls._tmp = tempfile.TemporaryDirectory()
        cls.center = center.DeviceCenter(Path(cls._tmp.name), None, lab_sim=True)
        api_center.set_center(cls.center)
        app = Flask(__name__)
        app.register_blueprint(api_center.bp)
        app.register_blueprint(api_logic.bp)
        cls.client = app.test_client()
        cls.center.get("logic").connect()

    @classmethod
    def tearDownClass(cls):
        cls.center.stop()
        cls._tmp.cleanup()

    def test_meta_settings(self):
        d = self.client.get("/api/logic/meta").get_json()
        self.assertIn("uart", d["decoders"])
        r = self.client.post("/api/logic/settings", json={"samplerate": 4e6, "samples": 40000})
        self.assertEqual(r.get_json()["settings"]["samplerate"], 4e6)
        r = self.client.post("/api/logic/settings", json={"samples": 5})
        self.assertEqual(r.status_code, 400)

    def test_capture_window_decode_export(self):
        r = self.client.post("/api/logic/capture", json={"samplerate": 10e6, "samples": 100000})
        self.assertEqual(r.status_code, 200, r.get_json())
        cap = r.get_json()["capture"]
        self.assertEqual(cap["samples"], 100000)
        w = self.client.get("/api/logic/capture?start=0&end=50000&max_edges=200").get_json()["window"]
        self.assertEqual(len(w["channels"]), 16)
        d = self.client.post("/api/logic/decode", json={"protocol": "spi",
                                                        "channels": {"sck": 3, "mosi": 4, "miso": 5, "cs": 6},
                                                        "options": {}}).get_json()
        self.assertGreater(d["result"]["total"], 0, d)      # 旧格式请求走内置 SPI 解码器
        self.assertTrue(d["table"]["rows"])
        m = self.client.get("/api/logic/measure").get_json()
        self.assertAlmostEqual(m["channels"]["7"]["freq"], 1000.0, delta=1)
        e = self.client.get("/api/logic/export.csv")
        self.assertEqual(e.status_code, 200)
        self.assertIn("time_s", e.get_data(as_text=True))

    def test_engine_decode_api(self):
        from instruments.srd import engine
        if not engine.available()[0]:
            self.skipTest("没有 DSView 解码器")
        d = self.client.get("/api/logic/decoders").get_json()
        ids = {m["id"] for m in d["decoders"]}
        self.assertTrue(d["engine"]["available"])
        self.assertGreater(len(ids), 100)
        self.assertTrue({"1:uart", "1:i2c", "can", "builtin:uart"} <= ids)
        r = self.client.post("/api/logic/capture", json={"samplerate": 10e6, "samples": 200000})
        self.assertEqual(r.status_code, 200)
        stacks = [[{"id": "1:uart", "channels": {"rxtx": 0}, "options": {"format": "ascii"}}],
                  [{"id": "1:i2c", "channels": {"scl": 1, "sda": 2}}, {"id": "eeprom24xx"}]]
        d = self.client.post("/api/logic/decode", json={"stacks": stacks}).get_json()
        self.assertTrue(d["ok"], d)
        rows = {r["key"]: r for r in d["result"]["rows"]}
        self.assertGreater(rows["0:0:data"]["count"], 10)
        self.assertGreater(rows["1:1:ops"]["count"], 0)          # EEPROM 堆叠在 I²C 上
        text = "".join(t["text"] for t in d["table"]["rows"] if t["key"] == "0:0:data")
        self.assertIn("Hello LAB", text)
        w = self.client.get("/api/logic/decode/window?start=0&end=50000&max_per_row=5").get_json()["window"]
        self.assertTrue(any("dense" in v for v in w["rows"].values()))
        t = self.client.get("/api/logic/decode/table?rows=1:1:ops&limit=5").get_json()["table"]
        self.assertTrue(all(x["key"] == "1:1:ops" for x in t["rows"]))
        t = self.client.get("/api/logic/decode/table?around=150000&limit=20").get_json()["table"]
        self.assertIsNotNone(t["focus"])
        self.assertTrue(any(x["start"] >= 150000 for x in t["rows"]))
        e = self.client.get("/api/logic/decode/export.csv?rows=0:0:data")
        self.assertIn("time_s", e.get_data(as_text=True))
        bad = self.client.post("/api/logic/decode", json={"stacks": [[{"id": "eeprom24xx"}]]})
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post("/api/logic/decode", json={"stacks": [[{"id": "1:i2c", "channels": {"scl": 1}}]]})
        self.assertEqual(bad.status_code, 400)
        self.client.post("/api/logic/capture", json={})
        self.assertNotEqual(self.client.get("/api/logic/decode/table").status_code, 200)   # 采集已更新

    def test_device_options_hook(self):
        r = self.client.get("/api/logic/settings").get_json()
        self.assertEqual(r["settings"]["device_options"], [])
        r = self.client.post("/api/logic/settings", json={"device_options": {"vth": 1.5}})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/logic/settings", json={"device_options": {}})
        self.assertEqual(r.status_code, 200)

    def test_import(self):
        data = {"file": (io.BytesIO(b"a,b\n0,1\n1,0\n1,1\n"), "t.csv"), "samplerate": "1000"}
        r = self.client.post("/api/logic/import", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["capture"]["samples"], 3)
        r = self.client.post("/api/logic/import", data={}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)

    def test_busy(self):
        self.center.busy["logic"] = "测试任务"
        try:
            r = self.client.post("/api/logic/capture", json={})
            self.assertEqual(r.status_code, 409)
        finally:
            self.center.busy.pop("logic", None)


if __name__ == "__main__":
    unittest.main()


class DSLogicIntegrationTests(unittest.TestCase):
    """用假的 DSLogicNative 验证 logic.py 的 dslogic 后端接线（真实驱动在 test_dslogic.py 中测）。"""

    def setUp(self):
        from instruments import dslogic, logic

        class FakeDSL:
            opened = True

            def __init__(self):
                self.cfg = {}
                self.ch_mode = 0

            def available(self):
                return True, "ok"

            def scan(self):
                return [{"index": 0, "name": "DSLogic PLus", "demo": False},
                        {"index": 1, "name": "Demo", "demo": True}]

            def open(self, index=None, allow_demo=False):
                self.opened_index = index
                return self.info()

            def info(self):
                n = 16 if self.ch_mode == 0 else 4
                return {"name": "DSLogic PLus", "channels": [{"index": i, "name": str(i), "enabled": True} for i in range(n)],
                        "samplerate": 100_000_000, "limit_samples": 1_000_000,
                        "samplerates": [1_000_000, 10_000_000, 100_000_000] + ([] if n == 16 else [400_000_000]),
                        "max_samplerate": 100_000_000 if n == 16 else 400_000_000}

            def configure(self, **kw):
                self.cfg.update({k: v for k, v in kw.items() if v is not None})
                if "ch_mode" in kw and kw["ch_mode"] is not None:
                    self.ch_mode = kw["ch_mode"]
                return self.info()

            def device_options(self):
                return [{"key": "ch_mode", "label": "通道模式", "type": "select",
                         "options": [{"value": 0, "label": "100 MHz × 16"}, {"value": 2, "label": "400 MHz × 4"}],
                         "value": self.ch_mode},
                        {"key": "vth", "label": "阈值电压", "type": "number", "value": 1.0, "min": 0, "max": 5}]

            def capture(self, timeout_s=30.0):
                s = self.cfg["samples"]
                chans = {i: {"init": 0, "edges": list(range(10, s, 10))} for i in self.cfg["channels"]}
                return {"samplerate": self.cfg["samplerate"], "samples": s, "trigger_pos": None,
                        "channels": chans, "overflow": False, "hw_overflow": False, "data_error": False,
                        "message": "", "device": "DSLogic PLus"}

            def set_trigger(self, spec, nch=16, instant=False):
                self.trigger = (spec, instant)

            def set_options(self, opts):
                self.cfg.update(opts)
                return self.info()

            def start_capture(self, max_edges=0):
                self._res = self.capture()

            def wait(self, ms=200):
                return True

            def collect(self, timed_out=False):
                return self._res

            def status(self):
                return {}

            def stop(self):
                pass

            def close(self):
                self.closed = True

        self.fake = FakeDSL()
        self._orig = dslogic.default
        dslogic.default = lambda: self.fake
        self.la = logic.LogicAnalyzer(conn={"type": "dslogic"})

    def tearDown(self):
        from instruments import dslogic
        dslogic.default = self._orig

    def test_connect_capture_options(self):
        st = self.la.connect()
        self.assertEqual(st["state"], "online")
        self.assertEqual(len(self.la.settings["channels"]), 16)
        self.assertEqual(self.la.settings["samplerate"], 100e6)
        self.assertEqual(self.la.settings["samples"], 1_000_000)
        opts = {o["key"] for o in self.la.get_settings()["device_options"]}
        self.assertEqual(opts, {"ch_mode", "vth"})
        self.la.update_settings({"device_options": {"ch_mode": 2, "vth": 1.8}, "samples": 10000})
        self.assertEqual(self.fake.cfg["vth"], 1.8)
        self.assertEqual(len(self.la.settings["channels"]), 4)       # 400 MHz 模式只有 4 通道
        self.la.update_settings({"samplerate": 400e6, "channels": [{"index": 3, "enabled": False}]})
        summ = self.la.capture_now()
        self.assertEqual(summ["samples"], 10000)
        self.assertEqual(self.fake.cfg["channels"], [0, 1, 2])
        self.assertEqual(self.fake.cfg["samplerate"], 400_000_000)
        m = self.la.measure_channel(1, capture_first=False)
        self.assertAlmostEqual(m["freq"], 400e6 / 20, delta=1)
        with self.assertRaises(InstrumentError):
            self.la.update_settings({"device_options": {"bogus": 1}})
        self.la.disconnect()
        self.assertTrue(self.fake.closed)

    def test_demo_selection_and_missing_lib(self):
        self.la.configure({"dsl_device": "demo"})
        self.la.connect()
        self.assertEqual(self.fake.opened_index, 1)
        self.fake.available = lambda: (False, "未找到 DSLogic 驱动库")
        self.la.disconnect()
        with self.assertRaises(InstrumentError):
            self.la.connect()
        self.assertEqual(self.la.state, "error")


def _cap(samples, chans):
    """chans: {硬件通道: (初值, [跳变位置...])}"""
    idx = sorted(chans)
    return lg.Capture(1e6, samples, [f"D{i}" for i in idx], [chans[i][0] for i in idx],
                      [list(chans[i][1]) for i in idx], "测试", None, idx)


class SoftTriggerTests(unittest.TestCase):
    def test_validate_and_legacy(self):
        t = lg.validate_trigger({"type": "rising", "channel": 3, "position": 20})
        self.assertEqual(t["mode"], "simple")
        self.assertEqual(t["simple"], {"3": "R"})
        self.assertEqual(t["position"], 20)
        with self.assertRaises(InstrumentError):
            lg.validate_trigger({"mode": "simple", "simple": {"3": "Q"}})
        with self.assertRaises(InstrumentError):
            lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 17}})
        with self.assertRaises(InstrumentError):
            lg.validate_trigger({"mode": "serial", "serial": {"bits": 8}})      # 缺时钟
        self.assertEqual(lg.validate_trigger({"mode": "none"})["mode"], "none")

    def test_simple(self):
        cap = _cap(1000, {0: (0, [100, 200, 300, 400]), 1: (0, [250])})
        self.assertEqual(lg.find_trigger(cap, lg.validate_trigger({"mode": "simple", "simple": {"0": "R", "1": "1"}})), 300)
        self.assertEqual(lg.find_trigger(cap, lg.validate_trigger({"mode": "simple", "simple": {"0": "F"}})), 200)
        self.assertEqual(lg.find_trigger(cap, lg.validate_trigger({"mode": "simple", "simple": {"0": "C"}}), start=150), 200)
        # 只有电平条件：D0 高且 D1 高的第一个点
        self.assertEqual(lg.find_trigger(cap, lg.validate_trigger({"mode": "simple", "simple": {"0": "1", "1": "1"}})), 300)
        self.assertIsNone(lg.find_trigger(cap, lg.validate_trigger({"mode": "simple", "simple": {"5": "R"}})))

    def test_advanced_stages(self):
        cap = _cap(2000, {0: (0, [100, 110, 200, 210, 300, 310, 400, 410]), 1: (1, [350, 360, 600])})
        spec = lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 2, "list": [
            {"value0": "R", "count0": 3},                 # 第 1 级：D0 第 3 个上升沿（300）
            {"value0": "XF"}]}})                          # 第 2 级：之后 D1 的下降沿（350）
        self.assertEqual(lg.find_trigger(cap, spec), 350)
        # 连续计数：D1 高电平连续 200 个点（600 之后才有足够长的高电平？D1 600 之后为低）
        cap2 = _cap(2000, {1: (0, [100, 130, 500, 800])})
        spec2 = lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 1, "list": [
            {"value0": "X1", "count0": 50, "contiguous": True}]}})
        self.assertEqual(lg.find_trigger(cap2, spec2), 549)     # 100~130 只有 30 个点，不够
        spec3 = lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 1, "list": [
            {"value0": "X1", "count0": 50}]}})                  # 不要求连续：30 + 20
        self.assertEqual(lg.find_trigger(cap2, spec3), 519)
        # 取反与“或”
        spec4 = lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 1, "list": [
            {"value0": "1", "inv0": True, "value1": "X1", "logic": "and"}]}})
        cap3 = _cap(1000, {0: (1, [400]), 1: (0, [200])})
        self.assertEqual(lg.find_trigger(cap3, spec4), 400)    # D0 不为高 且 D1 高
        spec5 = lg.validate_trigger({"mode": "advanced", "advanced": {"stages": 1, "list": [
            {"value0": "0", "value1": "X1", "logic": "or"}]}})
        self.assertEqual(lg.find_trigger(cap3, spec5), 200)

    def test_serial(self):
        # SPI：CS(D3) 在 50 拉低，SCK(D4) 上升沿采样 MOSI(D5)，先发高位，发送 0x3C 再发 0xA5
        cs = [50]
        sck, mosi = [], []
        level = 0
        t = 60
        for byte in (0x3C, 0xA5):
            for b in range(7, -1, -1):
                bit = (byte >> b) & 1
                if bit != level:
                    mosi.append(t)
                    level = bit
                sck += [t + 5, t + 10]
                t += 10
        cap = _cap(t + 100, {3: (1, cs), 4: (0, sck), 5: (0, mosi)})
        spec = {"mode": "serial", "serial": {"start": {"3": "F"}, "stop": {"3": "R"}, "clock": {"4": "R"},
                                             "data_channel": 5, "bits": 8, "value": 0xA5}}
        hit = lg.find_trigger(cap, lg.validate_trigger(spec))
        self.assertEqual(hit, sck[2 * 15])                 # 第 16 个时钟上升沿（第二个字节的最后一位）
        spec["serial"]["value"] = 0x3C
        self.assertEqual(lg.find_trigger(cap, lg.validate_trigger(spec)), sck[2 * 7])
        spec["serial"]["value"] = 0x55
        self.assertIsNone(lg.find_trigger(cap, lg.validate_trigger(spec)))

    def test_position_capture_and_sim(self):
        cap, note = lg.sim_capture(1e6, 4000, {"mode": "simple", "simple": {"7": "R"}, "position": 25})
        self.assertEqual(cap.trigger_pos, 1000, note)
        k = cap.indices.index(7)
        self.assertEqual(cap.level_at(k, 999), 0)
        self.assertEqual(cap.level_at(k, 1000), 1)
        # 高级触发：D9（计数器最低位）上升沿之后 D10 的上升沿
        cap, note = lg.sim_capture(1e6, 4000, {"mode": "advanced", "position": 50, "advanced": {"stages": 2, "list": [
            {"value0": "XXXXXXXXXR"}, {"value0": "XXXXXXXXXXR"}]}})
        self.assertEqual(cap.trigger_pos, 2000, note)


class AsyncCaptureTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.la = lg.LogicAnalyzer(conn={"type": "sim"}, on_event=lambda e, d: self.events.append((e, d)))
        self.la.connect()
        self.la.update_settings({"samplerate": 1e6, "samples": 5000})

    def wait_idle(self, timeout=10):
        t0 = time.time()
        while self.la.capture_status()["running"] and time.time() - t0 < timeout:
            time.sleep(0.02)
        return self.la.capture_status()

    def test_single_and_repeat(self):
        st = self.la.start_capture({"capture_mode": "single"})
        self.assertIn(st["state"], ("capturing", "waiting_trigger", "done"))
        st = self.wait_idle()
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["count"], 1)
        self.assertTrue(any(e == "logic_capture" for e, _ in self.events))
        self.assertTrue(any(e == "logic_state" for e, _ in self.events))
        self.la.update_settings({"capture_mode": "repeat", "repeat_interval": 0.05})
        self.la.start_capture()
        with self.assertRaises(InstrumentError):
            self.la.start_capture()                      # 已在采集
        t0 = time.time()
        while self.la.capture_status()["count"] < 3 and time.time() - t0 < 10:
            time.sleep(0.02)
        st = self.la.stop_capture(keep=True)
        self.assertEqual(st["state"], "stopped")
        self.assertGreaterEqual(st["count"], 3)
        self.assertFalse(st["running"])
        self.assertIsNotNone(self.la.capture)

    def test_loop_instant_and_trigger_status(self):
        self.la.update_settings({"capture_mode": "loop", "instant": True,
                                 "trigger": {"mode": "simple", "simple": {"7": "R"}, "position": 10}})
        self.la.start_capture()
        t0 = time.time()
        while self.la.capture_status()["count"] < 2 and time.time() - t0 < 10:
            time.sleep(0.02)
        self.la.stop_capture()
        self.assertIsNone(self.la.capture.trigger_pos)        # 立即采集：忽略触发
        self.la.update_settings({"capture_mode": "single", "instant": False})
        self.la.start_capture()
        st = self.wait_idle()
        self.assertEqual(st["state"], "done")
        self.assertEqual(self.la.capture.trigger_pos, 500)

    def test_settings_roundtrip(self):
        s = self.la.update_settings({"trigger": {"mode": "advanced", "position": 30, "advanced": {"stages": 3, "list": [
            {"value0": "R", "logic": "or", "inv1": True, "count0": 2, "contiguous": True}]}}})
        t = s["trigger"]
        self.assertEqual(t["mode"], "advanced")
        self.assertEqual(t["advanced"]["stages"], 3)
        self.assertEqual(len(t["advanced"]["list"]), 3)
        self.assertEqual(t["advanced"]["list"][0]["logic"], "or")
        self.assertEqual(s["pretrigger"], 30)
        s = self.la.update_settings({"trigger": {"type": "falling", "channel": 2}})
        self.assertEqual(s["trigger"]["simple"], {"2": "F"})
        self.assertEqual(s["trigger"]["type"], "falling")
        with self.assertRaises(InstrumentError):
            self.la.update_settings({"capture_mode": "forever"})


class DecodeRangeAndFileTriggerTests(unittest.TestCase):
    def test_decode_range(self):
        la = lg.LogicAnalyzer(conn={"type": "sim"})
        la.connect()
        la.capture_now({"samplerate": 10e6, "samples": 200000})
        cap = la.capture
        full = lg.decode_many(cap, [[{"id": "builtin:uart", "channels": {"rx": 0}, "options": {"baud": 115200}}]])
        part = lg.decode_many(cap, [{"layers": [{"id": "builtin:uart", "channels": {"rx": 0},
                                                 "options": {"baud": 115200}}], "start": 0, "end": 60000}])
        tf = full.table(None, "", 0, 100000)
        tp = part.table(None, "", 0, 100000)
        self.assertGreater(tp["total"], 0)
        self.assertLess(tp["total"], tf["total"])
        self.assertTrue(all(r["start"] < 60000 for r in tp["rows"]))
        with self.assertRaises(InstrumentError):
            lg.decode_stack(cap, [{"id": "builtin:uart", "channels": {"rx": 0}}], 500, 100)

    def test_file_mode_trigger(self):
        la = lg.LogicAnalyzer(conn={"type": "file"})
        la.connect()
        csv_text = "D0,D1\n" + "\n".join(f"{1 if (i // 50) % 2 else 0},{1 if i >= 300 else 0}" for i in range(1000))
        la.import_file("t.csv", csv_text.encode(), samplerate=1e6)
        la.update_settings({"trigger": {"mode": "simple", "simple": {"0": "R", "1": "1"}}})
        summ = la.capture_now()
        self.assertEqual(la.capture.trigger_pos, 350, summ)


class DeviceChoiceTests(unittest.TestCase):
    def test_dsl_device_choice_validation(self):
        la = lg.LogicAnalyzer(conn={"type": "dslogic"})
        la.configure({"dsl_device": "index:2"})
        self.assertEqual(la.conn["dsl_device"], "index:2")
        opts = next(f for f in la.status()["conn_fields"] if f["key"] == "dsl_device")["options"]
        self.assertIn("index:2", [o["value"] for o in opts])
        with self.assertRaises(InstrumentError):
            la.configure({"dsl_device": "rm -rf"})
