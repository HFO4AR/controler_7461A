"""全景频谱扫描：步进本振，把每一步频谱中间一段拼起来，得到整个调谐范围（或自选范围）的频谱；可连续扫描。

每一步：
    本振设到步进中心 → 丢掉缓冲区里的旧数据 → 采一块 → Blackman 窗 FFT（avg 段平均）
    只保留中间 KEEP（75%）的频点：两边靠近抗混叠滤波器边沿，不平坦；中心直流（本振泄漏）用相邻频点代替

数据按「全分辨率网格」保存（每格 = 分辨率带宽 fs/N，全频段 1024 点时约 11.6 万格）：
    cur  最近一次扫描（连续扫描时逐步覆盖，未扫到的部分保留上一轮）
    hold 峰值保持   minh 最小保持（两者每一步都更新）   avg 平均（每次扫描完成后按 avg_sweeps 次滑动平均，dB 域）
    瀑布历史：每次扫描一行，0.5 dB 量化为 uint8，最多 WF_ROWS 行且不超过 WF_BYTES
网页按当前显示的频率窗口与像素宽度取数（view / waterfall），在服务端做峰值检波，
所以放大到任意窄的窗口都能看到全分辨率的细节，窄信号也不会因为抽点而丢失。
扫描期间固定手动增益（自动增益会让各步电平不可比），结束后恢复原参数。
"""

from __future__ import annotations

import base64
import logging
import math
import threading
import time
from collections import deque

from .base import InstrumentError

LOG = logging.getLogger("sdr")

SCAN_FS = 30.72e6
KEEP = 0.75
FFT_CHOICES = [256, 512, 1024, 2048, 4096]       # 分辨率带宽 = fs / N
MAX_OUT = 8000
MAX_COLS = 8192
WF_ROWS = 300
WF_BYTES = 48 << 20
WF_FLOOR, WF_STEP = -150.0, 0.5                  # 瀑布 uint8：dB = WF_FLOOR + 值 × WF_STEP
ENBW_BLACKMAN = 1.7268
TRACES = ("cur", "hold", "avg", "minh")
DEFAULTS = {"start": None, "stop": None, "fft": 1024, "gain": 40.0, "avg": 2, "avg_sweeps": 8}


def pool(a, i0: int, i1: int, cols: int, how: str = "max"):
    """a[i0:i1] 均分成 cols 段，每段取最大（或最小）值。cols ≥ 点数时原样返回。"""
    import numpy as np
    seg = a[i0:i1]
    n = len(seg)
    if n == 0:
        return seg[:0]
    if cols >= n:
        return seg.copy()
    edges = (np.arange(cols) * n // cols).astype(np.int64)
    f = np.minimum.reduceat if how == "min" else np.maximum.reduceat
    return f(seg, edges, axis=-1)


class SpectrumScan:
    def __init__(self, dev):
        self.dev = dev
        self.params = dict(DEFAULTS)
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state, self.message, self.progress = "idle", "", 0.0
        self.sweeps = 0
        self.sweep_time = None
        self.grid = None            # (start, stop, n, rbw)
        self.tr: dict = {}          # 全分辨率迹线
        self.n_avg = 0
        self.wf: deque = deque()    # [(t, uint8 ndarray)]
        self.wf_max = WF_ROWS
        self.continuous = False
        self._restore = None

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    # -- 参数 -------------------------------------------------------------
    def ranges(self):
        m = self.dev.meta()
        half = SCAN_FS * KEEP / 2
        return m["lo_range"], [m["lo_range"][0] - half, m["lo_range"][1] + half], m["gain_range"]

    def set_params(self, d: dict) -> dict:
        lo_range, full, (g0, g1) = self.ranges()
        p = dict(self.params)
        try:
            for k in ("start", "stop"):
                if k in d:
                    p[k] = float(d[k]) if d[k] is not None else None
            if d.get("fft") is not None:
                p["fft"] = int(d["fft"])
            if d.get("gain") is not None:
                p["gain"] = float(d["gain"])
            if d.get("avg") is not None:
                p["avg"] = int(d["avg"])
            if d.get("avg_sweeps") is not None:
                p["avg_sweeps"] = int(d["avg_sweeps"])
        except (TypeError, ValueError) as exc:
            raise InstrumentError("扫描参数必须是数字", "bad_request") from exc
        if p["fft"] not in FFT_CHOICES:
            raise InstrumentError(f"FFT 点数只能是 {FFT_CHOICES}", "bad_request")
        if not g0 <= p["gain"] <= g1:
            raise InstrumentError(f"增益超出范围（{g0:g} ~ {g1:g} dB）", "bad_request")
        if not 1 <= p["avg"] <= 16:
            raise InstrumentError("平均次数 1 ~ 16", "bad_request")
        if not 1 <= p["avg_sweeps"] <= 100:
            raise InstrumentError("迹线平均次数 1 ~ 100", "bad_request")
        s, e = self.span(p)
        if not full[0] - 1 <= s < e <= full[1] + 1:
            raise InstrumentError(f"扫描范围须在 {full[0] / 1e6:g} ~ {full[1] / 1e6:g} MHz 内，且终止大于起始", "bad_request")
        if e - s < 1e6:
            raise InstrumentError("扫描范围至少 1 MHz（更窄的直接用频谱看）", "bad_request")
        with self.lock:
            self.params = p
        return self.status()

    def span(self, p=None):
        """未设范围时为全频段：本振可调范围 ± 每步保留带宽的一半。"""
        p = p or self.params
        _, full, _ = self.ranges()
        s = p["start"] if p["start"] is not None else full[0]
        e = p["stop"] if p["stop"] is not None else full[1]
        return max(s, full[0]), min(e, full[1])

    def plan(self, p=None):
        s, e = self.span(p)
        lo_range, _, _ = self.ranges()
        step = SCAN_FS * KEEP
        n_steps = max(1, math.ceil((e - s) / step))
        if n_steps == 1:
            centers = [(s + e) / 2]
        else:                                                 # 首尾两步正好对齐范围两端
            centers = [s + step / 2 + (e - s - step) * i / (n_steps - 1) for i in range(n_steps)]
        centers = [min(max(c, lo_range[0]), lo_range[1]) for c in centers]
        return s, e, centers

    def status(self) -> dict:
        s, e, centers = self.plan()
        lo_range, full, _ = self.ranges()
        with self.lock:
            g = self.grid
            return {"state": self.state, "message": self.message, "progress": round(self.progress, 3),
                    "running": self.running, "continuous": self.continuous and self.running,
                    "sweeps": self.sweeps, "params": dict(self.params),
                    "span": [s, e], "full": full, "steps": len(centers), "rbw": SCAN_FS / self.params["fft"],
                    "fft_choices": FFT_CHOICES, "fs": SCAN_FS, "sweep_time": self.sweep_time,
                    "data": {"start": g[0], "stop": g[1], "n": g[2], "rbw": g[3], "rows": len(self.wf),
                             "avg_n": self.n_avg} if g else None}

    def emit_state(self):
        self.dev.emit("scan_state", self.status())

    # -- 控制 -------------------------------------------------------------
    def start(self, continuous=False):
        dev = self.dev
        dev._c()
        with dev.generator_lock, self.lock:
            if dev.vna is not None and dev.vna.running:
                raise InstrumentError("矢量网络分析仪正在扫频", "busy")
            if dev.tx_active():
                raise InstrumentError("TX 正在输出，请先停止信号发生器", "busy")
            if self.running:
                raise InstrumentError("正在扫描", "busy")
            self._stop.clear()
            self.continuous = bool(continuous)
            self.state, self.message, self.progress = "scanning", "准备中…", 0.0
            self.thread = threading.Thread(target=self._run, args=(bool(continuous),), name="sdr-scan", daemon=True)
            self.thread.start()
        self.emit_state()
        return self.status()

    def stop(self, wait=5.0):
        self._stop.set()
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(wait)
        return self.status()

    def reset_traces(self, which=None):
        """清除峰值 / 最小保持、平均（which=None 全部；可含 "wf" 清瀑布历史）。"""
        with self.lock:
            if not self.tr:
                return self.status()
            cur = self.tr["cur"]
            for k in which or ("hold", "minh", "avg", "wf"):
                if k == "wf":
                    self.wf.clear()
                elif k == "avg":
                    self.tr["avg"] = cur.copy()
                    self.n_avg = 1
                elif k in self.tr:
                    self.tr[k] = cur.copy()
        self.emit_state()
        return self.status()

    # -- 取数 -------------------------------------------------------------
    def _window(self, start, stop):
        s, e, n, rbw = self.grid
        start = s if start is None else max(s, float(start))
        stop = e if stop is None else min(e, float(stop))
        if stop <= start:
            raise InstrumentError("显示窗口无效", "bad_request")
        i0 = max(0, min(n - 1, int(math.floor((start - s) / rbw))))
        i1 = max(i0 + 1, min(n, int(math.ceil((stop - s) / rbw))))
        return i0, i1, s + i0 * rbw, s + i1 * rbw

    def view(self, start=None, stop=None, cols=1000, traces=("cur", "hold"), overview=0) -> dict:
        """频率窗口内的迹线（按 cols 峰值检波；最小保持取最小）与窗口统计。"""
        import numpy as np
        cols = max(16, min(MAX_COLS, int(cols)))
        with self.lock:
            if not self.grid:
                return {"start": None, "stop": None, "traces": {}, "sweeps": self.sweeps}
            s, e, n, rbw = self.grid
            i0, i1, f0, f1 = self._window(start, stop)
            out = {"start": f0, "stop": f1, "n_bins": i1 - i0, "rbw": rbw, "sweeps": self.sweeps,
                   "res": max(rbw, (f1 - f0) / cols), "traces": {}}
            for k in traces:
                if k in self.tr:
                    out["traces"][k] = _round(pool(self.tr[k], i0, i1, cols, "min" if k == "minh" else "max"))
            cur = self.tr["cur"][i0:i1]
            valid = cur > -199
            if valid.any():
                v = cur[valid]
                lin = np.power(10.0, v.astype(np.float64) / 10)
                out["stats"] = {"max": round(float(v.max()), 1),
                                "max_f": f0 + (int(np.argmax(np.where(valid, cur, -999))) + 0.5) * rbw,
                                "floor": round(float(np.median(v)), 1),
                                "power": round(float(10 * np.log10(lin.sum() / ENBW_BLACKMAN + 1e-30)), 1),
                                "coverage": round(float(valid.mean()), 3)}
            if overview:
                out["overview"] = {"start": s, "stop": e,
                                   "db": _round(pool(self.tr["hold" if "hold" in self.tr else "cur"], 0, n,
                                                     int(overview)))}
            return out

    def waterfall(self, start=None, stop=None, cols=800, rows=200) -> dict:
        """瀑布历史：最新一行在前，uint8（dB = floor + 值 × step），base64。"""
        import numpy as np
        cols = max(16, min(MAX_COLS, int(cols)))
        rows = max(1, min(WF_ROWS, int(rows)))
        with self.lock:
            if not self.grid or not self.wf:
                return {"rows": 0, "cols": 0, "data": "", "t": []}
            i0, i1, f0, f1 = self._window(start, stop)
            hist = list(self.wf)[-rows:][::-1]
            seg = np.stack([r[i0:i1] for _, r in hist])
            n = seg.shape[1]
            if cols < n:                                     # 一次对整块矩阵做峰值检波
                seg = np.maximum.reduceat(seg, (np.arange(cols) * n // cols).astype(np.int64), axis=1)
            mat = np.ascontiguousarray(seg, dtype=np.uint8)
            return {"rows": mat.shape[0], "cols": mat.shape[1], "start": f0, "stop": f1,
                    "floor": WF_FLOOR, "step": WF_STEP, "t": [round(t, 2) for t, _ in hist],
                    "data": base64.b64encode(mat.tobytes()).decode()}

    def export_csv(self, start=None, stop=None, name="") -> tuple[str, str]:
        """窗口内全分辨率数据：频率与四条迹线（dBFS）。"""
        import re as _re
        with self.lock:
            if not self.grid:
                raise InstrumentError("还没有扫描数据", "bad_request")
            s, e, n, rbw = self.grid
            i0, i1, f0, f1 = self._window(start, stop)
            if i1 - i0 > 2_000_000:
                raise InstrumentError("数据太多（超过 200 万点），请缩小频段", "bad_request")
            tr = {k: self.tr[k][i0:i1].copy() for k in TRACES}
            sweeps = self.sweeps
        fmt = (lambda v, lo=-199, hi=199: f"{v:.1f}" if lo < v < hi else "")
        rows = [f"# NanoSDR 全景扫描 {time.strftime('%Y-%m-%d %H:%M:%S')}  {name or ''}",
                f"# 范围 {f0 / 1e6:.6f}–{f1 / 1e6:.6f} MHz，分辨率 {rbw:.1f} Hz，扫描 {sweeps} 次，增益 {self.params['gain']:g} dB",
                "freq_hz,cur_dbfs,peak_hold_dbfs,avg_dbfs,min_hold_dbfs"]
        for i in range(i1 - i0):
            rows.append(f"{f0 + (i + 0.5) * rbw:.0f},{fmt(tr['cur'][i])},{fmt(tr['hold'][i])},"
                        f"{fmt(tr['avg'][i])},{fmt(tr['minh'][i])}")
        tag = _re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", name).strip("_") or f"{f0 / 1e6:.3f}-{f1 / 1e6:.3f}MHz"
        return f"scan_{tag}_{time.strftime('%Y%m%d_%H%M%S')}.csv", "\n".join(rows) + "\n"

    def result(self) -> dict:
        """兼容旧接口：整个范围的当前迹线（≤ MAX_OUT 点）。"""
        with self.lock:
            if not self.grid:
                return {"start": None, "stop": None, "db": [], "sweep": self.sweeps}
            s, e, n, rbw = self.grid
            db = pool(self.tr["cur"], 0, n, MAX_OUT)
            return {"start": s, "stop": e, "n": len(db), "db": _round(db), "sweep": self.sweeps, "rbw": rbw}

    # -- 扫描线程 ---------------------------------------------------------
    def _new_grid(self, s, e, rbw):
        import numpy as np
        n = int(math.ceil((e - s) / rbw))
        if self.grid and self.grid[2] == n and abs(self.grid[0] - s) < 1 and abs(self.grid[3] - rbw) < 1e-6:
            return                                                    # 同一网格：保留保持 / 平均 / 瀑布
        self.grid = (s, e, n, rbw)
        self.tr = {k: np.full(n, -200.0, dtype=np.float32) for k in TRACES}
        self.tr["minh"][:] = 200.0
        self.n_avg = 0
        self.wf.clear()
        self.wf_max = max(10, min(WF_ROWS, WF_BYTES // max(n, 1)))

    def _finish_sweep(self):
        import numpy as np
        cur = self.tr["cur"]
        k = min(self.n_avg + 1, int(self.params.get("avg_sweeps") or 8))
        self.tr["avg"] = np.where(self.tr["avg"] > -199, self.tr["avg"] + (cur - self.tr["avg"]) / k, cur)
        self.n_avg += 1
        row = np.clip(np.round((cur - WF_FLOOR) / WF_STEP), 0, 255).astype(np.uint8)
        self.wf.append((time.time(), row))
        while len(self.wf) > self.wf_max:
            self.wf.popleft()

    def _run(self, continuous):
        import numpy as np
        from .sdrdsp import spectrum_db
        dev = self.dev
        p = dict(self.params)
        s, e, centers = self.plan(p)
        nfft = int(p["fft"])
        rbw = SCAN_FS / nfft
        src = None
        try:
            dev.stream_stop()
            self._restore = dev.snapshot_rf()
            dev.apply({"fs": SCAN_FS, "rx_bw": SCAN_FS * 0.9, "gain_mode": "manual", "gain": p["gain"]})
            block = max(nfft * int(p["avg"]), 4096)
            src = dev.open_source(SCAN_FS, block=block, channels=1, buffers=2)
            discard = getattr(src, "kernel_buffers", 4) + 1
            k = np.arange(nfft)
            f_rel = (k - nfft / 2) * rbw                           # fftshift 后各频点相对本振
            keep = np.abs(f_rel) <= SCAN_FS * KEEP / 2 + rbw / 2
            dc = np.abs(f_rel) < rbw * 1.5
            dc_lo, dc_hi = int(np.argmax(dc)) - 1, len(dc) - int(np.argmax(dc[::-1]))
            off = dev.off
            with self.lock:
                self._new_grid(s, e, rbw)
                n = self.grid[2]
            while not self._stop.is_set():
                t0 = time.monotonic()
                with self.lock:
                    self.message = f"{'连续' if continuous else ''}扫描中（{len(centers)} 步，分辨率 {rbw / 1e3:g} kHz）"
                prev_hi, f_lo, t_emit = -1, None, time.monotonic()
                for i, c in enumerate(centers):
                    if self._stop.is_set():
                        break
                    dev.tune_rx(c + off)
                    for _ in range(discard):
                        src.read()
                    spec = spectrum_db(src.read(), nfft, int(p["avg"]))
                    spec[dc] = min(spec[dc_lo], spec[dc_hi])            # 直流：用两侧频点代替
                    fr = c + f_rel[keep]
                    idx = np.floor((fr - s) / rbw).astype(np.int64)
                    ok = (idx >= 0) & (idx < n)
                    if not ok.any():
                        continue
                    idx, v = idx[ok], spec[keep][ok]
                    a, b = int(idx.min()), int(idx.max())
                    seg = np.full(b - a + 1, -200.0, dtype=np.float32)
                    np.maximum.at(seg, idx - a, v)
                    with self.lock:
                        cur = self.tr["cur"]
                        ov = max(a, min(b, prev_hi) + 1) if prev_hi >= a else a   # 与上一步重叠的部分取最大
                        if ov > a:
                            np.maximum(cur[a:ov], seg[:ov - a], out=cur[a:ov])
                        cur[ov:b + 1] = seg[ov - a:]
                        c = cur[a:b + 1]                                       # 保持迹线逐步更新（扫描中即可看到）
                        np.maximum(self.tr["hold"][a:b + 1], c, out=self.tr["hold"][a:b + 1])
                        mh = self.tr["minh"][a:b + 1]
                        np.copyto(mh, np.minimum(mh, c), where=c > -199)
                    prev_hi = max(prev_hi, b)
                    f_lo = s + a * rbw if f_lo is None else min(f_lo, s + a * rbw)
                    self.progress = (i + 1) / len(centers)
                    now = time.monotonic()
                    if now - t_emit > 0.25 or i == len(centers) - 1:
                        dev.emit("scan_points", {"sweep": self.sweeps, "progress": round(self.progress, 3),
                                                 "f0": f_lo, "f1": s + (b + 1) * rbw, "step": i + 1,
                                                 "steps": len(centers)})
                        f_lo, t_emit = None, now
                if self._stop.is_set() and self.progress < 1:
                    break
                with self.lock:
                    self._finish_sweep()
                    self.sweeps += 1
                    self.sweep_time = round(time.monotonic() - t0, 2)
                    self.message = f"完成（{len(centers)} 步，用时 {self.sweep_time} s）" + ("，继续扫描…" if continuous else "")
                self.emit_state()
                if not continuous:
                    break
            with self.lock:
                self.state = "idle"
                if self._stop.is_set():
                    self.message = f"已停止（共 {self.sweeps} 次扫描）"
        except Exception as exc:  # noqa: BLE001
            LOG.exception("全景扫描失败")
            with self.lock:
                self.state, self.message = "error", f"扫描失败：{exc}"
        finally:
            if src is not None:
                try:
                    src.close()
                except Exception:  # noqa: BLE001
                    pass
            if self._restore:
                try:
                    self.dev.restore_rf(self._restore)
                except InstrumentError:
                    pass
                self._restore = None
            self.continuous = False
            self.emit_state()


def _round(a):
    return [round(float(v), 1) for v in a]
