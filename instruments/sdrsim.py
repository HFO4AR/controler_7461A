"""NanoSDR / PlutoSDR 模拟器：IIO 属性 + 合成的空中信号（按真实采样率节拍输出）。

模拟的信号（绝对频率）：
    433.920 MHz  窄带 FM，频偏 3 kHz，调制为循环旋律（C-E-G-C）
    434.200 MHz  AM，调制度 60%，800 Hz 单音
    434.500 MHz  CW 信标，按 1 Hz 通断
    915.000 MHz  宽带 FM，频偏 75 kHz，和弦（440 + 554 + 659 Hz）
    回环：发射（DDS 单音 / 双音或循环缓冲区）且收发本振相同时，信号经「模拟被测件」进入 RX1，I/Q 相位差 90°

2R2T：RX2 收到经耦合器取样的发射信号（矢量网络分析的参考）。每次改收 / 发本振，二者相位关系随机变化，
与真实 AD936x 一致，所以只有 RX1 / RX2 比值的相位才可信。

模拟被测件（SIM_DUTS，网页 VNA 在模拟模式下可选）：
    loop   默认：TX 直接接 RX（自检回环）
    thru / pad20 / bpf      传输：直通、20 dB 衰减器、1 GHz 带通（Q = 8）
    open / short / load / r100 / ant   反射（经回波损耗电桥）：开路、短路、50 Ω、100 Ω、915 MHz 谐振天线
测试夹具（电缆、电桥）的误差另外加在所有被测件上，校准后应消掉。
"""

from __future__ import annotations

import math
import threading
import time

import numpy as np

from .iiod import IIODError

XML = """<?xml version="1.0" encoding="utf-8"?>
<context name="network" description="NanoSDR 模拟器">
<context-attribute name="hw_model" value="Analog Devices PlutoSDR Rev.B (Z7010-AD9363A)" />
<context-attribute name="hw_serial" value="SIM0000000000000000000000000000001" />
<context-attribute name="fw_version" value="v0.39-sim" />
<context-attribute name="ad9361-phy,model" value="ad9363a" />
<context-attribute name="ad9361-phy,xo_correction" value="40000000" />
<context-attribute name="local,kernel" value="6.1.0-sim" />
<device id="iio:device0" name="ad9361-phy">
<channel id="altvoltage1" name="TX_LO" type="output"><attribute name="frequency" /></channel>
<channel id="voltage0" type="input"><attribute name="sampling_frequency" /><attribute name="rf_bandwidth" />
<attribute name="gain_control_mode" /><attribute name="hardwaregain" /><attribute name="rssi" /><attribute name="rf_port_select" /></channel>
<channel id="voltage1" type="input"><attribute name="hardwaregain" /><attribute name="gain_control_mode" /></channel>
<channel id="voltage0" type="output"><attribute name="hardwaregain" /><attribute name="rf_bandwidth" /><attribute name="rf_port_select" /></channel>
<channel id="altvoltage0" name="RX_LO" type="output"><attribute name="frequency" /></channel>
<channel id="temp0" type="input"><attribute name="input" /></channel>
<attribute name="ensm_mode" />
</device>
<device id="iio:device1" name="xadc">
<channel id="temp0" type="input"><attribute name="raw" /><attribute name="offset" /><attribute name="scale" /></channel>
<channel id="voltage0" name="vccint" type="input"><attribute name="raw" /><attribute name="scale" /></channel>
<channel id="voltage1" name="vccaux" type="input"><attribute name="raw" /><attribute name="scale" /></channel>
<channel id="voltage2" name="vccbram" type="input"><attribute name="raw" /><attribute name="scale" /></channel>
</device>
<device id="iio:device2" name="cf-ad9361-dds-core-lpc">
<channel id="altvoltage0" name="TX1_I_F1" type="output"><attribute name="raw" /><attribute name="frequency" /><attribute name="scale" /><attribute name="phase" /></channel>
<channel id="altvoltage1" name="TX1_I_F2" type="output"><attribute name="raw" /><attribute name="frequency" /><attribute name="scale" /><attribute name="phase" /></channel>
<channel id="altvoltage2" name="TX1_Q_F1" type="output"><attribute name="raw" /><attribute name="frequency" /><attribute name="scale" /><attribute name="phase" /></channel>
<channel id="altvoltage3" name="TX1_Q_F2" type="output"><attribute name="raw" /><attribute name="frequency" /><attribute name="scale" /><attribute name="phase" /></channel>
<channel id="voltage0" type="output"><scan-element index="0" format="le:S16/16&gt;&gt;0" scale="1.000000" /></channel>
<channel id="voltage1" type="output"><scan-element index="1" format="le:S16/16&gt;&gt;0" scale="1.000000" /></channel>
</device>
<device id="iio:device3" name="cf-ad9361-lpc">
<channel id="voltage0" type="input"><scan-element index="0" format="le:S12/16&gt;&gt;0" scale="1.000000" /></channel>
<channel id="voltage1" type="input"><scan-element index="1" format="le:S12/16&gt;&gt;0" scale="1.000000" /></channel>
<channel id="voltage2" type="input"><scan-element index="2" format="le:S12/16&gt;&gt;0" scale="1.000000" /></channel>
<channel id="voltage3" type="input"><scan-element index="3" format="le:S12/16&gt;&gt;0" scale="1.000000" /></channel>
</device>
</context>"""

MELODY = [523.25, 659.25, 783.99, 1046.5]
SIM_DUTS = {"loop": "TX 直连 RX（回环）", "thru": "直通", "pad20": "20 dB 衰减器", "bpf": "1 GHz 带通滤波器",
            "open": "开路", "short": "短路", "load": "50 Ω 负载", "r100": "100 Ω 电阻", "ant": "915 MHz 天线"}
REFLECT = {"open", "short", "load", "r100", "ant"}


def _delay(f, tau):
    return np.exp(-2j * np.pi * np.asarray(f, dtype=float) * tau)


def dut_gamma(kind, f):
    f = np.asarray(f, dtype=float)
    if kind == "open":
        return np.ones_like(f) + 0j
    if kind == "short":
        return -np.ones_like(f) + 0j
    if kind == "load":
        return np.zeros_like(f) + 0j
    if kind == "r100":
        return np.full_like(f, 1 / 3) + 0j
    w = 2 * np.pi * f                                     # ant：串联 RLC，915 MHz 谐振，R = 40 Ω
    L = 20e-9
    C = 1 / ((2 * np.pi * 915e6) ** 2 * L)
    z = 40 + 1j * w * L + 1 / (1j * w * C)
    return (z - 50) / (z + 50)


def dut_s21(kind, f):
    f = np.asarray(f, dtype=float)
    if kind == "pad20":
        return np.full_like(f, 0.1) * _delay(f, 0.3e-9)
    if kind == "bpf":
        s = 2j * np.pi * f
        w0, q = 2 * np.pi * 1e9, 8.0
        return (s * w0 / q) / (s * s + s * w0 / q + w0 * w0) * _delay(f, 0.8e-9)
    return np.ones_like(f) + 0j                            # thru / loop


def fixture(kind, f):
    """RX1 收到的复增益（相对发射），含测试夹具误差。"""
    f = np.asarray(f, dtype=float)
    if kind == "loop":
        return np.ones_like(f) + 0j
    if kind in REFLECT:                                    # 电桥三项误差
        g = dut_gamma(kind, f)
        e00 = 0.03 * _delay(f, 0.5e-9)
        e11 = 0.08 * _delay(f, 0.8e-9)
        er = 0.5 * (1 - 0.1 * f / 3e9) * _delay(f, 2e-9)
        return e00 + er * g / (1 - e11 * g)
    sys21 = (1 - 0.25 * f / 3e9) * _delay(f, 3e-9)
    return sys21 * dut_s21(kind, f) + 1e-4                 # 加一点隔离泄漏


class SimPluto:
    def __init__(self):
        self.lock = threading.Lock()
        P, D = "ad9361-phy", "cf-ad9361-dds-core-lpc"
        self.attrs = {
            (P, "altvoltage0", True, "frequency"): "2400000000",
            (P, "altvoltage1", True, "frequency"): "2400000000",
            (P, "altvoltage0", True, "frequency_available"): "[325000000 1 3800000000]",
            (P, "voltage0", False, "sampling_frequency"): "2400000",
            (P, "voltage0", False, "sampling_frequency_available"): "[2083333 1 61440000]",
            (P, "voltage0", False, "rf_bandwidth"): "2000000",
            (P, "voltage0", False, "rf_bandwidth_available"): "[200000 1 56000000]",
            (P, "voltage0", False, "gain_control_mode"): "slow_attack",
            (P, "voltage0", False, "gain_control_mode_available"): "manual fast_attack slow_attack hybrid",
            (P, "voltage0", False, "hardwaregain"): "50.000000 dB",
            (P, "voltage0", False, "hardwaregain_available"): "[-3 1 71]",
            (P, "voltage0", False, "rf_port_select"): "A_BALANCED",
            (P, "voltage0", False, "rf_port_select_available"): "A_BALANCED B_BALANCED C_BALANCED A_N A_P B_N B_P C_N C_P TX_MONITOR1 TX_MONITOR2 TX_MONITOR1_2",
            (P, "voltage0", False, "rssi"): "95.25 dB",
            (P, "voltage0", True, "hardwaregain"): "-10.000000 dB",
            (P, "voltage0", True, "rf_bandwidth"): "18000000",
            (P, "voltage0", True, "rf_port_select"): "A",
            (P, "voltage0", True, "rf_port_select_available"): "A B",
            (P, "voltage1", False, "hardwaregain"): "50.000000 dB",
            (P, "voltage1", False, "gain_control_mode"): "slow_attack",
            (P, "temp0", False, "input"): "41250",
            (P, None, False, "ensm_mode"): "fdd",
            ("xadc", "temp0", False, "raw"): "2620", ("xadc", "temp0", False, "offset"): "-2219",
            ("xadc", "temp0", False, "scale"): "123.040771",
            ("xadc", "voltage0", False, "raw"): "1366", ("xadc", "voltage0", False, "scale"): "0.732421875",
            ("xadc", "voltage1", False, "raw"): "2453", ("xadc", "voltage1", False, "scale"): "0.732421875",
            ("xadc", "voltage2", False, "raw"): "1367", ("xadc", "voltage2", False, "scale"): "0.732421875",
        }
        for ch in ("altvoltage0", "altvoltage1", "altvoltage2", "altvoltage3"):
            self.attrs[(D, ch, True, "raw")] = "1"
            self.attrs[(D, ch, True, "frequency")] = "9279985"
            self.attrs[(D, ch, True, "scale")] = "0.000000"
            self.attrs[(D, ch, True, "phase")] = "90000" if ch == "altvoltage0" else "0"
        self.env = {"mode": "2r2t"}
        self.t_samples = 0          # 绝对时间（以 1 MHz 计的微秒，跨采样率连续）
        self.ph = {}
        self.dut = "loop"
        self.lo_phase = 0.0         # 收发本振之间的相位，每次改频随机
        self.rng = np.random.default_rng()
        self.tx_iq = None           # 循环缓冲区发射的波形
        self.tx_pos = 0

    def client(self):
        return SimConn(self)

    def shell(self, cmd: str) -> str:
        """模拟 SSH 上执行的 fw_printenv / fw_setenv / reboot。"""
        import re as _re
        out = []
        for part in _re.split(r"&&|;", cmd):
            p = part.replace("2>&1", "").split()
            if not p:
                continue
            if p[0] == "fw_printenv":
                keys = p[1:] or sorted(self.env)
                for k in keys:
                    out.append(f"{k}={self.env[k]}" if k in self.env else f'## Error: "{k}" not defined')
            elif p[0] == "fw_setenv" and len(p) >= 2:
                if len(p) == 2:
                    self.env.pop(p[1], None)
                else:
                    self.env[p[1]] = " ".join(p[2:])
            elif "reboot" in part:
                ext = self.env.get("attr_val") == "ad9364"
                self.attrs[("ad9361-phy", "altvoltage0", True, "frequency_available")] = \
                    "[70000000 1 6000000000]" if ext else "[325000000 1 3800000000]"
        return "\n".join(out) + ("\n" if out else "")

    def source(self, fs, block=None, channels=1):
        return SimSource(self, fs, block, channels)

    def tx_start(self, iq):
        with self.lock:
            self.tx_iq = np.asarray(iq, dtype=np.complex64)
            self.tx_pos = 0
        return SimTxBuffer(self)

    def retuned(self):
        self.lo_phase = float(self.rng.uniform(0, 2 * np.pi))

    def get(self, dev, chan, out, attr):
        return self.attrs.get((dev, chan, out, attr))

    def num(self, dev, chan, out, attr, default=0.0):
        v = self.get(dev, chan, out, attr)
        try:
            return float(str(v).split()[0])
        except (TypeError, ValueError, IndexError):
            return default

    # -- 信号合成 ---------------------------------------------------------
    def generate(self, n: int, fs: float, channels: int = 1):
        P, D = "ad9361-phy", "cf-ad9361-dds-core-lpc"
        with self.lock:
            lo = self.num(P, "altvoltage0", True, "frequency")
            mode = self.get(P, "voltage0", False, "gain_control_mode")
            gain = self.num(P, "voltage0", False, "hardwaregain") if mode == "manual" else 50.0
            t0 = self.t_samples / 1e6
            self.t_samples += n / fs * 1e6
            tx_lo = self.num(P, "altvoltage1", True, "frequency")
            atten = -self.num(P, "voltage0", True, "hardwaregain")
            dds_scale = self.num(D, "altvoltage0", True, "scale")
            dds_f = self.num(D, "altvoltage0", True, "frequency")
            dds_scale2 = self.num(D, "altvoltage1", True, "scale")
            dds_f2 = self.num(D, "altvoltage1", True, "frequency")
            if self.num(D, "altvoltage0", True, "phase") == 270000:
                dds_f = -dds_f
            if self.num(D, "altvoltage1", True, "phase") == 270000:
                dds_f2 = -dds_f2
            dds_on = self.num(D, "altvoltage0", True, "raw") > 0 and (dds_scale > 0 or dds_scale2 > 0)
            mode2 = self.get(P, "voltage1", False, "gain_control_mode")
            gain2 = self.num(P, "voltage1", False, "hardwaregain") if mode2 == "manual" else 50.0
            tx_iq, tx_pos = self.tx_iq, self.tx_pos
            if tx_iq is not None:
                self.tx_pos = (tx_pos + n) % len(tx_iq)
            theta, dut = self.lo_phase, self.dut
        t = t0 + np.arange(n) / fs
        g = 10 ** ((gain - 50) / 20)
        x = np.zeros(n, dtype=np.complex128)
        rng = np.random.default_rng()

        def osc(key, inst_freq):
            """按瞬时频率积分得到连续相位。"""
            ph0 = self.ph.get(key, 0.0)
            ph = ph0 + 2 * np.pi * np.cumsum(inst_freq) / fs
            self.ph[key] = float(ph[-1] % (2 * np.pi))
            return np.exp(1j * ph)

        half = fs / 2 * 0.95
        f = 433.92e6 - lo
        if abs(f) < half:
            note = np.array(MELODY)[(np.floor(t / 0.4).astype(int)) % len(MELODY)]
            mod = np.sin(2 * np.pi * np.cumsum(note) / fs + self.ph.get("mel", 0.0))
            self.ph["mel"] = float((self.ph.get("mel", 0.0) + 2 * np.pi * note.sum() / fs) % (2 * np.pi))
            x += 0.03 * osc("nfm", f + 3e3 * mod)
        f = 434.2e6 - lo
        if abs(f) < half:
            x += 0.02 * (1 + 0.6 * np.sin(2 * np.pi * 800 * t)) * np.exp(2j * np.pi * f * t)
        f = 434.5e6 - lo
        if abs(f) < half:
            key = (np.floor(t * 2) % 2 == 0)
            x += 0.015 * key * np.exp(2j * np.pi * f * t)
        f = 915e6 - lo
        if abs(f) < half:
            chord = (np.sin(2 * np.pi * 440 * t) + np.sin(2 * np.pi * 554.37 * t) + np.sin(2 * np.pi * 659.25 * t)) / 3
            x += 0.05 * osc("wfm", f + 75e3 * 0.8 * chord)
        ref = np.zeros(n, dtype=np.complex128)
        k = 10 ** (-(atten - 10) / 20) * np.exp(1j * theta)
        if tx_iq is not None and abs(tx_lo - lo) < 1:
            idx = (tx_pos + np.arange(n)) % len(tx_iq)
            x += 6 * k * complex(fixture(dut, tx_lo)) * tx_iq[idx]
            ref += 3 * k * complex(_delay(tx_lo, 1e-9)) * tx_iq[idx]
        elif tx_iq is None and dds_on:
            for f_bb, a in ((dds_f, dds_scale), (dds_f2, dds_scale2)):
                carrier = tx_lo + f_bb
                offset = carrier - lo
                if a > 0 and abs(offset) < half:
                    w = a * np.exp(2j * np.pi * offset * t)
                    x += 6 * k * complex(fixture(dut, carrier)) * w
                    ref += 3 * k * complex(_delay(carrier, 1e-9)) * w
        x *= g
        x += (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (0.0012 * g + 0.0006)
        out = [x]
        if channels >= 2:
            g2 = 10 ** ((gain2 - 50) / 20)
            r2 = ref * g2 + (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (0.0012 * g2 + 0.0006)
            out.append(r2)
        y = np.array(out)
        y = np.clip(y.real, -1, 2047 / 2048) + 1j * np.clip(y.imag, -1, 2047 / 2048)
        y = (np.round(y * 2048) / 2048).astype(np.complex64)
        return y[0] if channels == 1 else y


class SimConn:
    def __init__(self, sim: SimPluto):
        self.sim = sim
        self.connected = True

    def close(self):
        self.connected = False

    def version(self):
        return "0.26.sim"

    def xml(self):
        return XML

    def read_attr(self, dev, attr, chan=None, output=False, kind=None):
        if not self.connected:
            raise IIODError("IIO 连接已关闭", "io_error")
        v = self.sim.get(dev, chan, output, attr)
        if v is None:
            raise IIODError(f"读取 {dev}/{chan}/{attr} 失败：No such file or directory（errno 2）", "io_error")
        if attr == "rssi":
            return f"{95 - self.sim.num('ad9361-phy', 'voltage0', False, 'hardwaregain', 50) / 2:.2f} dB"
        return v

    def write_attr(self, dev, attr, value, chan=None, output=False, kind=None):
        key = (dev, chan, output, attr)
        if key not in self.sim.attrs:
            raise IIODError(f"写入 {dev}/{chan}/{attr} 失败：Invalid argument（errno 22）", "bad_request")
        s = str(value)
        with self.sim.lock:
            if attr == "frequency" and dev == "ad9361-phy":
                self.sim.retuned()
            if attr == "hardwaregain" and not output:
                if self.sim.attrs.get(("ad9361-phy", chan, False, "gain_control_mode")) != "manual":
                    raise IIODError("写入增益失败：Invalid argument（errno 22）", "bad_request")
                s = f"{float(s):.6f} dB"
            elif attr == "hardwaregain":
                s = f"{float(s):.6f} dB"
            elif attr == "sampling_frequency":
                if not 2083333 <= float(s) <= 61440000:
                    raise IIODError("写入采样率失败：Invalid argument（errno 22）", "bad_request")
            self.sim.attrs[key] = s
        return len(str(value))


class SimTxBuffer:
    def __init__(self, sim: SimPluto):
        self.sim = sim

    def close(self):
        with self.sim.lock:
            self.sim.tx_iq = None


class SimSource:
    def __init__(self, sim: SimPluto, fs: float, block=None, channels=1):
        self.sim, self.fs = sim, float(fs)
        self.block = int(block or 1 << max(14, min(18, int(math.log2(max(self.fs, 1) / 40)))))
        self.channels = int(channels)
        self.kernel_buffers = 0                 # 模拟器没有积压的旧数据
        self.t_next = time.monotonic()

    def read(self):
        dt = self.block / self.fs
        now = time.monotonic()
        if self.t_next > now:
            time.sleep(self.t_next - now)
        elif now - self.t_next > 0.5:
            self.t_next = now
        self.t_next += dt
        return self.sim.generate(self.block, self.fs, self.channels)

    def close(self):
        pass
