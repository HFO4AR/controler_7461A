"""逻辑分析仪：脉冲 / 边沿 / 搜索、.dsl / .sr / VCD / gnuplot、配置文件、解码器中文名。"""

import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instruments import logic as lg  # noqa: E402
from instruments import logic_files as lf  # noqa: E402
from instruments import logic_query as lq  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402


def make_cap():
    """D0：100 kHz 方波（10 MHz 采样，周期 100 点，高 30 点）；D3：一个上升沿；D5：常高。"""
    n = 10000
    d0 = []
    for k in range(0, n, 100):
        if k:
            d0.append(k)          # 上升沿（从低到高）
        d0.append(k + 30)         # 下降沿
    # init=1：第一个边沿（30）是下降沿
    trans = [d0, [5000], []]
    return lg.Capture(10e6, n, ["CLK", "SIG", "HIGH"], [1, 0, 1], trans, "测试", 2500, [0, 3, 5])


class QueryTests(unittest.TestCase):
    def test_pulse(self):
        cap = make_cap()
        p = lq.pulse(cap, 0, 150)          # 第二个周期的低电平段 130..200
        self.assertEqual(p["level"], 0)
        self.assertEqual((p["start"], p["end"]), (130, 200))
        self.assertEqual(p["width"], 70)
        self.assertEqual(p["period"], 100)
        self.assertAlmostEqual(p["freq"], 100e3)
        self.assertAlmostEqual(p["duty"], 30.0)
        p = lq.pulse(cap, 0, 210)          # 高电平段 200..230
        self.assertEqual(p["level"], 1)
        self.assertAlmostEqual(p["width_s"], 3e-6)
        self.assertAlmostEqual(p["duty"], 30.0)
        with self.assertRaises(InstrumentError):
            lq.pulse(cap, 7, 10)            # 没有 D7

    def test_edges(self):
        cap = make_cap()
        r = lq.edges(cap, 0, 1000)
        ch = r["channels"]["0"]
        self.assertEqual(ch["falling"], 10)  # 30,130,...,930
        self.assertEqual(ch["rising"], 9)    # 100,...,900
        self.assertEqual(ch["edges"], 19)
        self.assertEqual(r["channels"]["3"], {"name": "SIG", "rising": 0, "falling": 0, "edges": 0})
        self.assertEqual(lq.edges(cap, 4000, 6000)["channels"]["3"]["rising"], 1)

    def test_search_patterns(self):
        cap = make_cap()
        # 模式第 N 个字符对应 DN：D0 上升沿且 D3 为高；D3 在 5000 处变高，D0 在 5000 也有上升沿
        self.assertEqual(lq.search(cap, "RXX1", -1)["sample"], 5000)
        self.assertEqual(lq.search(cap, "RXX1", 5000, "next")["sample"], 5100)
        self.assertEqual(lq.search(cap, "RXX1", 5150, "prev")["sample"], 5100)
        self.assertEqual(lq.search(cap, "XXXR", -1)["sample"], 5000)
        self.assertEqual(lq.search(cap, "1XX1", 6015)["sample"], 6016)   # 只有电平条件
        self.assertEqual(lq.search(cap, "0XX0", 9999, "prev")["sample"], 4999)
        self.assertEqual(lq.search(cap, "1XX1", 6031)["sample"], 6100)   # 跳过低电平段
        self.assertFalse(lq.search(cap, "XXXF", -1)["found"])
        self.assertEqual(lq.search(cap, "CXXX", 95)["sample"], 100)
        for bad in ("", "XXXX", "Q", "XXXXXXXX1"):
            with self.assertRaises(InstrumentError):
                lq.search(cap, bad, 0)

    def test_search_speed(self):
        # 200 万个边沿上搜索一个不存在的组合
        n = 4_000_000
        tr = list(range(1, n, 2))
        cap = lg.Capture(100e6, n, ["A", "B"], [0, 0], [tr, [n - 10]], "", None, [0, 1])
        t = time.monotonic()
        r = lq.search(cap, "R1", -1)
        self.assertEqual(r["sample"], 3999993)       # B 在 3999990 变高后 A 的第一个上升沿（奇数位边沿中 ≡1 mod 4）
        self.assertLess(time.monotonic() - t, 3.0)


class FileTests(unittest.TestCase):
    def assertSameCap(self, a, b, samples=None):
        self.assertEqual(b.samplerate, a.samplerate)
        self.assertEqual(b.indices, a.indices)
        self.assertEqual(b.names, a.names)
        n = samples or a.samples
        for c in range(a.nch):
            self.assertEqual(b.init[c], a.init[c])
            self.assertEqual([t for t in b.trans[c] if t < n], [t for t in a.trans[c] if t < n])

    def test_bits_roundtrip(self):
        init, edges = 1, [3, 8, 9, 63, 64, 65, 200, 1000]
        blk = lf.edges_to_block(init, edges, 1024, 0, 1024)
        self.assertEqual(lf.bits_to_edges([blk], 1024), (init, edges))
        # 跨块
        b1 = lf.edges_to_block(init, edges, 1024, 0, 512)
        b2 = lf.edges_to_block(init, edges, 1024, 512, 1024)
        self.assertEqual(lf.bits_to_edges([b1, b2], 1024), (init, edges))

    def test_dsl_roundtrip(self):
        cap = make_cap()
        data = lf.write_dsl(cap, [{"id": "1:uart"}])
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        self.assertTrue({"header", "decoders", "session", "L-0/0", "L-3/0", "L-5/0"} <= names)
        hdr = z.read("header").decode()
        self.assertIn("version = 3", hdr)
        self.assertIn("samplerate = 10 MHz", hdr)
        self.assertIn("total samples = 10048", hdr)      # 补齐到 64 的倍数
        self.assertIn("probe3 = SIG", hdr)
        self.assertEqual(len(z.read("L-0/0")), 10048 // 8)
        self.assertEqual(json.loads(z.read("session"))["Version"], 3)
        back = lf.read_dsl(data, "x.dsl")
        self.assertSameCap(cap, back, cap.samples)
        self.assertEqual(back.trigger_pos, 2500)
        self.assertTrue(lf.is_dsl("x.dsl", data))
        self.assertTrue(lf.is_dsl("noext", data))

    def test_dsl_multiblock(self):
        n = lf.DSL_BLOCK_SAMPLES + 4096
        cap = lg.Capture(100e6, n, ["A"], [0], [[10, lf.DSL_BLOCK_SAMPLES - 1, lf.DSL_BLOCK_SAMPLES + 5]], "", None, [0])
        data = lf.write_dsl(cap)
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIn("L-0/1", z.namelist())
        self.assertIn("total blocks = 2", z.read("header").decode())
        self.assertSameCap(cap, lf.read_dsl(data))

    def test_read_dsview_style_header(self):
        # DSView 的 header：带前导空格的键、小数采样率、数字通道名
        cap = make_cap()
        data = lf.write_dsl(cap)
        z = zipfile.ZipFile(io.BytesIO(data))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as w:
            for nm in z.namelist():
                content = z.read(nm)
                if nm == "header":
                    content = content.decode().replace("probe0 = CLK", "probe0 = 0\n trigger0 = X") \
                        .replace("10 MHz", "10.000000 MHz").encode()
                w.writestr(nm, content)
        back = lf.read_dsl(buf.getvalue())
        self.assertEqual(back.names[0], "D0")
        self.assertEqual(back.samplerate, 10e6)

    def test_sr_roundtrip(self):
        cap = make_cap()
        back = lg.parse_sr(lf.write_sr(cap), "x.sr")
        self.assertEqual(back.samples, cap.samples)
        self.assertEqual(back.names, cap.names)
        for c in range(cap.nch):
            self.assertEqual(back.init[c], cap.init[c])
            self.assertEqual(back.trans[c], cap.trans[c])

    def test_vcd_and_gnuplot(self):
        cap = make_cap()
        text = "".join(lf.iter_vcd(cap))
        self.assertIn("$timescale 100 ns $end", text)      # 10 MHz：一个时间单位 = 一个采样点
        self.assertIn("#30\n", text)
        back = lg.parse_vcd(text, "x.vcd")
        self.assertEqual(back.nch, cap.nch)
        # 再导入时采样率由时间戳推算，比较边沿的实际时间
        for k in range(4):
            self.assertAlmostEqual(back.trans[0][k] / back.samplerate, cap.trans[0][k] / cap.samplerate, places=9)
        self.assertEqual(lf._timescale(400e6), ("1 ps", 2500))
        self.assertEqual(lf._timescale(1e9), ("1 ns", 1))
        gp = "".join(lf.iter_gnuplot(cap))
        self.assertIn("第 2 列：CLK（D0）", gp)
        self.assertGreater(gp.count("\n"), 40)

    def test_import_hook(self):
        lf.install_import_hook()
        cap = make_cap()
        back = lg.parse_file("abc.dsl", lf.write_dsl(cap))
        self.assertEqual(back.names, cap.names)
        # .sr 仍走原来的解析
        self.assertEqual(lg.parse_file("abc.sr", lf.write_sr(cap)).samples, cap.samples)

    def test_rate_string(self):
        self.assertEqual(lf.rate_string(400e6), "400 MHz")
        self.assertEqual(lf.rate_string(1e9), "1 GHz")
        self.assertEqual(lf.rate_string(12.5e6), "12500 kHz")
        self.assertEqual(lf.rate_string(1234567), "1234567 Hz")
        self.assertEqual(lf.parse_rate("12.500000 MHz"), 12.5e6)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from flask import Flask
        import api_center
        import api_logic
        import api_logic_query
        from center import DeviceCenter
        cls._tmp = tempfile.TemporaryDirectory()
        cls.center = DeviceCenter(Path(cls._tmp.name), None, lab_sim=True)
        api_center.set_center(cls.center)
        app = Flask(__name__)
        app.register_blueprint(api_center.bp)
        app.register_blueprint(api_logic.bp)
        app.register_blueprint(api_logic_query.bp)
        cls.client = app.test_client()
        cls.center.connect("logic")
        r = cls.client.post("/api/logic/capture", json={"samplerate": 10e6, "samples": 100000})
        assert r.status_code == 200, r.get_json()

    @classmethod
    def tearDownClass(cls):
        cls.center.stop()
        cls._tmp.cleanup()

    def test_pulse_edges_search(self):
        self.client.post("/api/logic/capture", json={"samplerate": 10e6, "samples": 100000})
        p = self.client.get("/api/logic/pulse?ch=7&sample=50000").get_json()["pulse"]   # D7 1 kHz
        self.assertAlmostEqual(p["freq"], 1000, delta=5)
        self.assertAlmostEqual(p["duty"], 50, delta=1)
        e = self.client.get("/api/logic/edges?start=0&end=100000").get_json()
        self.assertGreaterEqual(e["channels"]["7"]["edges"], 19)
        s = self.client.get("/api/logic/search?pattern=XXXXXXXR&from=0").get_json()
        self.assertTrue(s["found"])
        self.assertEqual(self.client.get("/api/logic/pulse?ch=7").status_code, 400)
        self.assertEqual(self.client.get("/api/logic/search?pattern=Z").status_code, 400)

    def test_export_import(self):
        for fmt in ("csv", "vcd", "gnuplot", "sr", "dsl"):
            r = self.client.get(f"/api/logic/export?format={fmt}&start=1000&end=60000")
            self.assertEqual(r.status_code, 200, fmt)
            self.assertIn("attachment", r.headers["Content-Disposition"])
            data = r.get_data()
            if fmt == "dsl":
                dsl = data
            r.close()
        self.assertEqual(self.client.get("/api/logic/export?format=xls").status_code, 400)
        r = self.client.post("/api/logic/import_dsl", data={"file": (io.BytesIO(dsl), "cap.dsl")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["capture"]["samples"], 59008)     # 59000 补齐到 64 的倍数
        r = self.client.post("/api/logic/import", data={"file": (io.BytesIO(dsl), "cap.dsl")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())   # 原导入接口也能打开 .dsl

    def test_profiles(self):
        r = self.client.post("/api/logic/profile", json={"action": "save", "name": "测试配置_1",
                                                         "stacks": [[{"id": "1:uart"}]], "ui": {"zoom": 2}})
        self.assertEqual(r.status_code, 200, r.get_json())
        names = [p["name"] for p in self.client.get("/api/logic/profile").get_json()["profiles"]]
        self.assertIn("测试配置_1", names)
        self.client.post("/api/logic/settings", json={"samples": 12345})
        r = self.client.post("/api/logic/profile", json={"action": "load", "name": "测试配置_1"}).get_json()
        self.assertEqual(r["profile"]["stacks"], [[{"id": "1:uart"}]])
        self.assertEqual(r["settings"]["samples"], 100000)
        self.assertEqual(self.client.post("/api/logic/profile", json={"action": "save", "name": "../x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/logic/profile?name=不存在").status_code, 404)
        d = self.client.post("/api/logic/profile/default").get_json()
        self.assertEqual(d["settings"]["samples"], 200000)
        self.assertEqual(len(d["settings"]["channels"]), 16)
        self.client.post("/api/logic/profile", json={"action": "delete", "name": "测试配置_1"})

    def test_decoders_zh(self):
        d = self.client.get("/api/logic/decoders_zh").get_json()["decoders"]
        self.assertEqual(d["1:uart"]["options"]["baudrate"], "波特率")
        self.assertEqual(d["1:i2c"]["channels"]["scl"], "串行时钟线")


if __name__ == "__main__":
    unittest.main()
