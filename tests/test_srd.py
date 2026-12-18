"""协议解码引擎：sigrokdecode 运行时语义与 DSView 解码器（合成信号往返测试）。"""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import srd_signals as S  # noqa: E402
from instruments.srd import engine, loader  # noqa: E402
from instruments.srd import sigrokdecode as srd  # noqa: E402

AVAILABLE = engine.available()[0]


def run(w, stack, **kw):
    return engine.run(w.sr, w.samples, w.channels(), stack, **kw)


def texts(res, row, decoder=None):
    return [a["texts"][0] for a in res["annotations"]
            if a["row"] == row and (decoder is None or a["decoder"] == decoder)]


@unittest.skipUnless(AVAILABLE, "没有找到 DSView 解码器目录（third_party/DSView）")
class LoaderTests(unittest.TestCase):
    def test_all_decoders_load(self):
        reg = loader.load()
        self.assertGreaterEqual(len(reg), 140, loader.failed())
        self.assertEqual(loader.failed(), {})
        m = engine.get_decoder("1:uart")
        self.assertEqual([c["id"] for c in m["channels"]], ["rxtx"])
        self.assertIn("uart", m["outputs"])
        self.assertTrue(any(r[0] == "data" for r in m["annotation_rows"]))
        self.assertIsNone(engine.get_decoder("nope"))

    def test_stack_validation(self):
        w = S.uart(b"A")
        with self.assertRaises(ValueError):
            run(w, [{"id": "eeprom24xx"}])                                  # 不能直接解码逻辑信号
        with self.assertRaises(ValueError):
            run(w, [{"id": "1:uart", "channels": {}}])                       # 缺少必需通道
        with self.assertRaises(ValueError):
            run(w, [{"id": "1:uart", "channels": {"rxtx": 0}}, {"id": "eeprom24xx"}])   # 输入输出不匹配
        with self.assertRaises(ValueError):
            run(w, [{"id": "1:uart", "channels": {"rxtx": 0}, "options": {"parity_type": "bogus"}}])


@unittest.skipUnless(AVAILABLE, "没有找到 DSView 解码器目录（third_party/DSView）")
class ProtocolTests(unittest.TestCase):
    def test_uart_formats(self):
        w = S.uart(b"Hi\r")
        r = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}}])
        self.assertEqual(r["errors"], [])
        self.assertEqual(texts(r, "data"), ["48", "69", "0D"])
        data = [a for a in r["annotations"] if a["row"] == "data"]
        self.assertEqual([a["value"] for a in data], [0x48, 0x69, 0x0D])
        for key in ("start", "end", "decoder", "decoder_index", "row", "row_desc", "ann", "ann_id", "texts"):
            self.assertIn(key, data[0])
        r = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}, "options": {"format": "ascii"}}])
        self.assertEqual(texts(r, "data"), ["H", "i", "[0D]"])
        r = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}, "options": {"format": "bin"}}])
        self.assertEqual(texts(r, "data")[0], "01001000")
        # 没有 format 选项的解码器使用全局 num_format
        r = run(S.spi(b"\x41", b"\x00"), [{"id": "1:spi", "channels": {"clk": 0, "mosi": 1, "miso": 2, "cs": 3}}],
                num_format="dec")
        self.assertEqual(texts(r, "mosi-data"), ["65"])

    def test_i2c_with_eeprom_stack(self):
        w = S.i2c([(0x50, 0, [0x00, 0x10, 0xAB, 0xCD]), (0x50, 1, [0x12, 0x34])])
        r = run(w, [{"id": "1:i2c", "channels": {"scl": 0, "sda": 1}}, {"id": "eeprom24xx"}])
        self.assertEqual(r["errors"], [])
        ad = texts(r, "addr-data", "1:i2c")
        self.assertIn("Data write: AB", ad)
        self.assertIn("Data read: 34", ad)
        self.assertEqual(ad.count("Start"), 2)
        self.assertTrue(any(t.startswith("Page write (addr=00, 3 bytes): 10 AB CD") for t in texts(r, "ops", "eeprom24xx")))

    def test_spi(self):
        w = S.spi(b"\x9f\x00\x00", b"\xff\xef\x40")
        r = run(w, [{"id": "1:spi", "channels": {"clk": 0, "mosi": 1, "miso": 2, "cs": 3}}])
        self.assertEqual(texts(r, "mosi-data"), ["9F", "00", "00"])
        self.assertEqual(texts(r, "miso-data"), ["FF", "EF", "40"])

    def test_can(self):
        w = S.can([(0x123, b"\x11\x22\x33"), (0x7FF, b"")])
        r = run(w, [{"id": "can", "channels": {"can_rx": 0}, "options": {"bitrate": 500000}}])
        f = texts(r, "fields")
        self.assertIn("Identifier: 291 (0x123)", f)
        self.assertIn("Data byte 2: 0x33", f)
        self.assertIn("Identifier: 2047 (0x7ff)", f)
        self.assertIn("ACK slot: ACK", f)
        self.assertFalse(any("CRC" in t and "error" in t.lower() for t in f))

    def test_onewire_stack(self):
        # DSView 改过 onewire_link：低电平宽度大于阈值判为 1，这里按其语义生成反相字节
        payload = b"\x28\xAA\x01\x02\x03\x04\x05\x99"
        w = S.onewire(0x33, bytes(~b & 0xFF for b in payload))
        r = run(w, [{"id": "onewire_link", "channels": {"owr": 0}, "options": {"min height level pulse time": 15.0}},
                    {"id": "onewire_network"}])
        t = texts(r, "text", "onewire_network")
        self.assertEqual(t[0], "Reset/presence: true")
        self.assertEqual(t[1], "ROM command: 0xcc 'Skip ROM'")
        self.assertEqual(t[2:4], ["Data: 0x28", "Data: 0xaa"])

    def test_ir_nec(self):
        r = run(S.nec(0x04, 0x08), [{"id": "ir_nec", "channels": {"ir": 0}}])
        f = texts(r, "fields")
        self.assertIn("Address: 0x04", f)
        self.assertIn("Command: 0x08", f)
        self.assertIn("Command#: 0xF7", f)

    def test_pwm(self):
        r = run(S.pwm(freq=1000, duty=0.3), [{"id": "pwm", "channels": {"data": 0}}])
        duty = texts(r, "duty-cycle")
        self.assertGreater(len(duty), 5)
        self.assertTrue(all(abs(float(t.rstrip("%")) - 30) < 0.5 for t in duty))

    def test_ws281x_uses_end(self):
        # 最后一个 LED 的最后一位只能在数据结束时由 end() 输出
        r = run(S.ws2812([(255, 0, 0), (0, 128, 255)]), [{"id": "rgb_led_ws281x", "channels": {"din": 0}}])
        rgb = texts(r, "rgb")
        self.assertIn("GRB#00ff00", rgb)
        self.assertEqual(rgb[-1], "GRB#8000ff")

    def test_i2s(self):
        r = run(S.i2s([(0x1234, 0x5678), (0x0F0F, 0x7FFF)]),
                [{"id": "i2s", "channels": {"sck": 0, "ws": 1, "sd": 2},
                  "options": {"ws_polarity": "left-low", "bit_shift": "right-shifted by one"}}])
        self.assertEqual(texts(r, "left"), ["Left channel: 00001234", "Left channel: 00000f0f"])
        self.assertEqual(texts(r, "right")[:2], ["Right channel: 00005678", "Right channel: 00007fff"])

    def test_window_and_caps(self):
        w = S.uart(bytes(range(32, 96)))
        full = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}}])
        n = len(texts(full, "data"))
        self.assertEqual(n, 64)
        mid = w.samples // 2
        part = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}}], start=mid)
        self.assertLess(len(texts(part, "data")), n)
        capped = run(w, [{"id": "1:uart", "channels": {"rxtx": 0}}], max_annotations=50)
        self.assertTrue(capped["truncated"])
        self.assertEqual(len(capped["annotations"]), 50)


class RuntimeSemanticsTests(unittest.TestCase):
    """不依赖 DSView 解码器：用自定义解码器验证 wait()/matched/skip 语义。"""

    def _run(self, cls, signals, n, samplerate=1e6):
        entry = {"cls": cls, "meta": loader._meta(cls, "test")}
        reg = loader.load()
        reg["_test"] = entry
        try:
            return engine.run(samplerate, n, signals, [{"id": "_test", "channels": {"a": 0, "b": 1}}])
        finally:
            reg.pop("_test", None)

    def _decoder(self, body):
        class D(srd.Decoder):
            api_version = 3
            id = "_test"
            name = "T"
            longname = "Test"
            inputs = ["logic"]
            outputs = []
            channels = ({"id": "a", "name": "A", "desc": ""},)
            optional_channels = ({"id": "b", "name": "B", "desc": ""}, {"id": "c", "name": "C", "desc": ""})
            annotations = (("n", "Note"),)
            options = ()

            def start(self):
                self.out = self.register(srd.OUTPUT_ANN)
                self.log = []

            def decode(self):
                body(self)
        return D

    def test_wait_semantics(self):
        seen = []

        def body(d):
            seen.append(("first", d.wait(), d.samplenum))          # 无条件：采样 0
            seen.append(("next", d.wait(), d.samplenum))           # 下一个采样
            seen.append(("r", d.wait({0: "r"}), d.samplenum))
            seen.append(("f-or-hb", d.wait([{0: "f"}, {1: "h"}]), d.samplenum, d.matched))
            seen.append(("skip", d.wait({"skip": 5}), d.samplenum))
            seen.append(("l+e", d.wait({0: "l", 1: "e"}), d.samplenum))
            d.put(0, 1, d.out, [0, ["done"]])
            d.wait({1: "f"})                                        # B 之后没有下降沿 → 结束
            seen.append("unreachable")

        a = (0, [10, 20, 40])        # 0..9 低，10..19 高，20..39 低，40.. 高
        b = (0, [15, 30, 35])        # 15..29 高，30..34 低，35.. 高
        res = self._run(self._decoder(body), {0: a, 1: b}, 45)
        self.assertEqual(res["errors"], [])
        self.assertEqual(seen[0], ("first", (0, 0, 0xFF), 0))
        self.assertEqual(seen[1], ("next", (0, 0, 0xFF), 1))
        self.assertEqual(seen[2], ("r", (1, 0, 0xFF), 10))
        self.assertEqual(seen[3], ("f-or-hb", (1, 1, 0xFF), 15, 0b10))
        self.assertEqual(seen[4], ("skip", (0, 1, 0xFF), 20))
        self.assertEqual(seen[5], ("l+e", (0, 0, 0xFF), 30))
        self.assertNotIn("unreachable", seen)
        self.assertEqual(res["annotations"][0]["texts"], ["done"])

    def test_has_channel_and_errors(self):
        flags = []

        def body(d):
            flags.append((d.has_channel(0), d.has_channel(1), d.has_channel(2)))
            raise RuntimeError("boom")

        res = self._run(self._decoder(body), {0: (0, []), 1: (1, [])}, 10)
        self.assertEqual(flags, [(True, True, False)])
        self.assertTrue(res["errors"] and "boom" in res["errors"][0])

    def test_timeout(self):
        def body(d):
            while True:
                d.wait({0: "l"})        # 每次前进一个采样，永不结束前会触发超时检查
                d.wait()

        entry = {"cls": self._decoder(body), "meta": None}
        entry["meta"] = loader._meta(entry["cls"], "t")
        reg = loader.load()
        reg["_test"] = entry
        try:
            res = engine.run(1e6, 10 ** 9, {0: (0, []), 1: (0, [])}, [{"id": "_test", "channels": {"a": 0}}],
                             timeout_s=0.3)
        finally:
            reg.pop("_test", None)
        self.assertTrue(any("超时" in e for e in res["errors"]), res["errors"])


if __name__ == "__main__":
    unittest.main()
