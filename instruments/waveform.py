"""波形测量算法（纯 Python，无 numpy 依赖）。

measure()  —— 示波器常用测量项：最大/最小/峰峰/平均/RMS/AC RMS/顶/底/幅度/频率/周期/占空比/
              正负脉宽/上升/下降时间/过冲
tone()     —— 已知频率的单频 DFT：幅度、相位、直流分量（用于波特图 / 相位差）
"""

from __future__ import annotations

import math

MEASURE_ITEMS = [
    # key, 中文名, 单位
    ("pkpk", "峰峰值", "V"),
    ("max", "最大值", "V"),
    ("min", "最小值", "V"),
    ("ampl", "幅度", "V"),
    ("top", "顶端值", "V"),
    ("base", "底端值", "V"),
    ("mean", "平均值", "V"),
    ("rms", "均方根", "V"),
    ("crms", "AC 均方根", "V"),
    ("freq", "频率", "Hz"),
    ("period", "周期", "s"),
    ("duty", "正占空比", "%"),
    ("pwid", "正脉宽", "s"),
    ("nwid", "负脉宽", "s"),
    ("rise", "上升时间", "s"),
    ("fall", "下降时间", "s"),
    ("overshoot", "过冲", "%"),
]
MEASURE_KEYS = [k for k, _, _ in MEASURE_ITEMS]
MEASURE_META = {k: {"label": label, "unit": unit} for k, label, unit in MEASURE_ITEMS}

# 软件测量项 → 鼎阳 :MEASure:SIMPle:VALue? 参数名
SIGLENT_ITEM = {
    "pkpk": "PKPK", "max": "MAX", "min": "MIN", "ampl": "AMPL", "top": "TOP", "base": "BASE",
    "mean": "MEAN", "rms": "RMS", "crms": "CRMS", "freq": "FREQ", "period": "PER",
    "duty": "DUTY", "pwid": "PWID", "nwid": "NWID", "rise": "RISE", "fall": "FALL",
    "overshoot": "OVSP",
}


def _crossings(v: list, level: float, hyst: float):
    """返回 (上升沿时刻列表, 下降沿时刻列表)，单位为采样点（线性插值），带迟滞。"""
    rising, falling = [], []
    hi, lo = level + hyst, level - hyst
    st = None
    for i, x in enumerate(v):
        if st is None:
            st = x > level
            continue
        if not st and x >= hi:
            # 回溯到穿越 level 的位置
            j = i
            while j > 0 and v[j - 1] >= level:
                j -= 1
            if j > 0:
                a, b = v[j - 1], v[j]
                frac = (level - a) / (b - a) if b != a else 0.0
                rising.append(j - 1 + frac)
            st = True
        elif st and x <= lo:
            j = i
            while j > 0 and v[j - 1] <= level:
                j -= 1
            if j > 0:
                a, b = v[j - 1], v[j]
                frac = (a - level) / (a - b) if b != a else 0.0
                falling.append(j - 1 + frac)
            st = False
    return rising, falling


def _edge_time(v: list, start: float, lo: float, hi: float, rising: bool) -> float | None:
    """从边沿中点向两侧找 lo/hi 穿越，返回 10%-90% 时间（采样点数）。"""
    i0 = int(start)
    n = len(v)
    if rising:
        a = i0
        while a > 0 and v[a] > lo:
            a -= 1
        b = i0
        while b < n - 1 and v[b] < hi:
            b += 1
        if v[a] > lo or v[b] < hi:
            return None
    else:
        a = i0
        while a > 0 and v[a] < hi:
            a -= 1
        b = i0
        while b < n - 1 and v[b] > lo:
            b += 1
        if v[a] < hi or v[b] > lo:
            return None
    return float(b - a)


def measure(volts: list, dt: float, min_swing: float = 0.0) -> dict:
    """计算全部软件测量项；无法确定的项返回 None。

    min_swing：峰峰值低于它时视为噪声，不计算频率/脉宽等时间类测量项
    （示波器上通常取 0.4 格对应的电压）。
    """
    out = {k: None for k in MEASURE_KEYS}
    n = len(volts)
    if n < 2 or dt <= 0:
        return out
    vmax, vmin = max(volts), min(volts)
    mean = sum(volts) / n
    rms = math.sqrt(sum(x * x for x in volts) / n)
    crms = math.sqrt(max(0.0, sum((x - mean) ** 2 for x in volts) / n))
    pkpk = vmax - vmin
    out.update(max=vmax, min=vmin, pkpk=pkpk, mean=mean, rms=rms, crms=crms)
    if pkpk <= 0:
        out.update(top=vmax, base=vmin, ampl=0.0)
        return out
    # 顶/底：直方图众数法（两半各取出现最多的电平），对方波/脉冲更接近示波器结果
    bins = 128
    hist = [0] * bins
    scale = (bins - 1) / pkpk
    for x in volts:
        hist[int((x - vmin) * scale)] += 1
    half = bins // 2
    lo_bin = max(range(0, half), key=lambda i: hist[i])
    hi_bin = max(range(half, bins), key=lambda i: hist[i])
    flat = hist[lo_bin] > n * 0.05 and hist[hi_bin] > n * 0.05
    top = vmin + hi_bin / scale if flat else vmax
    base = vmin + lo_bin / scale if flat else vmin
    ampl = top - base
    out.update(top=top, base=base, ampl=ampl)
    if pkpk < min_swing:
        return out
    if ampl > 0 and flat:
        out["overshoot"] = max(0.0, (vmax - top) / ampl * 100.0)
    mid = (top + base) / 2 if flat else (vmax + vmin) / 2
    rising, falling = _crossings(volts, mid, pkpk * 0.05)
    if len(rising) >= 2:
        period = (rising[-1] - rising[0]) / (len(rising) - 1) * dt
    elif len(falling) >= 2:
        period = (falling[-1] - falling[0]) / (len(falling) - 1) * dt
    else:
        period = None
    if period and period > 0:
        out["period"] = period
        out["freq"] = 1.0 / period
        # 正脉宽：上升沿到其后第一个下降沿
        widths = []
        for r in rising:
            f = next((x for x in falling if x > r), None)
            if f is not None:
                widths.append((f - r) * dt)
        if widths:
            pwid = sum(widths) / len(widths)
            if pwid < period:
                out["pwid"] = pwid
                out["nwid"] = period - pwid
                out["duty"] = pwid / period * 100.0
    lo, hi = base + 0.1 * ampl, base + 0.9 * ampl
    if rising:
        e = _edge_time(volts, rising[len(rising) // 2], lo, hi, True)
        out["rise"] = e * dt if e else None
    if falling:
        e = _edge_time(volts, falling[len(falling) // 2], lo, hi, False)
        out["fall"] = e * dt if e else None
    return out


def tone(volts: list, dt: float, freq: float, t0: float = 0.0) -> dict | None:
    """在已知频率 freq 处做单频 DFT。

    只使用整数个周期的数据以减少泄漏；返回 {amp（峰值）, vpp, phase（度）, dc, cycles}。
    相位以 cos 为参考，t 从 t0 开始，因此同一次采集的两个通道可以直接相减得到相位差。
    """
    n = len(volts)
    if n < 8 or dt <= 0 or freq <= 0:
        return None
    span = n * dt
    cycles = math.floor(span * freq)
    if cycles < 1:
        return None
    m = max(8, min(n, int(round(cycles / freq / dt))))
    w = 2 * math.pi * freq * dt
    c0 = 2 * math.pi * freq * t0
    re = im = s = 0.0
    for i in range(m):
        x = volts[i]
        ph = c0 + w * i
        re += x * math.cos(ph)
        im += x * math.sin(ph)
        s += x
    amp = 2.0 * math.hypot(re, im) / m
    phase = math.degrees(math.atan2(-im, re))
    return {"amp": amp, "vpp": 2 * amp, "phase": phase, "dc": s / m, "cycles": cycles}


def wrap_phase(deg: float) -> float:
    """把相位折到 (-180, 180]。"""
    d = (deg + 180.0) % 360.0 - 180.0
    return 180.0 if d == -180.0 else d


def decimate_minmax(values: list, target: int) -> list:
    """保留峰值的抽点（每段取最小、最大），用于把长波形压到屏幕点数。"""
    n = len(values)
    if n <= target or target < 4:
        return list(values)
    seg = n / (target / 2)
    out = []
    i = 0.0
    while int(i) < n:
        a, b = int(i), min(n, int(i + seg))
        chunk = values[a:b] or [values[a]]
        lo, hi = min(chunk), max(chunk)
        if chunk.index(lo) < chunk.index(hi):
            out += [lo, hi]
        else:
            out += [hi, lo]
        i += seg
    return out
