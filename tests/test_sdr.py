"""NanoSDR：iiod 协议客户端、信号处理、驱动（模拟器）、发射、矢量网络分析、HTTP 接口、网页终端。"""

import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from instruments import sdrdsp  # noqa: E402
from instruments.base import InstrumentError  # noqa: E402
from instruments.iiod import IIODClient, IIODError, parse_context  # noqa: E402
from instruments.plutosdr import IIODSource, IIODTxBuffer, NanoSDR, analyze_loopback  # noqa: E402
from instruments.sdrsim import XML, dut_gamma, dut_s21  # noqa: E402
from instruments import vna as vnamod  # noqa: E402
from instruments.termsession import TermManager, TermSession  # noqa: E402


class FakeIIOD(threading.Thread):
    """按固件 v0.39 实测行为应答的最小 iiod 服务器。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.attrs = {"ad9361-phy OUTPUT altvoltage0 frequency": "2400000000",
                      "ad9361-phy INPUT voltage0 sampling_frequency": "2400000"}
        self.log = []
        self.counter = 0

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        f = c.makefile("rb")
        while True:
            ln = f.readline()
            if not ln:
                return
            cmd = ln.decode().strip()
            self.log.append(cmd)
            p = cmd.split()
            if p[0] == "VERSION":
                c.sendall(b"0.26.fake    \n")
            elif p[0] == "PRINT":
                x = XML.encode()
                c.sendall(f"{len(x)}\n".encode() + x + b"\n")
            elif p[0] == "READ":
                v = self.attrs.get(" ".join(p[1:]))
                if v is None:
                    c.sendall(b"-2\n")
                else:
                    c.sendall(f"{len(v) + 1}\n".encode() + v.encode() + b"\x00\n")
            elif p[0] == "WRITE":
                n = int(p[-1])
                val = f.read(n).decode()
                key = " ".join(p[1:-1])
                if "bad" in key:
                    c.sendall(b"-22\n")
                else:
                    self.attrs[key] = val
                    c.sendall(f"{n}\n".encode())
            elif p[0] in ("TIMEOUT", "OPEN", "CLOSE", "SET"):
                c.sendall(b"0\n")
            elif p[0] == "WRITEBUF":                   # libiio 0.2x：先回 0，收完数据再回字节数
                n = int(p[2])
                c.sendall(b"0\n")
                self.written = f.read(n)
                c.sendall(f"{len(self.written)}\n".encode())
            elif p[0] == "READBUF":
                want = int(p[2])
                half = want // 2                       # 分两块发送，只有第一块带掩码行
                for k, size in enumerate((half, want - half)):
                    vals = np.arange(self.counter, self.counter + size // 2, dtype=np.int16)
                    self.counter += size // 2
                    c.sendall(f"{size}\n".encode() + (b"00000003\n" if k == 0 else b"") + vals.tobytes())


class IIODTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = FakeIIOD()
        cls.srv.start()

    def test_protocol(self):
        c = IIODClient("127.0.0.1", self.srv.port).connect()
        self.assertEqual(c.version(), "0.26.fake")
        ctx = parse_context(c.xml())
        self.assertIn("cf-ad9361-lpc", ctx["devices"])
        self.assertEqual(ctx["attrs"]["ad9361-phy,model"], "ad9363a")
        rx = ctx["devices"]["cf-ad9361-lpc"]["channels"]
        self.assertEqual([ch["format"] for ch in rx], ["le:S12/16>>0"] * 4)          # 模拟器为 2R2T
        self.assertEqual(c.read_attr("ad9361-phy", "frequency", "altvoltage0", True), "2400000000")
        c.write_attr("ad9361-phy", "frequency", 433920000, "altvoltage0", True)
        self.assertEqual(c.read_attr("ad9361-phy", "frequency", "altvoltage0", True), "433920000")
        with self.assertRaises(IIODError):
            c.read_attr("ad9361-phy", "nothing", "voltage0")
        with self.assertRaises(IIODError) as cm:
            c.write_attr("ad9361-phy", "bad", 1)
        self.assertIn("Invalid argument", str(cm.exception))
        c.set_timeout(1000)
        c.open_buffer("cf-ad9361-lpc", 4096, 0x3)
        self.assertIn("OPEN cf-ad9361-lpc 4096 00000003", self.srv.log)
        d1 = np.frombuffer(c.read_buffer("cf-ad9361-lpc", 4096 * 4), dtype="<i2")
        d2 = np.frombuffer(c.read_buffer("cf-ad9361-lpc", 4096 * 4), dtype="<i2")
        self.assertEqual(len(d1), 8192)
        self.assertTrue(np.array_equal(np.diff(np.concatenate([d1, d2]).astype(int)), np.ones(16383)))
        c.close_buffer("cf-ad9361-lpc")
        self.assertEqual(c.set_buffers_count("cf-ad9361-lpc", 2), 0)
        c.open_buffer("cf-ad9361-dds-core-lpc", 4, 0x3, cyclic=True)
        self.assertIn("OPEN cf-ad9361-dds-core-lpc 4 00000003 CYCLIC", self.srv.log)
        data = np.arange(8, dtype="<i2").tobytes()
        self.assertEqual(c.write_buffer("cf-ad9361-dds-core-lpc", data), 16)
        self.assertEqual(self.srv.written, data)
        self.assertEqual(c.version(), "0.26.fake")                                 # 应答已读完，连接不错位
        c.close()


class BufferCloseTests(unittest.TestCase):
    def test_receive_and_transmit_close_their_own_device(self):
        for cls, device, args in (
            (IIODSource, "cf-ad9361-lpc", (2.4e6,)),
            (IIODTxBuffer, "cf-ad9361-dds-core-lpc", (b"\0" * 16, 4, 3)),
        ):
            for fails in (False, True):
                with self.subTest(source=cls.__name__, close_fails=fails):
                    client = Mock()
                    with patch("instruments.plutosdr.IIODClient") as factory:
                        factory.return_value.connect.return_value = client
                        source = cls("localhost", 30431, *args)
                    if fails:
                        client.close_buffer.side_effect = IIODError("close failed", "io_error")
                        with self.assertRaises(IIODError):
                            source.close()
                    else:
                        source.close()
                    client.close_buffer.assert_called_once_with(device)
                    client.close.assert_called_once_with()


class DspTests(unittest.TestCase):
    def test_decimator_matches_reference_across_blocks(self):
        rng = np.random.default_rng(1)
        x = (rng.standard_normal(10007) + 1j * rng.standard_normal(10007)).astype(np.complex64)
        h = sdrdsp.lowpass(41, 0.08, 1.0)
        ref = np.convolve(x, h)[:len(x)][::5]
        dec = sdrdsp.FirDecimator(h, 5)
        out = np.concatenate([dec(x[i:i + 777]) for i in range(0, len(x), 777)])
        self.assertTrue(np.allclose(out, ref[:len(out)], atol=1e-4))
        self.assertGreaterEqual(len(out), len(ref) - 1)

    def test_spectrum_full_scale(self):
        n = 4096
        x = np.exp(2j * np.pi * 256 / n * np.arange(8 * n)).astype(np.complex64)
        s = sdrdsp.spectrum_db(x, n, 4)
        self.assertEqual(int(np.argmax(s)), n // 2 + 256)
        self.assertAlmostEqual(float(s.max()), 0.0, delta=0.1)

    def _tone(self, audio, rate):
        seg = audio[len(audio) // 2:]
        f = np.fft.rfftfreq(len(seg), 1 / rate)
        return float(f[np.argmax(np.abs(np.fft.rfft(seg * np.hanning(len(seg))))[3:]) + 3])

    def test_demodulators(self):
        fs, n = 2.4e6, 2.4e6 * 0.4
        t = np.arange(int(n)) / fs
        off = 300e3
        sigs = {
            "nfm": np.exp(1j * (2 * np.pi * off * t + 3e3 / 1000 * np.sin(2 * np.pi * 1000 * t))),
            "wfm": np.exp(1j * (2 * np.pi * off * t + 50e3 / 2000 * np.sin(2 * np.pi * 2000 * t))),
            "am": (1 + 0.5 * np.sin(2 * np.pi * 700 * t)) * np.exp(2j * np.pi * off * t),
            "usb": np.exp(2j * np.pi * (off + 1500) * t),
            "lsb": np.exp(2j * np.pi * (off - 1200) * t),
            "cw": np.exp(2j * np.pi * off * t),
        }
        expect = {"nfm": 1000, "wfm": 2000, "am": 700, "usb": 1500, "lsb": 1200, "cw": sdrdsp.CW_PITCH}
        for mode, sig in sigs.items():
            x = (0.1 * sig).astype(np.complex64)
            dm = sdrdsp.Demodulator(fs, mode, off)
            parts = [dm.process(x[i:i + 60000])[0] for i in range(0, len(x), 60000)]
            a = np.concatenate(parts)
            self.assertAlmostEqual(dm.audio_rate, 48000, delta=1)
            self.assertAlmostEqual(self._tone(a, dm.audio_rate), expect[mode], delta=15, msg=mode)
            self.assertGreater(np.abs(a).max(), 0.2, mode)
        # 自定义带宽：超出旧固定范围的宽信道仍按设置生效，音频率保持在浏览器可播放范围
        for mode, bw in (("nfm", 150e3), ("am", 100e3), ("wfm", 400e3), ("usb", 10e3), ("nfm", 2e6)):
            dm = sdrdsp.Demodulator(fs, mode, off, bw)
            self.assertAlmostEqual(dm.bw, min(bw, 0.8 * fs), msg=mode)
            self.assertLessEqual(dm.audio_rate, sdrdsp.AUDIO_MAX_RATE)
            a = np.concatenate([dm.process((0.1 * sigs[mode][i:i + 60000]).astype(np.complex64))[0]
                                for i in range(0, 240000, 60000)])
            self.assertAlmostEqual(self._tone(a, dm.audio_rate), expect[mode], delta=20, msg=(mode, bw))
        # 宽带 FM 信号用 150 kHz 窄带 FM 带宽也能收到（信道不再被限制在 25 kHz）
        wide = np.exp(1j * (2 * np.pi * off * t + 40e3 / 1000 * np.sin(2 * np.pi * 1000 * t)))
        dm = sdrdsp.Demodulator(fs, "nfm", off, 150e3)
        a = np.concatenate([dm.process((0.1 * wide[i:i + 60000]).astype(np.complex64))[0] for i in range(0, 240000, 60000)])
        self.assertAlmostEqual(self._tone(a, dm.audio_rate), 1000, delta=20)
        # 静噪：电平低于门限时输出静音
        dm = sdrdsp.Demodulator(fs, "nfm", off, squelch=-10)
        a, level = dm.process((0.01 * sigs["nfm"][:60000]).astype(np.complex64))
        self.assertLess(level, -10)
        self.assertEqual(float(np.abs(a).max()), 0.0)

    def test_loopback_analysis(self):
        fs, f = 30.72e6, 1e6
        t = np.arange(16384) / fs
        x = (0.2 * np.exp(2j * np.pi * f * t)).astype(np.complex64)
        r = analyze_loopback(x, fs, f)
        self.assertTrue(r["ok"], r["verdict"])
        self.assertAlmostEqual(abs(r["phase_deg"]), 90, delta=2)
        noise = (np.random.default_rng(0).standard_normal(16384) * 0.01).astype(np.complex64)
        self.assertFalse(analyze_loopback(noise, fs, f)["ok"])


class DualWatchTests(unittest.TestCase):
    """双频守候状态机：假时钟 + 合成信号（A 无信号 / B 有信号等）。"""

    def setUp(self):
        self.t = 0.0
        self.tuned = []
        self.fs = 2.4e6
        n = 24000                                                       # 每块 10 ms
        t = np.arange(n) / self.fs
        self.sig = (0.1 * np.exp(1j * (2 * np.pi * -200e3 * t + 3 * np.sin(2 * np.pi * 1000 * t)))).astype(np.complex64)
        self.noise = (np.random.default_rng(0).standard_normal(n) * 1e-4 + 0j).astype(np.complex64)

    def make(self, **kw):
        cfg = {"ch": [{"freq": 145e6, "mode": "nfm", "bw": None, "squelch": -50},
                      {"freq": 433e6, "mode": "nfm", "bw": None, "squelch": -50}],
               "dwell": 0.05, "hang": 0.1, **kw}
        return sdrdsp.DualWatch(cfg, self.tuned.append, 2, clock=lambda: self.t)

    def run_blocks(self, w, active, n):
        out = []
        for _ in range(n):
            x = self.sig if active[w.cur] else self.noise
            a, _ = w.step(x, self.fs)
            out.append((w.cur, a is not None and float(np.abs(a).max()) > 0))
            self.t += 0.01
        return out

    def test_switches_to_active_and_holds(self):
        w = self.make()
        self.assertEqual(self.tuned, [145.2e6])                         # 本振 = 频率 + 200 kHz
        out = self.run_blocks(w, [False, True], 40)
        self.assertEqual(w.cur, 1)
        self.assertEqual(w.state, "hold")
        self.assertEqual(self.tuned[1], 433.2e6)
        self.assertTrue(any(snd for c, snd in out if c == 1))
        self.assertFalse(any(snd for c, snd in out if c == 0))         # 无信号的那路不出声
        sw = w.switches
        self.run_blocks(w, [False, True], 30)
        self.assertEqual(w.switches, sw)                                # 有信号一直守着
        self.run_blocks(w, [False, False], 30)                          # 信号消失：hang 后继续轮换
        self.assertGreater(w.switches, sw)
        self.assertEqual(w.state, "scan")

    def test_priority_peek(self):
        w = self.make(priority=0, prio_interval=0.2, peek=0.03, hang=1.0)
        self.run_blocks(w, [False, True], 30)
        self.assertEqual(w.cur, 1)
        before = len(self.tuned)
        self.run_blocks(w, [False, True], 40)                           # 守在 B，定期回看 A 又回来
        self.assertGreater(len(self.tuned), before + 2)
        self.assertEqual(w.cur, 1)
        self.run_blocks(w, [True, True], 60)                            # A 有信号：回看时抢到 A
        self.assertEqual(w.cur, 0)
        self.assertEqual(w.state, "hold")
        self.assertGreaterEqual(w.hits[0], 1)


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.d = NanoSDR(conn={"type": "sim"})
        self.d.connect()

    def tearDown(self):
        self.d.disconnect()

    def test_settings_and_validation(self):
        d = self.d
        self.assertEqual(d.state, "online")
        self.assertIn("AD9363A", d.idn)
        rf = d.apply({"rx_lo": 433.92e6, "fs": 3e6, "rx_bw": 2.5e6, "gain": 40})
        self.assertEqual(rf["rx_lo"], 433.92e6)
        self.assertEqual(rf["fs"], 3e6)
        self.assertEqual(rf["gain_mode"], "manual")
        self.assertEqual(rf["gain"], 40)
        for bad in ({"rx_lo": 100e6}, {"fs": 1e6}, {"gain": 99}, {"rf_port": "X"}, {"gain_mode": "auto"}, {}):
            with self.assertRaises(InstrumentError, msg=bad):
                d.apply(bad)
        s = d.sensors()
        self.assertGreater(s["phy_temp"], 0)
        self.assertAlmostEqual(s["vccint"], 1.0, delta=0.05)

    def test_dds_and_loopback(self):
        d = self.d
        with self.assertRaises(InstrumentError) as cm:
            d.set_dds({"on": True, "freq": 1e6, "scale_db": -30})       # 未允许发射
        self.assertEqual(cm.exception.code, "tx_disabled")
        with self.assertRaises(InstrumentError):
            d.loopback_test()
        d.set_tx_enable(True)
        rf = d.set_dds({"on": True, "freq": 1e6, "scale_db": -30})
        self.assertTrue(rf["dds"]["on"])
        self.assertAlmostEqual(rf["dds"]["scale_db"], -30, delta=0.1)
        self.assertEqual(d.set_dds({"on": True, "freq": 1e6, "scale_db": 0})["dds"]["scale_db"], 0.0)  # 允许满幅
        rf = d.set_dds({"on": True, "freq": 0.3e6, "freq2": 0.4e6, "scale_db": -6.5, "scale2_db": -6.5})
        self.assertEqual((rf["dds"]["freq"], rf["dds"]["freq2"]), (0.3e6, 0.4e6))
        with self.assertRaises(InstrumentError):
            d.set_dds({"on": True, "freq": 0.3e6, "freq2": 0.4e6, "scale_db": -3, "scale2_db": -3})  # 合计超满幅
        d.set_dds({"on": False})
        self.assertFalse(d.rf["dds"]["on"])
        d.apply({"rx_lo": 915e6, "fs": 2.4e6})
        r = d.loopback_test()
        self.assertTrue(r["ok"], r["verdict"])
        self.assertEqual(d.rf["rx_lo"], 915e6)              # 测试后恢复原参数
        self.assertEqual(d.rf["fs"], 2.4e6)
        self.assertFalse(d.rf["dds"]["on"])

    def test_generator_rf_frequency_and_stop(self):
        dev = self.d
        request = {"kind": "cw", "rf_hz": 900e6, "tx_atten": 20, "scale_db": -16}
        with self.assertRaisesRegex(InstrumentError, "发射"):
            dev.generate_tx(request)
        dev.set_tx_enable(True)
        fs = 2.4e6
        for carrier in (900e6, 325e6, 3800e6):
            rx = carrier - fs/16 if carrier > 325e6 else carrier + fs/16
            dev.apply({"rx_lo": rx, "fs": fs})
            rf = dev.generate_tx({**request, "rf_hz": carrier})
            self.assertEqual(rf["tx_lo"] + rf["dds"]["freq"], carrier)
            self.assertEqual(rf["rx_lo"], rx)
            x = dev.capture(8192)
            peak = np.argmax(np.abs(np.fft.fft(x)))
            self.assertAlmostEqual(np.fft.fftfreq(len(x), 1/fs)[peak], carrier-rx)
        with self.assertRaisesRegex(InstrumentError, "TX"):
            dev.get_vna().start()
        with self.assertRaisesRegex(InstrumentError, "TX"):
            dev.get_scan().start()
        self.assertFalse(dev.tx_off()["dds"]["on"])
        with self.assertRaises(InstrumentError):
            dev.generate_tx({**request, "rf_hz": 100e6})
        self.assertFalse(dev.tx_active())

    def test_generator_presets_pulses_and_custom_iq(self):
        import base64
        from instruments import arbwave
        from instruments.plutosdr import make_waveform

        fs = 2.4e6
        for key in arbwave.PRESETS:
            x = make_waveform("preset", fs, {"preset": key, "freq": 10e3})
            self.assertEqual(x.size, 240)
            self.assertTrue(np.isfinite(x).all() and not x.imag.any(), key)
            self.assertAlmostEqual(float(np.abs(x).max()), 1, places=5, msg=key)
        dev = self.d
        dev.set_tx_enable(True)
        dev.apply({"rx_lo": 900e6, "tx_lo": 900e6, "fs": fs, "tx_atten": 20})
        pul = dev.generate_tx({"kind": "pulse", "freq": 10e3, "duty": 25, "scale_db": -15})["txbuf"]
        self.assertEqual((pul["repeat_hz"], pul["duty_pct"]), (10000, 25))
        samples = dev.sim.tx_iq
        self.assertTrue(np.all(samples[:60].real > 0) and not samples[60:240].any())
        tri = dev.generate_tx({"kind": "preset", "preset": "triangle", "freq": 12345})["txbuf"]
        self.assertEqual(tri["source_samples"], round(fs/12345))
        # FFT on an integer number of periods sees the real triangle's first sideband.
        n = tri["source_samples"] * 20
        peak = np.argmax(abs(np.fft.fft(dev.capture(n)))[:n//2])
        self.assertEqual(peak, 20)
        data = np.array([100, -200, 50, 100, 0, 0, -200, 50], dtype="<i2")
        encoded = base64.b64encode(data.tobytes()).decode()
        stats = dev.generate_tx({"kind":"iq", "iq_b64":encoded, "scale_db":0})["txbuf"]
        self.assertEqual(stats["source_samples"], 4)
        np.testing.assert_allclose(dev.sim.tx_iq[:4], [0.5-1j,0.25+0.5j,0,-1+0.25j])
        self.assertEqual(dev.apply({"fs":3e6})["txbuf"]["period_s"], stats["samples"]/3e6)
        for bad in ({"kind":"iq","iq_b64":"x"}, {"kind":"preset","freq":1e15},
                    {"kind":"preset","preset":"missing"}, {"kind":"pulse","freq":600000,"duty":1}):
            with self.assertRaises(InstrumentError):
                dev.generate_tx(bad)
        self.assertFalse(dev.tx_active())

    def test_tx_waveforms(self):
        d = self.d
        d.set_tx_enable(True)
        d.apply({"rx_lo": 915e6, "tx_lo": 915e6, "fs": 2.4e6})
        for kind, extra in (("tone", {"freq": 300e3}), ("comb", {"bw": 1e6, "spacing": 100e3}),
                            ("noise", {"bw": 1e6}), ("chirp", {"bw": 1e6, "period": 1e-3})):
            rf = d.tx_waveform({"kind": kind, "scale_db": -6, **extra})
            self.assertEqual(rf["txbuf"]["kind"], kind)
            self.assertGreaterEqual(rf["txbuf"]["samples"], 4096)                  # 太短的波形重复到 4096 点
            self.assertFalse(rf["dds"]["on"])                                     # DMA 发射时 DDS 不输出
            self.assertTrue(d.tx_active())
        x = d.capture(16384)                                                       # 线性调频经回环进入接收
        self.assertGreater(float(np.abs(x).mean()), 0.02)
        iq = np.zeros(8192, dtype="<i2")
        iq[0::2] = 1000
        import base64
        rf = d.tx_waveform({"kind": "iq", "iq_b64": base64.b64encode(iq.tobytes()).decode(), "scale_db": -10})
        self.assertEqual(rf["txbuf"]["samples"], 4096)
        for bad in ({"kind": "xx"}, {"kind": "tone", "freq": 5e6}, {"kind": "iq", "iq_b64": "!!"},
                    {"kind": "noise", "scale_db": 3}):
            with self.assertRaises(InstrumentError, msg=bad):
                d.tx_waveform(bad)
        d.tx_waveform({"kind": "noise", "bw": 1e6})
        d.apply({"fs": 3e6})                                                       # 采样率变了自动重生成
        self.assertEqual((d.rf["txbuf"]["kind"], d.rf["txbuf"]["fs"]), ("noise", 3e6))
        d.apply({"fs": 2.4e6})
        self.assertEqual(d.rf["txbuf"]["fs"], 2.4e6)
        d.set_tx_enable(False)                                                     # 禁止发射立即停止
        self.assertFalse(d.tx_active())
        self.assertIsNone(d.rf["txbuf"])
        with self.assertRaises(InstrumentError):
            d.tx_waveform({"kind": "noise"})

    def test_vna_s21_and_s11(self):
        d = self.d
        d.data_dir = Path(tempfile.mkdtemp())
        v = d.get_vna()
        with self.assertRaises(InstrumentError):
            v.start()                                                              # 未允许发射
        d.set_tx_enable(True)
        d.apply({"rx_lo": 433.92e6, "fs": 2.4e6})
        v.set_params({"mode": "s21", "start": 500e6, "stop": 1.5e9, "points": 41, "ifbw": 3000})
        self.assertTrue(v.vector_for())
        d.sim.dut = "thru"
        v.start(cal="thru")
        v.thread.join(30)
        self.assertEqual(v.cal_status()["thru"]["state"], "ok")
        d.sim.dut = "bpf"
        v.start()
        v.thread.join(30)
        tr = v.trace()
        f = np.array(tr["f"])
        s = np.array(tr["s"]["re"]) + 1j * np.array(tr["s"]["im"])
        self.assertEqual(tr["cal_applied"], "直通响应")
        self.assertLess(float(np.abs(s - dut_s21("bpf", f)).max()), 0.01)          # 幅度和相位都对
        i = int(np.argmax(np.abs(s)))
        self.assertAlmostEqual(f[i], 1e9, delta=30e6)
        # 扫频结束恢复原来的接收参数并停止发射
        self.assertEqual((d.rf["rx_lo"], d.rf["fs"], d.rf["gain_mode"]), (433.92e6, 2.4e6, "slow_attack"))
        self.assertFalse(d.tx_active())
        # 只改点数 / 范围：插值；改增益：校准失效
        v.set_params({"points": 21, "start": 600e6, "stop": 1.4e9})
        self.assertEqual(v.cal_status()["thru"]["state"], "interp")
        v.set_params({"rx_gain": 25})
        self.assertEqual(v.cal_status()["thru"]["state"], "stale")
        self.assertIsNone(v.cal_kind())
        v.set_params({"rx_gain": 30, "points": 41, "start": 500e6, "stop": 1.5e9})
        # S11：开路 / 短路 / 负载三项校准后恢复被测件反射系数
        v.set_params({"mode": "s11"})
        for std in ("open", "short", "load"):
            d.sim.dut = std
            v.start(cal=std)
            v.thread.join(30)
        self.assertEqual(v.cal_kind(), "SOL 三项")
        for dut in ("r100", "ant"):
            d.sim.dut = dut
            v.start()
            v.thread.join(30)
            tr = v.trace()
            self.assertTrue(tr["complete"])
            self.assertTrue(tr["sim"])
            self.assertTrue(tr["vector"])
            s = np.array(tr["s"]["re"]) + 1j * np.array(tr["s"]["im"])
            self.assertLess(float(np.abs(s - dut_gamma(dut, np.array(tr["f"]))).max()), 0.01, dut)
        name, text = v.export("touchstone")
        self.assertTrue(name.endswith(".s1p"))
        self.assertIn("# Hz S RI R 50", text)
        self.assertEqual(len([ln for ln in text.splitlines() if ln and ln[0].isdigit()]), 41)
        # 校准保存在 data/sdr/vna_cal.json，新实例能读回
        self.assertTrue((d.data_dir / "sdr" / "vna_cal.json").exists())
        self.assertEqual(vnamod.VNA(d).cal_kind("s11"), "SOL 三项")
        # 接收数据流在扫频期间被拒绝
        d.sim.dut = "load"
        v.start(continuous=True)
        with self.assertRaises(InstrumentError):
            d.stream_subscribe()
        v.stop()
        self.assertFalse(v.running)

    def test_vna_scalar_without_rx2(self):
        d = self.d
        d.set_tx_enable(True)
        v = d.get_vna()
        v.set_params({"mode": "s21", "start": 800e6, "stop": 1.2e9, "points": 21, "ref": "none"})
        self.assertFalse(v.vector_for())
        d.sim.dut = "thru"
        v.start(cal="thru")
        v.thread.join(30)
        d.sim.dut = "pad20"
        v.start()
        v.thread.join(30)
        tr = v.trace()
        mag = np.hypot(tr["s"]["re"], tr["s"]["im"])
        self.assertFalse(tr["vector"])
        self.assertLess(float(np.abs(20 * np.log10(mag) + 20).max()), 0.3)       # 20 dB 衰减器
        # 只有一路接收的设备不能选 RX2 参考
        d.ctx["devices"]["cf-ad9361-lpc"]["channels"] = d.ctx["devices"]["cf-ad9361-lpc"]["channels"][:2]
        self.assertEqual(d.rx_channels(), 1)
        with self.assertRaises(InstrumentError):
            v.set_params({"ref": "rx2"})
        v.set_params({"ref": "auto"})
        self.assertFalse(v.vector_for())

    def test_spectrum_scan_full_band(self):
        d = self.d
        d.apply({"rx_lo": 2.4e9, "fs": 2.4e6})
        sc = d.get_scan()
        st = sc.status()
        self.assertEqual(st["span"], st["full"])                                  # 默认全频段
        self.assertLessEqual(st["full"][0], 325e6)
        self.assertGreaterEqual(st["full"][1], 3.8e9)
        sc.start()
        with self.assertRaises(InstrumentError):
            d.stream_subscribe()                                                   # 扫描期间不能接收
        sc.thread.join(60)
        r = sc.result()
        db = np.array(r["db"])
        self.assertEqual(len(db), r["n"])
        self.assertTrue(np.all(db > -199))                                         # 每个显示点都扫到了
        f = r["start"] + (r["stop"] - r["start"]) * (np.arange(r["n"]) + 0.5) / r["n"]
        floor = float(np.median(db))
        for f_sig in (433.92e6, 915e6):                                            # 模拟器里的信号都扫出来
            i = int(np.argmin(np.abs(f - f_sig)))
            self.assertGreater(float(db[max(0, i - 3):i + 4].max()), floor + 20, f_sig)
        self.assertEqual((d.rf["rx_lo"], d.rf["fs"]), (2.4e9, 2.4e6))             # 恢复原参数
        sc.set_params({"start": 400e6, "stop": 470e6, "fft": 2048})
        self.assertEqual(sc.status()["span"], [400e6, 470e6])
        self.assertEqual(sc.status()["steps"], 4)
        for bad in ({"start": 1e6, "stop": 2e6}, {"fft": 100}, {"start": 500e6, "stop": 400e6}, {"gain": 200}):
            with self.assertRaises(InstrumentError, msg=bad):
                sc.set_params(bad)

    def test_scan_continuous_zoom_and_bands(self):
        import base64
        from instruments import plutosdr as pl
        d = self.d
        sc = d.get_scan()
        sc.start(continuous=True)                                                  # 连续全频段扫描
        for _ in range(400):
            if sc.sweeps >= 3:
                break
            time.sleep(0.05)
        self.assertTrue(sc.running)
        self.assertTrue(sc.status()["continuous"])
        sc.stop()
        self.assertFalse(sc.running)
        self.assertGreaterEqual(sc.sweeps, 3)
        st = sc.status()["data"]
        self.assertGreater(st["n"], 100000)                                         # 全分辨率网格约 11 万点
        self.assertGreaterEqual(st["rows"], 3)
        # 全景视图：峰值检波到 1000 列，峰值保持 ≥ 实时，最小保持 ≤ 实时
        v = sc.view(cols=1000, traces=("cur", "hold", "minh", "avg"), overview=200)
        self.assertEqual(len(v["traces"]["cur"]), 1000)
        self.assertEqual(len(v["overview"]["db"]), 200)
        cur, hold, minh = (np.array(v["traces"][k]) for k in ("cur", "hold", "minh"))
        self.assertTrue(np.all(hold >= cur - 0.11) and np.all(minh <= cur + 0.11))
        # 放大到 433–435 MHz：每列不到一个频点，分辨率达到 rbw，最强信号在 433.92 MHz
        z = sc.view(433e6, 435e6, cols=1000)
        self.assertAlmostEqual(z["res"], z["rbw"])
        self.assertLess(z["n_bins"], 1000)
        self.assertAlmostEqual(z["stats"]["max_f"], 433.92e6, delta=60e3)
        self.assertGreater(z["stats"]["max"], z["stats"]["floor"] + 20)
        # 瀑布：最新一行在前，跟随视图窗口
        w = sc.waterfall(433e6, 435e6, cols=300, rows=50)
        self.assertEqual((w["cols"], w["rows"]), (min(300, int(2e6 / z["rbw"]) + 1), min(50, st["rows"])))
        self.assertEqual(len(base64.b64decode(w["data"])), w["rows"] * w["cols"])
        self.assertGreaterEqual(w["t"][0], w["t"][-1])
        # 清除保持
        sc.reset_traces()
        v2 = sc.view(cols=500, traces=("cur", "hold"))
        self.assertEqual(v2["traces"]["cur"], v2["traces"]["hold"])
        self.assertEqual(sc.status()["data"]["rows"], 0)
        # 导出特定频段：全分辨率 CSV
        name, text = sc.export_csv(433.8e6, 434.1e6, "对讲 433")
        self.assertTrue(name.startswith("scan_对讲_433_") and name.endswith(".csv"))
        lines = [ln for ln in text.splitlines() if ln and ln[0].isdigit()]
        self.assertAlmostEqual(len(lines), 300e3 / z["rbw"], delta=3)
        # 收藏频段：同名覆盖，按起始频率排序，可删除
        tmp = Path(tempfile.mkdtemp())
        pl.save_band(tmp, {"name": "ISM 915", "start": 902e6, "stop": 928e6})
        pl.save_band(tmp, {"name": "对讲机", "start": "409.75M", "stop": "409.99M", "note": "公众对讲"})
        bands = pl.save_band(tmp, {"name": "ISM 915", "start": 915e6, "stop": 928e6})
        self.assertEqual([b["name"] for b in bands], ["对讲机", "ISM 915"])
        self.assertEqual(bands[1]["start"], 915e6)
        self.assertEqual(pl.load_bands(tmp), bands)
        self.assertEqual([b["name"] for b in pl.delete_band(tmp, "对讲机")], ["ISM 915"])
        for bad in ({"name": "", "start": 1e6, "stop": 2e6}, {"name": "x", "start": 2e6, "stop": 1e6},
                    {"name": "x", "start": "abc", "stop": 1e6}):
            with self.assertRaises(InstrumentError, msg=bad):
                pl.save_band(tmp, bad)

    def test_vna_calibration_math(self):
        rng = np.random.default_rng(3)
        n = 16
        e00, e11, er = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * np.array([[0.1], [0.2], [1.0]])
        meas = (lambda g: e00 + er * g / (1 - e11 * g))
        terms = vnamod.s11_terms(meas(np.ones(n)), meas(-np.ones(n)), meas(np.zeros(n)))
        g = 0.3 * np.exp(1j * np.linspace(0, 6, n))
        self.assertTrue(np.allclose(vnamod.correct_s11(meas(g), terms), g))
        self.assertEqual(vnamod.block_size(3e6, 1000) % 8, 0)
        x = np.exp(2j * np.pi * 375e3 / 3e6 * np.arange(3000)) * (0.5 + 0.2j) + 0.3     # 直流不影响
        self.assertAlmostEqual(complex(vnamod.tone_amplitude(x, 3e6, 375e3)), 0.5 + 0.2j, places=6)

    def _collect(self, q, seconds, kinds=(3, 5)):
        out = {k: [] for k in kinds}
        stats = []
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                b = q.get(timeout=0.5)
            except Exception:  # noqa: BLE001
                continue
            if b is None:
                break
            k, n = struct.unpack("<B3xI", b[:8])
            if k in out:
                rate, cnt = struct.unpack("<II", b[8:16])
                out[k].append((rate, np.frombuffer(b[16:16 + cnt * 2], dtype=np.int16)))
            elif k == 4:
                stats.append(json.loads(b[8:8 + n]))
        return out, stats

    def _tone(self, chunks):
        rate = chunks[-1][0]
        a = np.concatenate([c for _, c in chunks]).astype(np.float32)[-rate:]
        f = np.fft.rfftfreq(len(a), 1 / rate)
        return float(f[np.argmax(np.abs(np.fft.rfft(a * np.hanning(len(a))))[20:]) + 20])

    def test_second_vfo_in_band(self):
        d = self.d
        d.apply({"rx_lo": 434.0e6, "fs": 2.4e6})
        d.set_dsp({"mode": "nfm", "offset": -80e3})                     # 第一路 433.92 窄带 FM
        with self.assertRaises(InstrumentError):
            d.set_dsp({"vfo2": {"freq": 434.2e6, "mode": "off"}})
        dsp = d.set_dsp({"vfo2": {"freq": "434.2M", "mode": "am", "bw": 10e3}})   # 第二路 434.2 AM
        self.assertEqual(dsp["vfo2"]["freq"], 434.2e6)
        q = d.stream_subscribe()
        try:
            out, stats = self._collect(q, 2.5)
        finally:
            d.stream_unsubscribe(q)
            d.stream_stop()
        self.assertTrue(out[3] and out[5], {k: len(v) for k, v in out.items()})          # 两路音频同时都有
        self.assertAlmostEqual(self._tone(out[5]), 800, delta=30)                          # AM 800 Hz 单音
        self.assertIsNotNone(stats[-1]["level2"])
        d.set_dsp({"vfo2": {"freq": 440e6, "mode": "nfm"}})                                # 带宽外：报错不出声
        q = d.stream_subscribe()
        try:
            out, stats = self._collect(q, 1.2)
        finally:
            d.stream_unsubscribe(q)
            d.stream_stop()
        self.assertFalse(out[5])
        self.assertIn("采样带宽", stats[-1]["vfo2_err"])
        d.set_dsp({"vfo2": None})

    def test_dual_watch(self):
        d = self.d
        d.apply({"rx_lo": 434.0e6, "fs": 2.4e6})
        q = d.stream_subscribe()
        try:
            with self.assertRaises(InstrumentError):
                d.set_watch({"on": True, "a": {"freq": 50e6, "mode": "nfm"}, "b": {"freq": 915e6, "mode": "wfm"}})
            r = d.set_watch({"on": True, "a": {"freq": 420e6, "mode": "nfm", "squelch": -50},
                             "b": {"freq": 915e6, "mode": "wfm", "squelch": -50}, "dwell": 0.1, "hang": 1.0})
            self.assertEqual(r["watch"]["ch"][1]["freq"], 915e6)
            out, stats = self._collect(q, 3.0)
            w = [s["watch"] for s in stats if s.get("watch")]
            self.assertTrue(w)
            self.assertEqual((w[-1]["cur"], w[-1]["state"]), ("b", "hold"))                 # 守在有信号的 915 MHz
            self.assertEqual(d.sim.num("ad9361-phy", "altvoltage0", True, "frequency"), 915.25e6)
            self.assertTrue(out[3])
            f = self._tone(out[3][-60:])
            self.assertLess(min(abs(f - n) for n in (440, 554.37, 659.25)), 30, f)          # 915 MHz 和弦里的一个音
            r = d.set_watch({"on": False})                                                   # 关闭：停在 915 MHz
            self.assertIsNone(r["watch"])
            self.assertEqual(d.rf["rx_lo"], 915.25e6)
            self.assertEqual((r["dsp"]["mode"], r["dsp"]["offset"]), ("wfm", -250e3))
            self.assertIsNone(d.streamer.watch_cfg)
            d.set_watch({"on": True, "a": {"freq": 420e6, "mode": "nfm"}, "b": {"freq": 915e6, "mode": "wfm"}})
            d.apply({"rx_lo": 433.92e6})                                                     # 手动改频退出守候
            self.assertIsNone(d.streamer.watch_cfg)
        finally:
            d.stream_unsubscribe(q)
            d.stream_stop()

    def test_tuning_extend_and_converter_offset(self):
        d = self.d
        d.data_dir = Path(tempfile.mkdtemp())
        self.assertEqual(d.meta()["tuning_mode"], "default")
        with self.assertRaises(InstrumentError) as cm:
            d.apply({"rx_lo": 98e6})
        self.assertIn("扩展", str(cm.exception))
        st = d.tuning_status()
        self.assertEqual(st["env_mode"], "default")
        r = d.set_tuning("extended")
        self.assertTrue(r["rebooting"])
        self.assertTrue(Path(r["backup"]).read_text().startswith("mode="))          # 先备份 fw_printenv
        self.assertEqual(r["env"]["attr_val"], "ad9364")
        self.assertEqual(d.state, "connecting")
        d.connect()
        m = d.meta()
        self.assertEqual((m["lo_range"], m["tuning_mode"]), ([70e6, 6e9], "extended"))
        self.assertEqual(d.apply({"rx_lo": 98e6})["rx_lo"], 98e6)
        self.assertEqual(d.apply({"rx_lo": 5.8e9})["rx_lo"], 5.8e9)
        with self.assertRaises(InstrumentError) as cm:
            d.apply({"rx_lo": 14.2e6})                                                 # 70 MHz 以下要上变频器
        self.assertIn("上变频器", str(cm.exception))
        d.configure({"conv_offset": "125M"})
        self.assertEqual(d.off, 125e6)
        rf = d.apply({"rx_lo": 14.2e6})
        self.assertEqual((rf["rx_lo"], rf["rx_lo_hw"]), (14.2e6, 139.2e6))
        self.assertEqual(d.meta()["lo_range"][0], 0.0)
        with self.assertRaises(InstrumentError):
            d.configure({"conv_offset": "abc"})
        d.configure({"conv_offset": 0})
        d.set_tuning("default")
        d.connect()
        self.assertEqual(d.meta()["lo_range"], [325e6, 3.8e9])
        self.assertEqual(d.tuning_status()["env_mode"], "default")

    def test_stream_frames_and_audio(self):
        d = self.d
        d.apply({"rx_lo": 434.0e6, "fs": 2.4e6})
        d.set_dsp({"mode": "nfm", "offset": -80e3})
        q = d.stream_subscribe()
        kinds = {}
        audio = []
        t0 = time.time()
        while time.time() - t0 < 1.5:
            fr = q.get(timeout=3)
            k, n = struct.unpack("<B3xI", fr[:8])
            self.assertEqual(len(fr), 8 + n)
            kinds[k] = kinds.get(k, 0) + 1
            if k == sdrdsp.FRAME_AUDIO:
                audio.append(np.frombuffer(fr[16:], np.int16))
            elif k == sdrdsp.FRAME_SPEC:
                lo, fs, size = struct.unpack("<ddI", fr[8:28])
                self.assertEqual((lo, fs, size), (434e6, 2.4e6, 2048))
        d.stream_unsubscribe(q)
        self.assertTrue({1, 2, 3, 4} <= set(kinds), kinds)
        a = np.concatenate(audio).astype(float)
        self.assertGreater(len(a), 48000)
        self.assertGreater(np.abs(a).max(), 5000)
        time.sleep(2.5)
        self.assertFalse(d.streamer.running)                 # 没有订阅者后自动停止
        with self.assertRaises(InstrumentError):
            d.set_dsp({"mode": "xx"})
        with self.assertRaises(InstrumentError):
            d.set_dsp({"offset": 5e6})


class TermTests(unittest.TestCase):
    def _read_until(self, s, text, timeout=5.0):
        off, out, t0 = 0, b"", time.time()
        while time.time() - t0 < timeout:
            off, data, alive = s.read_since(off, timeout=0.5)
            out += data
            if text in out:
                return out
            if not alive and not data:
                break
        return out

    def test_pty_session(self):
        s = TermSession("ssh", "测试")
        s.start_pty(["/bin/sh", "-c", "echo 准备好; read x; echo 收到$x"], dict(os.environ, LANG="C.UTF-8"))
        self.assertIn("准备好".encode(), self._read_until(s, "准备好".encode()))
        s.resize(120, 40)
        s.write(b"abc\n")
        self.assertIn("收到abc".encode(), self._read_until(s, "收到abc".encode()))
        for _ in range(50):
            if not s.alive:
                break
            time.sleep(0.05)
        self.assertFalse(s.alive)
        self.assertIn("退出", s.exit_text)

    def test_serial_session_with_pty_pair(self):
        master, slave = os.openpty()
        path = os.ttyname(slave)
        m = TermManager()
        s = m.open_serial(path, 115200)
        os.write(master, b"pluto login: ")
        self.assertIn(b"pluto login", self._read_until(s, b"pluto login"))
        s.write(b"root\r")
        time.sleep(0.2)
        self.assertEqual(os.read(master, 100), b"root\r")
        self.assertEqual([x["kind"] for x in m.list()], ["serial"])
        m.shutdown()
        self.assertFalse(s.alive)
        os.close(master)
        os.close(slave)
        with self.assertRaises(InstrumentError):
            m.open_ssh("host; rm -rf /", "root")


class ApiTests(unittest.TestCase):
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
            if cls.client.post("/api/center/devices/sdr/connect").status_code == 200:
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.appmod.shutdown()
        cls._tmp.cleanup()

    def test_generator_api(self):
        c = self.client
        request = {"kind": "cw", "rf_hz": 905e6, "scale_db": -24, "tx_atten": 30}
        c.post("/api/sdr/tx/enable", json={"enable": True, "confirm": True})
        try:
            rf = c.post("/api/sdr/tx/generate", json=request).get_json()["settings"]
            self.assertEqual(rf["tx_lo"] + rf["dds"]["freq"], 905e6)
            self.assertEqual(rf["tx_atten"], 30)
            rf = c.post("/api/sdr/tx/generate", json={"kind": "chirp", "bw": 200e3}).get_json()["settings"]
            self.assertEqual(rf["txbuf"]["kind"], "chirp")
            self.assertFalse(rf["dds"]["on"])
            self.assertIsNone(c.post("/api/sdr/tx/off").get_json()["settings"]["txbuf"])
        finally:
            c.post("/api/sdr/tx/enable", json={"enable": False})
        self.assertEqual(c.post("/api/sdr/tx/generate", json=request).get_json()["code"], "tx_disabled")

    def test_meta_settings_selftest(self):
        c = self.client
        m = c.get("/api/sdr/meta").get_json()
        self.assertTrue(m["ok"], m)
        self.assertEqual(m["lo_range"], [325e6, 3.8e9])
        self.assertIn("wfm", [x["value"] for x in m["modes"]])
        r = c.post("/api/sdr/settings", json={"rx_lo": 915e6}).get_json()
        self.assertEqual(r["settings"]["rx_lo"], 915e6)
        self.assertEqual(c.post("/api/sdr/settings", json={"rx_lo": 50e6}).status_code, 400)
        r = c.post("/api/sdr/dds", json={"on": True, "freq": 1e6})
        self.assertEqual((r.status_code, r.get_json()["code"]), (400, "tx_disabled"))         # 未允许发射
        self.assertEqual(c.post("/api/sdr/selftest", json={"loopback": True}).status_code, 400)
        self.assertEqual(c.post("/api/sdr/tx/enable", json={"enable": True}).status_code, 400)  # 未确认
        r = c.post("/api/sdr/tx/enable", json={"enable": True, "confirm": True}).get_json()
        self.assertTrue(r["device"]["extra"]["tx_enable"])
        self.assertTrue(c.post("/api/sdr/dds", json={"on": True, "freq": 1e6, "scale_db": -20}).get_json()["ok"])
        r = c.post("/api/sdr/tx/wave", json={"kind": "noise", "bw": 1e6, "scale_db": -10}).get_json()
        self.assertEqual(r["settings"]["txbuf"]["kind"], "noise")
        self.assertIsNone(c.post("/api/sdr/tx/off").get_json()["settings"]["txbuf"])
        st = c.post("/api/sdr/selftest", json={"loopback": True}).get_json()
        self.assertTrue(st["passed"], st["items"])
        self.assertTrue(st["loopback"]["ok"])
        devs = {d["id"]: d for d in c.get("/api/center/devices").get_json()["devices"]}
        self.assertEqual(devs["sdr"]["state"], "online")
        self.assertTrue(devs["sdr"]["conn_fields"][3]["secret"])

    def test_vna_api(self):
        c = self.client
        c.post("/api/sdr/tx/enable", json={"enable": True, "confirm": True})
        r = c.get("/api/sdr/vna").get_json()
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["rx2"])
        self.assertIn("thru", r["sim_duts"])
        r = c.post("/api/sdr/vna/config", json={"mode": "s21", "start": 800e6, "stop": 1.2e9, "points": 11,
                                                "sim_dut": "thru"}).get_json()
        self.assertEqual(r["params"]["points"], 11)
        self.assertEqual(c.post("/api/sdr/vna/config", json={"start": 1e12}).status_code, 400)
        self.assertTrue(c.post("/api/sdr/vna/start", json={"cal": "thru"}).get_json()["ok"])
        for _ in range(100):
            if not c.get("/api/sdr/vna").get_json()["running"]:
                break
            time.sleep(0.05)
        c.post("/api/sdr/vna/config", json={"sim_dut": "pad20"})
        c.post("/api/sdr/vna/start", json={})
        for _ in range(100):
            if not c.get("/api/sdr/vna").get_json()["running"]:
                break
            time.sleep(0.05)
        tr = c.get("/api/sdr/vna/trace").get_json()
        self.assertEqual(len(tr["f"]), 11)
        self.assertEqual(tr["cal_applied"], "直通响应")
        self.assertAlmostEqual(float(np.hypot(tr["s"]["re"][5], tr["s"]["im"][5])), 0.1, delta=0.01)
        resp = c.get("/api/sdr/vna/export?fmt=touchstone")
        self.assertIn("attachment", resp.headers["Content-Disposition"])
        self.assertIn(".s2p", resp.headers["Content-Disposition"])
        self.assertEqual(c.get("/api/sdr/vna/export?fmt=xls").status_code, 400)
        self.assertTrue(c.post("/api/sdr/vna/cal/clear", json={}).get_json()["ok"])
        c.post("/api/sdr/tx/enable", json={"enable": False})

    def test_second_receiver_api(self):
        c = self.client
        c.post("/api/sdr/settings", json={"rx_lo": 434.0e6})
        r = c.post("/api/sdr/dsp", json={"mode": "nfm", "offset": -80e3, "vfo2": {"freq": 434.2e6, "mode": "am"}}).get_json()
        self.assertEqual(r["dsp"]["vfo2"]["mode"], "am")
        self.assertEqual(c.post("/api/sdr/dsp", json={"vfo2": {"freq": 434.2e6, "mode": "xx"}}).status_code, 400)
        self.assertIsNone(c.post("/api/sdr/dsp", json={"vfo2": None}).get_json()["dsp"]["vfo2"])
        r = c.post("/api/sdr/watch", json={"on": True, "a": {"freq": 433.92e6, "mode": "nfm"},
                                           "b": {"freq": 915e6, "mode": "wfm", "squelch": -40}, "priority": "a"}).get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["watch"]["priority"], "a")
        self.assertIsNotNone(c.get("/api/sdr/meta").get_json()["watch"])
        self.assertEqual(c.post("/api/sdr/watch", json={"on": True, "a": {"freq": 1e6}, "b": {"freq": 915e6}}).status_code, 400)
        r = c.post("/api/sdr/watch", json={"on": False}).get_json()
        self.assertIsNone(r["watch"])
        self.assertIsNone(c.get("/api/sdr/meta").get_json()["watch"])

    def test_scan_api(self):
        c = self.client
        st = c.get("/api/sdr/scan").get_json()
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["span"], st["full"])
        self.assertTrue(c.post("/api/sdr/scan/config", json={"start": 400e6, "stop": 470e6}).get_json()["ok"])
        self.assertEqual(c.post("/api/sdr/scan/config", json={"start": 1e6, "stop": 2e6}).status_code, 400)
        self.assertTrue(c.post("/api/sdr/scan/start", json={"continuous": True}).get_json()["ok"])
        for _ in range(200):
            if c.get("/api/sdr/scan").get_json()["sweeps"] >= 2:
                break
            time.sleep(0.05)
        self.assertEqual(c.post("/api/sdr/scan/config", json={"fft": 2048}).status_code, 409)   # 扫描中不能改
        c.post("/api/sdr/scan/stop")
        v = c.get("/api/sdr/scan/view?start=433e6&stop=435e6&cols=400&traces=cur,hold,avg&overview=100").get_json()
        self.assertEqual(set(v["traces"]), {"cur", "hold", "avg"})
        self.assertEqual(len(v["overview"]["db"]), 100)
        w = c.get("/api/sdr/scan/waterfall?cols=200&rows=10").get_json()
        self.assertGreaterEqual(w["rows"], 2)
        r = c.get("/api/sdr/scan/export?start=433e6&stop=434e6&name=测试")
        self.assertEqual(r.status_code, 200)
        self.assertIn("filename*=UTF-8''scan_", r.headers["Content-Disposition"])
        self.assertTrue(c.post("/api/sdr/scan/reset", json={"which": ["hold"]}).get_json()["ok"])
        c.post("/api/sdr/scan/config", json={"full": True})
        self.assertEqual(c.get("/api/sdr/scan").get_json()["params"]["start"], None)
        b = c.post("/api/sdr/bands", json={"name": "433 ISM", "start": 433.05e6, "stop": 434.79e6}).get_json()
        self.assertEqual(b["bands"][0]["name"], "433 ISM")
        self.assertEqual(c.get("/api/sdr/bands").get_json()["bands"], b["bands"])
        self.assertEqual(c.post("/api/sdr/bands", json={"name": "", "start": 1, "stop": 2}).status_code, 400)
        self.assertEqual(c.post("/api/sdr/bands/delete", json={"name": "433 ISM"}).get_json()["bands"], [])

    def test_stream_endpoint(self):
        c = self.client
        c.post("/api/sdr/settings", json={"rx_lo": 434.0e6})
        c.post("/api/sdr/dsp", json={"mode": "am", "offset": 200e3})
        resp = c.get("/api/sdr/stream", buffered=False)
        self.assertEqual(resp.status_code, 200)
        buf, kinds, t0 = b"", set(), time.time()
        it = iter(resp.response)
        while time.time() - t0 < 3 and not {1, 2, 3} <= kinds:
            buf += next(it)
            while len(buf) >= 8:
                k, n = struct.unpack("<B3xI", buf[:8])
                if len(buf) < 8 + n:
                    break
                kinds.add(k)
                if k == 4:
                    json.loads(buf[8:8 + n])
                buf = buf[8 + n:]
        resp.close()
        self.assertTrue({1, 2, 3} <= kinds, kinds)

    def test_terminal_api(self):
        c = self.client
        r = c.post("/api/term/open", json={"kind": "ssh"})          # 模拟模式不登录真实设备
        self.assertEqual(r.status_code, 400)
        self.assertEqual(c.post("/api/term/open", json={"kind": "telnet"}).status_code, 400)
        self.assertEqual(c.get("/api/term/none/stream").status_code, 404)
        self.assertIn("sessions", c.get("/api/term").get_json())


if __name__ == "__main__":
    unittest.main()
