"""软件无线电信号处理（numpy）：频谱、抽取滤波、FM/AM/SSB/CW 解调、实时数据流。

数据流（SdrStreamer）在后台线程里连续读取 IQ，按块处理后以二进制帧推给每个订阅者（网页）：
    帧头 8 字节：<B 类型><3 字节保留><I 负载长度>（小端）
    1 频谱  <d 本振 Hz><d 采样率><I 点数> + float32[点数]（dBFS，已 fftshift）
    2 波形  <d 采样率><I 点数> + int16[2×点数]（I/Q 交错，原始 12 位码值）
    3 音频  <I 采样率><I 点数> + int16[点数]
    4 状态  UTF-8 JSON
    5 音频（第二路）  格式同 3

第二路接收（两种，互斥）：
    带内第二路 vfo2：同一块 IQ 再用一个解调器，频率须在当前采样带宽内，两路真正同时（网页可左右声道分开）
    双频守候 DualWatch：本振在 A / B 两个频率间切换，静噪打开就停在该频率，信号消失 hang 秒后继续轮换；
                        可设优先频率（守在另一路时每隔 prio_interval 秒短暂回看）。两个频率可以相距很远，但不是同时。
"""

from __future__ import annotations

import json
import logging
import math
import queue
import struct
import threading
import time

try:
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
except ImportError:          # pragma: no cover - 由调用方给出中文提示
    np = None

LOG = logging.getLogger("sdr")

FRAME_SPEC, FRAME_TIME, FRAME_AUDIO, FRAME_STAT, FRAME_AUDIO2 = 1, 2, 3, 4, 5
WATCH_OFFSET = {"wfm": -250e3}               # 守候时监听频率相对本振的偏移（避开中心直流），其它 −200 kHz
MODES = {
    "off": "关闭", "wfm": "宽带 FM（广播）", "nfm": "窄带 FM（对讲）", "am": "AM（航空 / 中波）",
    "usb": "上边带 USB", "lsb": "下边带 LSB", "cw": "CW 等幅报",
}
DEFAULT_BW = {"wfm": 180e3, "nfm": 12.5e3, "am": 10e3, "usb": 2.8e3, "lsb": 2.8e3, "cw": 500.0}
BW_LIMITS = {"wfm": (20e3, 2e6), "nfm": (1e3, 2e6), "am": (500.0, 2e6), "usb": (100.0, 24e3),
             "lsb": (100.0, 24e3), "cw": (20.0, 5e3)}      # 自定义带宽范围；另受采样率限制（见 max_bw）
AUDIO_MAX_RATE = 96e3        # 浏览器 AudioBuffer 至少支持 8–96 kHz
STAGE1_RATE = 240e3          # 第一级抽取后的中间采样率（宽带 FM 在这一级解调）
AUDIO_RATE = 48e3
CW_PITCH = 700.0
FM_DEEMPH_US = 50.0          # 中国 / 欧洲调频广播去加重时间常数（浏览器端实现）


def require_numpy():
    if np is None:
        from .base import InstrumentError
        raise InstrumentError("缺少 numpy：请在项目虚拟环境里执行 pip install numpy", "unsupported")


def frame(kind: int, payload: bytes) -> bytes:
    return struct.pack("<B3xI", kind, len(payload)) + payload


def lowpass(ntaps: int, cutoff: float, fs: float):
    """Blackman 窗 sinc 低通，直流增益 1。"""
    ntaps = int(ntaps) | 1
    n = np.arange(ntaps) - (ntaps - 1) / 2
    fc = min(max(cutoff / fs, 1e-4), 0.499)
    h = 2 * fc * np.sinc(2 * fc * n) * np.blackman(ntaps)
    return (h / h.sum()).astype(np.float32)


class FirDecimator:
    """带状态的 FIR 滤波 + 整数倍抽取（块与块之间连续）。taps 可为实数或复数。"""

    def __init__(self, taps, decim: int = 1, complex_input: bool = True):
        self.D = max(1, int(decim))
        self.L = len(taps)
        cplx = complex_input or np.iscomplexobj(taps)
        self.dtype = np.complex64 if cplx else np.float32
        self.h = np.asarray(taps[::-1], dtype=np.complex64 if np.iscomplexobj(taps) else np.float32)
        self.buf = np.zeros(self.L - 1, dtype=self.dtype)
        self.phase = 0

    def __call__(self, x):
        xc = np.concatenate([self.buf, x.astype(self.dtype, copy=False)])
        n_avail = len(xc) - self.L + 1
        if n_avail <= self.phase:
            self.phase -= max(n_avail, 0)
            self.buf = xc[-(self.L - 1):] if self.L > 1 else xc[:0]
            return np.zeros(0, dtype=self.dtype)
        win = sliding_window_view(xc, self.L)[self.phase::self.D]
        y = win @ self.h
        self.phase = self.phase + len(win) * self.D - n_avail
        self.buf = xc[-(self.L - 1):] if self.L > 1 else xc[:0]
        return y.astype(self.dtype, copy=False)


class Mixer:
    """频移：x·exp(-j2πf·n/fs)，相位在块间连续。"""

    def __init__(self):
        self.phase = 0.0

    def __call__(self, x, f: float, fs: float):
        if not f:
            return x
        w = -2 * math.pi * f / fs
        ph = self.phase + w * np.arange(len(x))
        self.phase = (self.phase + w * len(x)) % (2 * math.pi)
        return (x * np.exp(1j * ph).astype(np.complex64)).astype(np.complex64)


def spectrum_db(x, size: int, avg: int = 4):
    """最后 avg 段（各 size 点）的平均功率谱，dBFS（满幅复正弦 = 0 dBFS），已 fftshift。"""
    size = int(size)
    k = max(1, min(int(avg), len(x) // size))
    if len(x) < size:
        x = np.concatenate([x, np.zeros(size - len(x), dtype=x.dtype)])
        k = 1
    segs = x[len(x) - k * size:].reshape(k, size)
    win = np.blackman(size).astype(np.float32)
    X = np.fft.fft(segs * win, axis=1)
    p = (np.abs(X) ** 2).mean(axis=0) / (win.sum() ** 2)
    return np.fft.fftshift(10 * np.log10(p + 1e-20)).astype(np.float32)


def max_bw(fs: float, mode: str) -> float:
    """当前采样率下该解调方式能用的最大信道带宽。"""
    lo, hi = BW_LIMITS.get(mode, (100.0, 250e3))
    return max(lo, min(hi, 0.8 * float(fs)))


def clamp_bw(bw, fs: float, mode: str) -> float:
    lo, _ = BW_LIMITS.get(mode, (100.0, 250e3))
    return float(min(max(bw or DEFAULT_BW.get(mode, 10e3), lo), max_bw(fs, mode)))


class Demodulator:
    """输入：本振为中心、采样率 fs 的 IQ 块（归一化到 ±1）；输出：音频 float32（±1）与信道电平 dBFS。

    抽取链按带宽自动选择：fs → fs1（≥ 240 kHz 且容得下信道）→ fs2（信道采样率，≥ 48 kHz）→ 音频（约 48 kHz）。
    带宽可在 BW_LIMITS 内任意设置，上限另受采样率限制（0.8·fs）。"""

    def __init__(self, fs: float, mode: str, offset: float = 0.0, bw: float | None = None,
                 squelch: float | None = None):
        self.fs, self.mode, self.offset = float(fs), mode, float(offset)
        self.bw = clamp_bw(bw, self.fs, mode)
        self.squelch = squelch
        self.mixer = Mixer()
        bw = self.bw
        need = {"wfm": 1.2 * bw, "usb": 2.4 * (bw + 200), "lsb": 2.4 * (bw + 200),
                "cw": 2.4 * (bw / 2 + CW_PITCH)}.get(mode, 1.25 * bw)        # 信道所需的最低采样率
        self.prev = None
        self.dc = 0.0
        self.agc = 1e-3
        self.dec3 = None
        if mode == "wfm":
            d1 = max(1, int(self.fs // max(STAGE1_RATE, need)))
            self.fs1 = self.fs / d1
            self.dec1 = FirDecimator(lowpass(max(31, 8 * d1 + 1), min(bw / 2 * 1.1, 0.45 * self.fs1), self.fs), d1)
            d2 = max(1, round(self.fs1 / AUDIO_RATE))
            self.audio_rate = self.fs1 / d2
            self.dec2 = FirDecimator(lowpass(8 * d2 + 1, min(15e3, 0.45 * self.audio_rate), self.fs1), d2,
                                     complex_input=False)
            self.chan = None
            return
        need = max(need, AUDIO_RATE)
        d1 = max(1, int(self.fs // max(STAGE1_RATE, need)))
        self.fs1 = self.fs / d1
        self.dec1 = FirDecimator(lowpass(max(31, 8 * d1 + 1), 0.4 * self.fs1, self.fs), d1)
        d2 = max(1, int(self.fs1 // need))
        self.fs2 = self.fs1 / d2
        self.dec2 = FirDecimator(lowpass(8 * d2 + 1, 0.4 * self.fs2, self.fs1), d2)
        n = 255 if mode in ("usb", "lsb", "cw") else 127
        h = lowpass(n, bw / 2, self.fs2).astype(np.complex64)
        center = {"usb": 200 + bw / 2, "lsb": -(200 + bw / 2), "cw": CW_PITCH}.get(mode, 0.0)
        if center:
            k = np.arange(n) - (n - 1) / 2
            h = (h * np.exp(2j * np.pi * center / self.fs2 * k)).astype(np.complex64)
        self.chan = FirDecimator(h, 1)
        self.bfo = Mixer() if mode == "cw" else None
        self.nfm_dev = max(5e3, 0.4 * bw)              # 窄带 FM 频偏归一化：默认 12.5 kHz 信道按 ±5 kHz
        d3 = max(1, round(self.fs2 / AUDIO_RATE)) if self.fs2 > AUDIO_MAX_RATE * 0.75 else 1
        self.audio_rate = self.fs2 / d3
        if d3 > 1:                                      # 宽信道：解调后再抽取到约 48 kHz 音频
            self.dec3 = FirDecimator(lowpass(8 * d3 + 1, min(20e3, 0.45 * self.audio_rate), self.fs2), d3,
                                     complex_input=False)

    def process(self, x):
        y = self.dec1(self.mixer(x, self.offset, self.fs))
        if self.mode == "wfm":
            level = float(10 * np.log10(np.mean(np.abs(y) ** 2) + 1e-20)) if len(y) else -200.0
            z = np.concatenate([[self.prev if self.prev is not None else (y[0] if len(y) else 0)], y])
            self.prev = y[-1] if len(y) else self.prev
            d = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32)
            d *= self.fs1 / (2 * np.pi * 75e3)                      # ±75 kHz 频偏 → ±1
            a = self.dec2(d)
        else:
            y = self.dec2(y)
            if self.bfo is not None:
                y = self.bfo(y, -CW_PITCH, self.fs2)                 # 载波移到 +700 Hz 成为可听音
            y = self.chan(y)
            level = float(10 * np.log10(np.mean(np.abs(y) ** 2) + 1e-20)) if len(y) else -200.0
            if self.mode == "nfm":
                z = np.concatenate([[self.prev if self.prev is not None else (y[0] if len(y) else 0)], y])
                self.prev = y[-1] if len(y) else self.prev
                a = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32) * (self.fs2 / (2 * np.pi * self.nfm_dev))
            elif self.mode == "am":
                env = np.abs(y).astype(np.float32)
                m = float(env.mean()) if len(env) else 0.0
                self.dc = m if self.dc == 0 else self.dc * 0.9 + m * 0.1
                a = (env - self.dc) / (self.dc + 1e-9) * 0.8
            else:                                                    # usb / lsb / cw
                a = y.real.astype(np.float32)
                pk = float(np.abs(a).max()) if len(a) else 0.0
                self.agc = max(pk, self.agc * 0.97 ** (len(a) / 480 + 1), 1e-5)
                a = a / self.agc * 0.6
            if self.dec3 is not None:
                a = self.dec3(a.astype(np.float32))
        if len(a) and self.mode in ("wfm", "nfm"):
            m = float(a.mean())
            self.dc = self.dc * 0.95 + m * 0.05
            a = a - self.dc
        if self.squelch is not None and level < self.squelch:
            a = np.zeros_like(a)
        return np.clip(a, -1.0, 1.0), level


class DualWatch:
    """双频守候状态机。每读一块调用 step()；retune(lo) 改本振；改频后丢 discard 块旧数据。

    状态：scan（无信号，驻留 dwell 秒后换另一路）→ hold（静噪打开，持续输出；信号消失 hang 秒后回到 scan）
          → peek（有优先频率时，守在另一路期间每隔 prio_interval 秒回看优先频率 peek 秒）"""

    def __init__(self, cfg: dict, retune, discard: int, clock=time.monotonic):
        self.ch = cfg["ch"]
        self.dwell = float(cfg.get("dwell", 0.2))
        self.hang = float(cfg.get("hang", 1.5))
        self.priority = cfg.get("priority")
        self.prio_interval = float(cfg.get("prio_interval", 2.0))
        self.peek = float(cfg.get("peek", 0.08))
        self.retune, self.discard, self.clock = retune, max(1, int(discard)), clock
        self.demods = [None, None]
        self.levels = [None, None]
        self.hits = [0, 0]
        self.switches = 0
        self.state = "scan"
        self.peek_from = None
        now = clock()
        self.last_active = now
        self.last_prio = now
        self.cur = 0
        self.lo = None
        self.tune(0)

    def lo_for(self, i):
        c = self.ch[i]
        off = WATCH_OFFSET.get(c["mode"], -200e3)
        return c["freq"] - off, off

    def tune(self, i):
        lo, _ = self.lo_for(i)
        self.retune(lo)
        if i != self.cur:
            self.switches += 1
        self.cur, self.lo = i, lo
        self.skip = self.discard
        self.t_on = self.clock()

    def step(self, x, fs: float):
        """→ (audio float32 或 None, 音频采样率)。None 表示这一块不出声（换频 / 丢旧数据 / 回看中）。"""
        if self.skip > 0:
            self.skip -= 1
            return None, None
        i, c = self.cur, self.ch[self.cur]
        d = self.demods[i]
        if d is None or d.fs != fs:
            d = self.demods[i] = Demodulator(fs, c["mode"], self.lo_for(i)[1], c.get("bw"), None)
        audio, level = d.process(x)
        self.levels[i] = round(level, 1)
        now = self.clock()
        active = level >= c["squelch"]
        if self.state == "peek":
            if active:
                self.state, self.last_active, self.peek_from = "hold", now, None
                self.hits[i] += 1
                return audio, d.audio_rate
            if now - self.t_on >= self.peek:
                back = self.peek_from
                self.state, self.peek_from, self.last_active = "hold", None, now
                self.tune(back)
            return None, None
        if self.state == "scan":
            if active:
                self.state, self.last_active = "hold", now
                self.hits[i] += 1
            elif now - self.t_on >= self.dwell:
                self.tune(1 - i)
                return None, None
            else:
                return None, None
        # hold
        if active:
            self.last_active = now
        elif now - self.last_active > self.hang:
            self.state = "scan"
            self.tune(1 - i)
            return None, None
        if self.priority is not None and i != self.priority and now - self.last_prio >= self.prio_interval:
            self.last_prio = now
            self.peek_from, self.state = i, "peek"
            self.tune(self.priority)
        return (audio if active else np.zeros_like(audio)), d.audio_rate

    def info(self) -> dict:
        c = self.ch[self.cur]
        return {"cur": "ab"[self.cur], "state": self.state, "freq": c["freq"], "mode": c["mode"],
                "levels": list(self.levels), "hits": list(self.hits), "switches": self.switches,
                "open": self.state == "hold"}


class SdrStreamer:
    """后台连续接收 + 处理 + 分发。source 需提供 read() → complex64 块（±1）与 close()。"""

    def __init__(self, open_source, get_rf, *, fft_size=2048, fps=20.0, retune=None):
        require_numpy()
        self.open_source = open_source       # (fs, **opts) → source
        self.get_rf = get_rf                 # () → {"lo", "fs"}
        self.retune = retune                 # (lo 射频) → None：双频守候改本振
        self.params = {"fft_size": fft_size, "fps": fps, "avg": 4, "time_points": 1024,
                       "mode": "off", "offset": 0.0, "bw": None, "squelch": None, "vfo2": None}
        self.watch_cfg = None                # 双频守候设置（网页线程写，接收线程读）
        self.watch: DualWatch | None = None
        self.watch_version = 0
        self.src_opts: dict = {}
        self.version = 0
        self.reopen = False
        self.subs: list[queue.Queue] = []
        self.sub_lock = threading.Lock()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.stats = {"rate": 0.0, "level": None, "blocks": 0, "error": "", "audio_rate": None,
                      "level2": None, "vfo2_err": None, "watch": None}

    def set_watch(self, cfg):
        """cfg=None 关闭。守候时改用小数据块和 2 个内核缓冲区，换频后的旧数据少。"""
        self.watch_cfg = cfg
        self.watch_version += 1
        self.src_opts = {"block": True, "buffers": 2} if cfg else {}
        self.reopen = True

    # -- 订阅 -------------------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=300)
        with self.sub_lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.sub_lock:
            if q in self.subs:
                self.subs.remove(q)
            return len(self.subs)

    @property
    def n_subs(self) -> int:
        with self.sub_lock:
            return len(self.subs)

    def _publish(self, data: bytes):
        with self.sub_lock:
            subs = list(self.subs)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(data)
                except (queue.Empty, queue.Full):
                    pass

    # -- 控制 -------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def set_params(self, **kw):
        self.params.update({k: v for k, v in kw.items() if k in self.params})
        self.version += 1

    def start(self):
        if self.running:
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._run, name="sdr-stream", daemon=True)
        self.thread.start()

    def stop(self, wait: float = 3.0):
        self._stop.set()
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(wait)
        self.thread = None
        with self.sub_lock:
            subs = list(self.subs)
        for q in subs:                        # 通知网页连接结束
            try:
                q.put_nowait(None)
            except queue.Full:
                pass

    # -- 主循环 -----------------------------------------------------------
    def _run(self):
        src = None
        demod = None
        demod_key = None
        demod2, key2 = None, None
        watch_ver = -1
        last_spec = 0.0
        last_stat = 0.0
        t_rate, n_rate = time.monotonic(), 0
        try:
            while not self._stop.is_set():
                rf = self.get_rf()
                fs, lo = float(rf["fs"]), float(rf["lo"])
                if src is None or self.reopen:
                    if src is not None:
                        src.close()
                    self.reopen = False
                    opts = dict(self.src_opts)
                    if opts.get("block"):
                        opts["block"] = 1 << max(12, min(16, int(math.log2(max(fs, 1) * 0.004))))   # 约 4 ms 一块
                    src = self.open_source(fs, **opts) if opts else self.open_source(fs)
                    demod, demod_key, demod2, key2 = None, None, None, None
                    watch_ver = -1
                if watch_ver != self.watch_version:              # 守候开 / 关 / 改设置
                    watch_ver = self.watch_version
                    cfg = self.watch_cfg
                    self.watch = DualWatch(cfg, self.retune, getattr(src, "kernel_buffers", 4) + 1) \
                        if cfg and self.retune else None
                    self.stats["watch"] = self.watch.info() if self.watch else None
                W = self.watch
                if W is not None:
                    lo = W.lo                                      # 这一块数据对应的本振
                x = src.read()
                if self._stop.is_set():
                    break
                n_rate += len(x)
                now = time.monotonic()
                p = self.params
                stale = W is not None and W.skip > 0             # 刚换频：这块可能还是旧频率的数据
                if not stale and now - last_spec >= 1.0 / max(1.0, float(p["fps"])):
                    last_spec = now
                    size = int(p["fft_size"])
                    spec = spectrum_db(x, size, int(p["avg"]))
                    self._publish(frame(FRAME_SPEC, struct.pack("<ddI", lo, fs, size) + spec.tobytes()))
                    tp = min(int(p["time_points"]), len(x))
                    raw = np.empty(2 * tp, dtype=np.int16)
                    seg = x[:tp] * 2048
                    raw[0::2] = np.clip(seg.real, -2048, 2047)
                    raw[1::2] = np.clip(seg.imag, -2048, 2047)
                    self._publish(frame(FRAME_TIME, struct.pack("<dI", fs, tp) + raw.tobytes()))
                key = (fs, p["mode"], self.version)
                if W is not None:                                   # 双频守候：音频来自当前守候的频率
                    demod, demod_key = None, None
                    audio, rate = W.step(x, fs)
                    self.stats["watch"] = W.info()
                    lv = W.levels[W.cur]
                    self.stats["level"] = lv
                    if audio is not None and len(audio):
                        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
                        self._publish(frame(FRAME_AUDIO, struct.pack("<II", int(round(rate)), len(pcm)) + pcm.tobytes()))
                elif p["mode"] != "off":
                    if demod is None or demod_key != key:
                        demod = Demodulator(fs, p["mode"], p["offset"], p["bw"], p["squelch"])
                        demod_key = key
                        self.stats["audio_rate"] = demod.audio_rate
                    audio, level = demod.process(x)
                    self.stats["level"] = round(level, 1)
                    if len(audio):
                        pcm = (audio * 32767).astype(np.int16)
                        self._publish(frame(FRAME_AUDIO, struct.pack("<II", int(round(demod.audio_rate)), len(pcm))
                                            + pcm.tobytes()))
                else:
                    demod, demod_key = None, None
                    self.stats["level"] = None
                v2 = p.get("vfo2")
                if v2 and W is None:                                # 带内第二路
                    off2 = float(v2["freq"]) - lo
                    if abs(off2) < fs / 2 * 0.9:
                        k2 = (fs, round(off2), v2["mode"], v2.get("bw"), v2.get("squelch"), self.version)
                        if demod2 is None or key2 != k2:
                            demod2, key2 = Demodulator(fs, v2["mode"], off2, v2.get("bw"), v2.get("squelch")), k2
                        a2, lv2 = demod2.process(x)
                        self.stats["level2"], self.stats["vfo2_err"] = round(lv2, 1), None
                        if len(a2):
                            pcm = (a2 * 32767).astype(np.int16)
                            self._publish(frame(FRAME_AUDIO2, struct.pack("<II", int(round(demod2.audio_rate)), len(pcm))
                                                + pcm.tobytes()))
                    else:
                        demod2, key2 = None, None
                        self.stats["level2"] = None
                        self.stats["vfo2_err"] = "第二路频率不在当前采样带宽内"
                else:
                    demod2, key2 = None, None
                    self.stats["level2"] = None
                    self.stats["vfo2_err"] = None
                if now - t_rate >= 1.0:
                    self.stats["rate"] = n_rate / (now - t_rate)
                    t_rate, n_rate = now, 0
                self.stats["blocks"] += 1
                if now - last_stat >= 0.5:
                    last_stat = now
                    self._publish(frame(FRAME_STAT, json.dumps(dict(self.stats, fs=fs, lo=lo, mode=p["mode"],
                                                                    offset=p["offset"]),
                                                               ensure_ascii=False).encode()))
        except Exception as exc:  # noqa: BLE001
            LOG.exception("SDR 数据流中断")
            self.stats["error"] = str(exc)
            self._publish(frame(FRAME_STAT, json.dumps({"error": f"数据流中断：{exc}"}, ensure_ascii=False).encode()))
        finally:
            if src is not None:
                try:
                    src.close()
                except Exception:  # noqa: BLE001
                    pass
