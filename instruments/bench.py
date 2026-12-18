"""模拟器共用的“虚拟实验台”。

没有实物时，信号源模拟器把输出状态写到这里，示波器模拟器从这里取信号：

    信号源 CH1 ──┬──────────────────────────► 示波器 C1
                └──► 被测件 RC 低通（fc≈15.9 kHz）──► 示波器 C2
    信号源 CH2 ─────────────────────────────► 示波器 C3
    探头补偿 1 kHz / 3 V 方波 ───────────────► 示波器 C4
    （信号源 CH2 输出关闭时，C3 是一段 115200 波特、3.3 V 的 UART 报文，用来演示示波器协议解码）

这样联合测量（扫频波特图、参数扫描）在模拟模式下也能得到合理的曲线。
"""

from __future__ import annotations

import math
import random
import threading

DUT_FC = 1.0 / (2 * math.pi * 1e3 * 10e-9)   # R=1k, C=10nF → 15.915 kHz
HARMONICS = 41
UART_BAUD = 115200
UART_TEXT = b"Hello SDS824X HD\r\n"
UART_PERIOD = 2e-3          # 每 2 ms 发送一次报文

DEFAULT_CH = {"func": "SIN", "freq": 1000.0, "amp": 5.0, "offset": 0.0, "phase": 0.0,
              "duty": 50.0, "symmetry": 50.0, "output": False, "load": "INF", "arb": None}


class Bench:
    def __init__(self):
        self.lock = threading.Lock()
        self.awg = {1: dict(DEFAULT_CH), 2: dict(DEFAULT_CH)}
        self.awg_present = False   # 只有信号源模拟器在线时才把它接到示波器
        self.noise = 0.002
        self._series_cache: dict = {}
        self.fixture = None        # 晶体管测试时的虚拟夹具（instruments/transistor.Fixture）

    def awg_states(self) -> dict:
        with self.lock:
            return {1: dict(self.awg[1]), 2: dict(self.awg[2])}

    def fixture_scope(self, ch: int):
        fx = self.fixture
        return None if fx is None else fx.scope_node(ch, self.awg_states())

    def fixture_psu(self, on: bool, vset: float, iset: float):
        """→ (vout, iout, cc) 或 None（夹具不用电源）。"""
        fx = self.fixture
        if fx is None or "psu" not in (fx.cfg["base_src"], fx.cfg["coll_src"]):
            return None
        fx.psu = {"on": on, "vset": vset, "iset": iset}
        if not on:
            return 0.0, 0.0, False
        st = fx.state(self.awg_states())
        return st["psu_v"], st["psu_i"], st["cc"]

    def fixture_dmm(self, fn: str):
        fx = self.fixture
        return None if fx is None else fx.dmm_value(fn, self.awg_states())

    def set_awg(self, ch: int, **fields):
        with self.lock:
            self.awg[ch].update(fields)

    def awg_state(self, ch: int) -> dict:
        with self.lock:
            return dict(self.awg[ch])

    # -- 信号模型 ---------------------------------------------------------
    @staticmethod
    def _shape(func: str, x: float, duty: float, sym: float, arb=None) -> float:
        """单位幅度波形（-1..1），x 为周期内相位 0..1。arb：下载的任意波（-1..1 的列表）。"""
        if func == "USER" and arb:
            n = len(arb)
            pos = x * n
            i = int(pos) % n
            frac = pos - int(pos)
            return arb[i] + (arb[(i + 1) % n] - arb[i]) * frac
        if func == "SIN":
            return math.sin(2 * math.pi * x)
        if func in ("SQU", "PULS"):
            return 1.0 if x < duty / 100.0 else -1.0
        if func == "RAMP":
            s = min(max(sym / 100.0, 1e-6), 1 - 1e-6)
            return -1 + 2 * x / s if x < s else 1 - 2 * (x - s) / (1 - s)
        if func == "USER":   # 内置任意波：sinc
            u = (x - 0.5) * 12 * math.pi
            return math.sin(u) / u if u else 1.0
        return 0.0

    def _series(self, st: dict):
        """单位波形的傅里叶系数 [(k, a_k, phi_k)]，带缓存。"""
        arb = st.get("arb") if st["func"] == "USER" else None
        key = (st["func"], round(st["duty"], 3), round(st["symmetry"], 3), hash(tuple(arb)) if arb else None)
        if key in self._series_cache:
            return self._series_cache[key]
        if len(self._series_cache) > 32:
            self._series_cache.clear()
        m = 1024
        samples = [self._shape(st["func"], i / m, st["duty"], st["symmetry"], arb) for i in range(m)]
        dc = sum(samples) / m
        coeffs = []
        for k in range(1, HARMONICS + 1):
            re = sum(samples[i] * math.cos(2 * math.pi * k * i / m) for i in range(m)) * 2 / m
            im = sum(samples[i] * math.sin(2 * math.pi * k * i / m) for i in range(m)) * 2 / m
            amp = math.hypot(re, im)
            if amp > 1e-4:
                coeffs.append((k, amp, math.atan2(im, re)))
        self._series_cache[key] = (dc, coeffs)
        return dc, coeffs

    def awg_value(self, st: dict, t: float) -> float:
        if not st["output"]:
            return 0.0
        func = st["func"]
        if func == "DC":
            return st["offset"]
        if func == "NOIS":
            return st["offset"] + random.gauss(0, st["amp"] / 6)
        x = (t * st["freq"] + st["phase"] / 360.0) % 1.0
        return st["offset"] + st["amp"] / 2 * self._shape(func, x, st["duty"], st["symmetry"], st.get("arb"))

    def dut_value(self, st: dict, t: float) -> float:
        """RC 低通对信号源 CH1 的稳态响应。"""
        if not st["output"]:
            return 0.0
        func = st["func"]
        if func == "DC":
            return st["offset"]
        if func == "NOIS":
            return st["offset"] + random.gauss(0, st["amp"] / 6) * min(1.0, DUT_FC / 1e6)
        f = st["freq"]
        ph0 = 2 * math.pi * (t * f + st["phase"] / 360.0)
        if func == "SIN":
            r = f / DUT_FC
            g = 1 / math.sqrt(1 + r * r)
            return st["offset"] + st["amp"] / 2 * g * math.sin(ph0 - math.atan(r))
        dc, coeffs = self._series(st)
        acc = dc
        for k, a, phi in coeffs:
            r = k * f / DUT_FC
            g = 1 / math.sqrt(1 + r * r)
            if g * a < 2e-4:
                continue
            # 系数按 cos(kωt) 展开：x = Σ a·cos(kωt − φ)
            acc += a * g * math.cos(k * ph0 - phi - math.atan(r))
        return st["offset"] + st["amp"] / 2 * acc

    @staticmethod
    def uart_value(t: float) -> float:
        """UART 8N1 报文（空闲高电平 3.3 V，LSB 先发）。"""
        bit = int((t % UART_PERIOD) * UART_BAUD)
        frame, idx = divmod(bit, 10)
        if frame >= len(UART_TEXT) or idx == 9:
            return 3.3
        if idx == 0:
            return 0.0
        return 3.3 if (UART_TEXT[frame] >> (idx - 1)) & 1 else 0.0

    def scope_signal(self, ch: int, t: float) -> float:
        """示波器模拟器第 ch 通道在 t 时刻的输入电压。"""
        n = random.gauss(0, self.noise)
        fv = self.fixture_scope(ch) if self.fixture is not None else None
        if fv is not None:
            return fv + n
        if ch == 4:
            return (3.0 if (t * 1000.0) % 1.0 < 0.5 else 0.0) + n
        if ch == 3 and not (self.awg_present and self.awg[2]["output"]):
            return self.uart_value(t) + n
        if not self.awg_present:
            # 没接信号源时：C1 放一个 1 kHz 正弦，方便看界面
            if ch == 1:
                return math.sin(2 * math.pi * 1000 * t) + n
            return n
        with self.lock:
            s1, s2 = dict(self.awg[1]), dict(self.awg[2])
        if ch == 1:
            return self.awg_value(s1, t) + n
        if ch == 2:
            return self.dut_value(s1, t) + n
        return self.awg_value(s2, t) + n

    def channel_period(self, ch: int) -> float | None:
        if self.fixture is not None and ch in self.fixture.cfg.get("scope_map", {}):
            return None
        if ch == 4:
            return 1e-3
        if ch == 3 and not (self.awg_present and self.awg[2]["output"]):
            return UART_PERIOD
        if not self.awg_present:
            return 1e-3 if ch == 1 else None
        st = self.awg_state(1 if ch in (1, 2) else 2)
        if not st["output"] or st["func"] in ("DC", "NOIS") or st["freq"] <= 0:
            return None
        return 1.0 / st["freq"]


BENCH = Bench()
