"""用 NanoSDR（AD936x）做的矢量网络分析仪：步进扫频、S21 传输 / S11 反射、校准、Touchstone 导出。

测量原理
    每个频点：收发本振同设为 f − f_IF，DDS 在 +f_IF 发单音，所以射频测试信号正好落在 f。
    接收一块 N 个采样（N = fs / 中频带宽，取 8 的整数倍，f_IF = fs/8 恰好整数个周期），
    与 exp(−j2π f_IF n/fs) 相关得到复幅度。直流（本振泄漏）与 −f_IF 镜像在整数周期内正交，不影响结果。

为什么需要参考通道
    AD936x 收发本振是两个独立的锁相环，每次改频后二者相位关系是随机的；DDS 与接收缓冲区的起点也不同步。
    所以单路接收只有幅度可信。矢量测量要在同一块数据里同时采参考：
        RX1 = 被测路径（S21：DUT 输出；S11：定向耦合器 / 回波损耗电桥的耦合口）
        RX2 = 参考（TX 经功分器 / 耦合器取一部分）
    比值 RX1 / RX2 消掉本振相位、DDS 相位与发射功率漂移。固件须为 2R2T 模式（板子要引出 RX2）。
    没有 RX2 时自动退化为标量网络分析仪（只给幅度、驻波比、回波损耗）。

校准
    S11：开路 / 短路 / 负载三项误差模型（e00 方向性、e11 源匹配、e10e01 反射跟踪），标准件按理想值；
         只测开路（或开路 + 短路）时为响应校准。标量模式用开路 / 短路平均作 0 dB 参考。
    S21：直通响应校准，可加隔离（两端各接负载）。
    校准记录频点与设置；之后改变扫频范围或点数时在校准范围内插值误差项，改变功率 / 增益 / 中频带宽则需重新校准。
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time

from .base import InstrumentError

LOG = logging.getLogger("vna")

VNA_FS = 3.0e6                  # 扫频时的采样率（f_IF = fs/8 = 375 kHz）
IFBW_CHOICES = [100, 300, 1000, 3000, 10000, 30000]
MAX_POINTS = 1601
CAL_STANDARDS = {"s11": ("open", "short", "load"), "s21": ("thru", "isolation")}
STD_LABEL = {"open": "开路", "short": "短路", "load": "负载", "thru": "直通", "isolation": "隔离"}
SIG_KEYS = ("ifbw", "tx_atten", "scale_db", "rx_gain", "ref_gain", "vector")
DEFAULTS = {"mode": "s21", "start": 400e6, "stop": 2.5e9, "points": 201, "ifbw": 1000, "tx_atten": 10.0,
            "scale_db": -10.0, "rx_gain": 30.0, "ref_gain": 20.0, "avg": 1, "settle": 1, "ref": "auto",
            "z0": 50.0}


def _np():
    import numpy as np
    return np


def block_size(fs: float, ifbw: float) -> int:
    n = int(round(fs / max(float(ifbw), 1.0) / 8)) * 8
    return max(512, min(n, 1 << 18))


def tone_amplitude(x, fs: float, f_if: float):
    """复幅度：x 与 exp(+j2π f_IF n/fs) 的相关（f_IF 在块内为整数周期时直流、镜像均正交）。"""
    np = _np()
    n = x.shape[-1]
    lo = np.exp(-2j * np.pi * f_if / fs * np.arange(n)).astype(np.complex64)
    return (x * lo).mean(axis=-1)


# ---------------------------------------------------------------------------
# 校准数学（逐频点，numpy 复数数组）
# ---------------------------------------------------------------------------
def s11_terms(o=None, s=None, l=None):
    """→ (e00, e11, er)；缺项时给响应校准。"""
    np = _np()
    if o is not None and s is not None and l is not None:
        a, b = o - l, s - l
        den = np.where(np.abs(a - b) < 1e-15, 1e-15, a - b)
        e11 = (a + b) / den
        return l, e11, a * (1 - e11)
    zero = np.zeros_like(o if o is not None else s)
    if o is not None and s is not None:
        return (l if l is not None else zero), zero, (o - s) / 2
    if o is not None:
        return (l if l is not None else zero), zero, o - (l if l is not None else 0)
    if s is not None:
        return (l if l is not None else zero), zero, -(s - (l if l is not None else 0))
    raise InstrumentError("S11 校准至少要测开路或短路", "bad_request")


def correct_s11(m, terms):
    np = _np()
    e00, e11, er = terms
    d = m - e00
    den = er + e11 * d
    return d / np.where(np.abs(den) < 1e-15, 1e-15, den)


def correct_s21(m, thru, iso=None):
    np = _np()
    if iso is None:
        iso = 0
    den = thru - iso
    return (m - iso) / np.where(np.abs(den) < 1e-15, 1e-15, den)


def _interp_complex(f_new, f_old, y):
    np = _np()
    return np.interp(f_new, f_old, y.real) + 1j * np.interp(f_new, f_old, y.imag)


# ---------------------------------------------------------------------------
# Touchstone
# ---------------------------------------------------------------------------
def touchstone(freqs, s, mode: str, z0: float = 50.0, vector: bool = True, comment: str = "") -> str:
    np = _np()
    lines = [f"! NanoSDR VNA {time.strftime('%Y-%m-%d %H:%M:%S')}", f"! {comment}" if comment else "!"]
    if not vector:
        lines.append("! 标量测量：只有幅度，相位记为 0")
    lines.append(f"# Hz S RI R {z0:g}")
    for f, v in zip(freqs, s):
        v = complex(v) if vector else complex(abs(v))
        if mode == "s11":
            lines.append(f"{f:.0f} {v.real:.6e} {v.imag:.6e}")
        else:      # 2 端口：只测了 S21，其余记 0（S12 按互易取 S21）
            lines.append(f"{f:.0f} 0 0 {v.real:.6e} {v.imag:.6e} {v.real:.6e} {v.imag:.6e} 0 0")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 扫频引擎
# ---------------------------------------------------------------------------
class VNA:
    def __init__(self, dev):
        self.dev = dev
        self.params = dict(DEFAULTS)
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "idle"             # idle / sweeping / error
        self.message = ""
        self.progress = 0.0
        self.sweeps = 0
        self.freqs = None
        self.raw = None                 # 每点原始比值（复数）
        self.flags = None               # 0 正常 1 过载 2 参考太弱
        self.trace_params: dict = {}
        self.trace_complete = False
        self.trace_vector = False
        self.trace_sim = False
        self.cal: dict = {"s11": {}, "s21": {}}
        self._restore = None
        self._load_cal()

    # -- 参数 -------------------------------------------------------------
    def rx2(self) -> bool:
        return self.dev.rx_channels() >= 2

    def vector_for(self, p=None) -> bool:
        p = p or self.params
        return p["ref"] != "none" and self.rx2()

    def meta(self) -> dict:
        m = self.dev.meta()
        lo0, lo1 = m["lo_range_hw"]
        f_if = VNA_FS / 8
        return {"f_range": [lo0 + f_if, lo1 + f_if], "ifbw_choices": IFBW_CHOICES, "max_points": MAX_POINTS,
                "rx2": self.rx2(), "fs": VNA_FS, "f_if": f_if, "standards": CAL_STANDARDS, "std_label": STD_LABEL,
                "gain_range": m["gain_range"]}

    def set_params(self, d: dict) -> dict:
        p = dict(self.params)
        meta = self.meta()

        def num(key, lo, hi, label, cast=float):
            try:
                v = cast(float(d[key]))
            except (TypeError, ValueError) as exc:
                raise InstrumentError(f"{label}必须是数字", "bad_request") from exc
            if not lo <= v <= hi:
                raise InstrumentError(f"{label}超出范围（{lo:g} ~ {hi:g}）", "bad_request")
            return v

        f0, f1 = meta["f_range"]
        for k, label in (("start", "起始频率"), ("stop", "终止频率")):
            if d.get(k) is not None:
                p[k] = num(k, f0, f1, label)
        if p["stop"] <= p["start"]:
            raise InstrumentError("终止频率必须大于起始频率", "bad_request")
        if d.get("points") is not None:
            p["points"] = num("points", 2, MAX_POINTS, "点数", int)
        if d.get("ifbw") is not None:
            p["ifbw"] = num("ifbw", 10, 100e3, "中频带宽")
        if d.get("tx_atten") is not None:
            p["tx_atten"] = round(num("tx_atten", 0, 89.75, "发射衰减") * 4) / 4
        if d.get("scale_db") is not None:
            p["scale_db"] = num("scale_db", -60, 0, "发射幅度")
        g0, g1 = meta["gain_range"]
        for k, label in (("rx_gain", "接收增益"), ("ref_gain", "参考通道增益")):
            if d.get(k) is not None:
                p[k] = num(k, g0, g1, label)
        if d.get("avg") is not None:
            p["avg"] = num("avg", 1, 64, "平均次数", int)
        if d.get("settle") is not None:
            p["settle"] = num("settle", 0, 20, "稳定块数", int)
        if d.get("z0") is not None:
            p["z0"] = num("z0", 1, 1000, "特性阻抗")
        if d.get("mode"):
            if d["mode"] not in CAL_STANDARDS:
                raise InstrumentError("测量只能是 s11 或 s21", "bad_request")
            p["mode"] = d["mode"]
        if d.get("ref"):
            if d["ref"] not in ("auto", "rx2", "none"):
                raise InstrumentError("参考只能是 auto / rx2 / none", "bad_request")
            if d["ref"] == "rx2" and not self.rx2():
                raise InstrumentError("设备只有一路接收：要做矢量测量须把固件切到 2R2T 并接好 RX2 参考", "bad_request")
            p["ref"] = d["ref"]
        with self.lock:
            self.params = p
        return self.status()

    def freq_grid(self, p=None):
        np = _np()
        p = p or self.params
        return np.linspace(p["start"], p["stop"], int(p["points"]))

    def signature(self, p=None) -> dict:
        p = p or self.params
        sig = {k: p[k] for k in SIG_KEYS if k != "vector"}
        sig["vector"] = self.vector_for(p)
        if not sig["vector"]:
            sig.pop("ref_gain")
        return sig

    # -- 状态 -------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def cal_status(self, mode=None) -> dict:
        mode = mode or self.params["mode"]
        sig = self.signature()
        f = self.freq_grid()
        out = {}
        for name in CAL_STANDARDS[mode]:
            c = self.cal[mode].get(name)
            if not c:
                out[name] = {"state": "none"}
                continue
            same = c["sig"] == sig
            cover = c["f"][0] <= f[0] + 1 and c["f"][-1] >= f[-1] - 1
            exact = same and len(c["f"]) == len(f) and abs(c["f"][0] - f[0]) < 1 and abs(c["f"][-1] - f[-1]) < 1
            out[name] = {"state": "ok" if exact else "interp" if same and cover else "stale",
                         "t": c.get("t"), "points": len(c["f"]),
                         "range": [c["f"][0], c["f"][-1]]}
        return out

    def status(self) -> dict:
        with self.lock:
            return {"state": self.state, "message": self.message, "progress": round(self.progress, 3),
                    "running": self.running, "sweeps": self.sweeps, "params": dict(self.params),
                    "vector": self.vector_for(), "rx2": self.rx2(), "cal": self.cal_status(),
                    "cal_applied": self.cal_kind(), "block": block_size(VNA_FS, self.params["ifbw"])}

    def emit_state(self):
        self.dev.emit("vna_state", self.status())

    # -- 校准 -------------------------------------------------------------
    def _cal_arrays(self, mode, freqs):
        """当前设置可用的标准件数据（插值到 freqs），{name: complex ndarray}。"""
        np = _np()
        sig = self.signature()
        out = {}
        for name, c in self.cal[mode].items():
            if c["sig"] != sig or c["f"][0] > freqs[0] + 1 or c["f"][-1] < freqs[-1] - 1:
                continue
            y = np.asarray(c["re"]) + 1j * np.asarray(c["im"])
            f_old = np.asarray(c["f"])
            out[name] = y if len(f_old) == len(freqs) and np.allclose(f_old, freqs, atol=1) else \
                _interp_complex(freqs, f_old, y)
        return out

    def cal_kind(self, mode=None) -> str | None:
        mode = mode or self.params["mode"]
        have = set(self._cal_arrays(mode, self.freq_grid()))
        if mode == "s11":
            if {"open", "short", "load"} <= have:
                return "SOL 三项" if self.vector_for() else "开路 / 短路平均（标量）"
            if "open" in have or "short" in have:
                return "响应（反射）"
            return None
        if "thru" in have:
            return "直通 + 隔离" if "isolation" in have else "直通响应"
        return None

    def corrected(self, raw=None, freqs=None, params=None):
        np = _np()
        p = params or self.trace_params or self.params
        mode = p["mode"]
        raw = self.raw if raw is None else raw
        freqs = self.freqs if freqs is None else freqs
        if raw is None:
            return None, None
        if p != self.params:            # 迹线来自旧设置：不套用当前校准
            return raw, None
        cal = self._cal_arrays(mode, freqs)
        vec = self.vector_for(p)
        if mode == "s21" and "thru" in cal:
            if vec:
                return correct_s21(raw, cal["thru"], cal.get("isolation")), self.cal_kind(mode)
            return np.abs(raw) / np.maximum(np.abs(cal["thru"]), 1e-12), self.cal_kind(mode)
        if mode == "s11" and ("open" in cal or "short" in cal):
            if vec:
                return correct_s11(raw, s11_terms(cal.get("open"), cal.get("short"), cal.get("load"))), \
                    self.cal_kind(mode)
            refs = [np.abs(cal[k]) for k in ("open", "short") if k in cal]
            return np.abs(raw) / np.maximum(sum(refs) / len(refs), 1e-12), self.cal_kind(mode)
        return raw, None

    def clear_cal(self, mode=None, name=None):
        with self.lock:
            for m in ([mode] if mode else list(self.cal)):
                if name:
                    self.cal[m].pop(name, None)
                else:
                    self.cal[m] = {}
            self._save_cal()
        self.emit_state()
        return self.status()

    def _cal_file(self):
        d = getattr(self.dev, "data_dir", None)
        return os.path.join(str(d), "sdr", "vna_cal.json") if d is not None else None

    def _load_cal(self):
        path = self._cal_file()
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for m in CAL_STANDARDS:
                if isinstance(data.get(m), dict):
                    self.cal[m] = {k: v for k, v in data[m].items() if k in CAL_STANDARDS[m]}
            if isinstance(data.get("params"), dict):
                self.params.update({k: v for k, v in data["params"].items() if k in DEFAULTS})
        except (OSError, ValueError, TypeError):
            LOG.warning("VNA 校准文件无法读取：%s", path)

    def _save_cal(self):
        path = self._cal_file()
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"cal": 1, "params": self.params, **self.cal}, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            LOG.exception("保存 VNA 校准失败")

    # -- 扫频 -------------------------------------------------------------
    def start(self, continuous=False, cal: str | None = None):
        dev = self.dev
        dev.require_tx()
        mode = self.params["mode"]
        if cal and cal not in CAL_STANDARDS[mode]:
            raise InstrumentError(f"{mode.upper()} 没有标准件 {cal}", "bad_request")
        if self.params["ref"] == "rx2" and not self.rx2():
            raise InstrumentError("设备只有一路接收，无法用 RX2 作参考", "bad_request")
        with dev.generator_lock, self.lock:
            dev.require_tx()
            if dev.scan is not None and dev.scan.running:
                raise InstrumentError("全景扫描进行中，先停止", "busy")
            if dev.tx_active() and not self.running:
                raise InstrumentError("TX 正在输出，请先停止信号发生器", "busy")
            if self.running:
                raise InstrumentError("正在扫频", "busy")
            self._stop.clear()
            self.state, self.message, self.progress = "sweeping", "准备中…", 0.0
            self.thread = threading.Thread(target=self._run, args=(bool(continuous) and not cal, cal),
                                           name="sdr-vna", daemon=True)
            self.thread.start()
        self.emit_state()
        return self.status()

    def stop(self, wait=5.0):
        self._stop.set()
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(wait)
        return self.status()

    def _prepare(self, p):
        dev = self.dev
        dev.stream_stop()
        self._restore = dev.snapshot_rf()
        vec = self.vector_for(p)
        f_if = VNA_FS / 8
        dev.apply({"fs": VNA_FS, "rx_bw": 1.0e6, "tx_bw": 1.0e6, "gain_mode": "manual", "gain": p["rx_gain"],
                   "tx_atten": p["tx_atten"]})
        if vec:
            dev.set_rx2_gain(p["ref_gain"])
        dev.set_dds({"on": True, "freq": f_if, "scale_db": p["scale_db"]})
        n = block_size(VNA_FS, p["ifbw"])
        src = dev.open_source(VNA_FS, block=n, channels=2 if vec else 1, buffers=2)
        return src, n, f_if, vec

    def _cleanup(self, src):
        dev = self.dev
        if src is not None:
            try:
                src.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            dev.tx_off()
        except InstrumentError:
            pass
        if self._restore:
            try:
                dev.restore_rf(self._restore)
            except InstrumentError:
                pass
            self._restore = None

    def _run(self, continuous, cal_name):
        np = _np()
        dev = self.dev
        p = dict(self.params)
        freqs = self.freq_grid(p)
        npts = len(freqs)
        src = None
        try:
            src, n, f_if, vec = self._prepare(p)
            discard = getattr(src, "kernel_buffers", 4) + int(p["settle"])
            while not self._stop.is_set():
                raw = np.zeros(npts, dtype=np.complex128)
                flags = np.zeros(npts, dtype=np.int8)
                with self.lock:
                    if not cal_name:
                        self.freqs, self.raw, self.flags, self.trace_params = freqs, raw, flags, p
                        self.trace_complete = False
                        self.trace_vector = vec
                        self.trace_sim = dev.conn.get("type") == "sim"
                    self.progress = 0.0
                    self.message = f"标准件：{STD_LABEL[cal_name]}" if cal_name else "扫频中"
                sent, t_emit = 0, time.monotonic()
                for i, f in enumerate(freqs):
                    if self._stop.is_set():
                        break
                    dev.tune_pair(f - f_if)
                    for _ in range(discard):
                        src.read()
                    acc = 0j
                    flag = 0
                    for _ in range(int(p["avg"])):
                        x = src.read()
                        if float(max(np.abs(x.real).max(), np.abs(x.imag).max())) > 0.97:
                            flag = 1
                        a = tone_amplitude(x, VNA_FS, f_if)
                        if vec:
                            meas, ref = complex(a[0]), complex(a[1])
                            if abs(ref) < 2e-4:
                                flag = flag or 2
                            acc += meas / ref if abs(ref) > 1e-9 else 0j
                        else:
                            acc += abs(complex(a))
                    raw[i] = acc / int(p["avg"])
                    flags[i] = flag
                    self.progress = (i + 1) / npts
                    now = time.monotonic()
                    if not cal_name and (now - t_emit > 0.25 or i == npts - 1):
                        self._emit_points(sent, i + 1, freqs, raw, flags, p)
                        sent, t_emit = i + 1, now
                if self._stop.is_set() and self.progress < 1:
                    break
                with self.lock:
                    self.sweeps += 1
                    if cal_name:
                        self.cal[p["mode"]][cal_name] = {
                            "sig": self.signature(p), "f": [float(v) for v in freqs],
                            "re": [float(v) for v in raw.real], "im": [float(v) for v in raw.imag],
                            "t": time.time(), "overload": int((flags == 1).sum())}
                        self._save_cal()
                        self.message = f"已测 {STD_LABEL[cal_name]}"
                    else:
                        self.trace_complete = True
                        bad = int((flags == 1).sum())
                        weak = int((flags == 2).sum())
                        self.message = "完成" + (f"；{bad} 点过载，加大发射衰减或降低接收增益" if bad else "") + \
                            (f"；{weak} 点参考太弱" if weak else "")
                if not continuous:
                    break
            with self.lock:
                self.state = "idle"
                if self._stop.is_set() and self.progress < 1:
                    self.message = "已停止"
        except Exception as exc:  # noqa: BLE001
            LOG.exception("VNA 扫频失败")
            with self.lock:
                self.state, self.message = "error", f"扫频失败：{exc}"
        finally:
            self._cleanup(src)
            self.emit_state()

    def _emit_points(self, i0, i1, freqs, raw, flags, p):
        corr, _ = self.corrected(raw[i0:i1], freqs[i0:i1], p)
        self.dev.emit("vna_points", {"sweep": self.sweeps, "i0": int(i0), "n": int(len(freqs)),
                                     **_pack(corr), "flags": [int(v) for v in flags[i0:i1]],
                                     "progress": round(self.progress, 3)})

    # -- 结果 -------------------------------------------------------------
    def trace(self) -> dict:
        with self.lock:
            if self.raw is None:
                return {"f": [], "s": None, "raw": None, "cal_applied": None, "params": dict(self.params),
                        "vector": self.vector_for()}
            corr, kind = self.corrected()
            p = self.trace_params
            return {"f": [float(v) for v in self.freqs], "s": _pack(corr), "raw": _pack(self.raw),
                    "flags": [int(v) for v in self.flags], "cal_applied": kind, "params": dict(p),
                    "vector": self.trace_vector, "sweep": self.sweeps,
                    "complete": self.trace_complete, "sim": self.trace_sim}

    def export(self, fmt: str) -> tuple[str, str]:
        np = _np()
        with self.lock:
            if self.raw is None:
                raise InstrumentError("还没有扫频数据", "bad_request")
            corr, kind = self.corrected()
            p, freqs = self.trace_params, self.freqs
            vec = self.vector_for(p)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        comment = (f"{p['mode'].upper()} 校准：{kind or '未校准'}；IFBW {p['ifbw']:g} Hz；"
                   f"发射 {p['scale_db']:g} dBFS / 衰减 {p['tx_atten']:g} dB；接收增益 {p['rx_gain']:g} dB")
        if fmt in ("s1p", "s2p", "touchstone"):
            ext = "s1p" if p["mode"] == "s11" else "s2p"
            return f"vna_{p['mode']}_{stamp}.{ext}", touchstone(freqs, corr, p["mode"], p["z0"], vec, comment)
        if fmt == "csv":
            rows = ["freq_hz,mag_db,phase_deg,re,im,flag"]
            for f, v, fl in zip(freqs, corr, self.flags):
                v = complex(v)
                mag = 20 * math.log10(max(abs(v), 1e-12))
                ph = f"{math.degrees(np.angle(v)):.3f}" if vec else ""
                rows.append(f"{f:.0f},{mag:.4f},{ph},{v.real:.6e},{v.imag:.6e},{int(fl)}")
            return f"vna_{p['mode']}_{stamp}.csv", "\n".join(rows) + "\n"
        raise InstrumentError("导出格式只能是 touchstone / csv", "bad_request")


def _pack(z):
    np = _np()
    if z is None:
        return None
    z = np.asarray(z)
    return {"re": [round(float(v), 7) for v in z.real], "im": [round(float(v), 7) for v in z.imag]}
