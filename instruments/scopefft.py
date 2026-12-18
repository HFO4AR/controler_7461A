"""示波器 FFT：连续原始采样（不抽点）→ 加窗 → 单边幅度谱，以及基波 / 谐波 / 噪声分析。

为什么必须用连续采样：网页显示波形时按 :WAVeform:INTerval 隔点抽取，没有抗混叠滤波，
直接做 FFT 高频分量会折叠成假谱线。这里读的是示波器存储里连续的一段，按示波器采样率计算，
奈奎斯特频率 = 采样率 / 2，分辨率带宽 RBW = ENBW × 采样率 / N。

幅度刻度：正弦波的有效值（单音的谱线高度 = 该正弦的 Vrms，窗的相干增益已补偿）。
    dBV = 20·log10(Vrms)      dBm = 10·log10(Vrms² / 50 Ω / 1 mW)      Vrms 线性
分析（以最强的非直流谱线为基波）：谐波 2–10 次、THD、SNR、SINAD、SFDR、ENOB。
"""

from __future__ import annotations

import math

# 窗：名称、主瓣半宽（频点），用于把一个单音的能量积分起来
WINDOWS = {
    "rect": ("矩形（瞬态 / 整周期）", 1),
    "hann": ("汉宁（通用）", 2),
    "hamming": ("汉明", 2),
    "blackman": ("布莱克曼", 3),
    "bh4": ("布莱克曼-哈里斯（高动态范围）", 4),
    "flattop": ("平顶（幅度最准）", 5),
}
UNITS = {"dbv": "dBV", "dbm": "dBm（50 Ω）", "vrms": "Vrms"}
FFT_POINTS = [0, 4096, 16384, 65536, 262144, 1048576]      # 0 = 整屏（整个存储，最多 1M 点）
FFT_MAX = 1048576


def window(name: str, n: int):
    import numpy as np
    k = np.arange(n)
    x = 2 * np.pi * k / max(n - 1, 1)
    if name == "rect":
        return np.ones(n)
    if name == "hann":
        return 0.5 - 0.5 * np.cos(x)
    if name == "hamming":
        return 0.54 - 0.46 * np.cos(x)
    if name == "blackman":
        return 0.42 - 0.5 * np.cos(x) + 0.08 * np.cos(2 * x)
    if name == "bh4":
        return 0.35875 - 0.48829 * np.cos(x) + 0.14128 * np.cos(2 * x) - 0.01168 * np.cos(3 * x)
    if name == "flattop":
        return (0.21557895 - 0.41663158 * np.cos(x) + 0.277263158 * np.cos(2 * x)
                - 0.083578947 * np.cos(3 * x) + 0.006947368 * np.cos(4 * x))
    raise ValueError(name)


def to_unit(vrms, unit: str):
    import numpy as np
    v = np.maximum(np.asarray(vrms, dtype=float), 1e-15)
    if unit == "dbm":
        return 10 * np.log10(v * v / 50.0 / 1e-3)
    if unit == "vrms":
        return v
    return 20 * np.log10(v)


def spectrum(volts, dt: float, win: str = "hann", unit: str = "dbv", max_bins: int = 4096,
             analyze: bool = True) -> dict:
    """→ {f_step, n_bins, values（按 max_bins 峰值检波）, bin_step, fs, n, rbw, analysis}。

    values[i] 覆盖频点 [i·bin_step, (i+1)·bin_step)，取其中的最大值（窄谱线不会因为抽点而丢失）；
    频率 = (i·bin_step + 峰值所在偏移) 不单独给出，网页按 i·bin_step·f_step 画即可（误差 < 一个显示像素）。"""
    import numpy as np
    if win not in WINDOWS:
        raise ValueError(f"未知窗函数 {win}")
    if unit not in UNITS:
        raise ValueError(f"未知单位 {unit}")
    x = np.asarray(volts, dtype=float)
    n = len(x)
    if n < 16 or not dt > 0:
        raise ValueError("采样点太少")
    w = window(win, n)
    cg = w.sum() / n                                      # 相干增益
    enbw = n * (w * w).sum() / (w.sum() ** 2)             # 等效噪声带宽（频点）
    X = np.fft.rfft(x * w)
    amp = np.abs(X) / (n * cg)                            # 单音峰值的一半（双边）
    vrms = amp * math.sqrt(2)                             # 单边：峰值 = 2·amp，有效值 = √2·amp
    vrms[0] = amp[0]                                      # 直流就是直流
    if n % 2 == 0:
        vrms[-1] = amp[-1]
    fs = 1.0 / dt
    df = fs / n
    nb = len(vrms)
    step = max(1, math.ceil(nb / max(16, int(max_bins))))
    pooled = np.maximum.reduceat(vrms, np.arange(0, nb, step)) if step > 1 else vrms
    out = {"fs": fs, "n": n, "f_step": df, "bin_step": step, "n_bins": len(pooled),
           "rbw": enbw * df, "enbw": round(enbw, 4), "window": win, "unit": unit,
           "values": [round(float(v), 4 if unit != "vrms" else 9) for v in to_unit(pooled, unit)]}
    if analyze:
        out["analysis"] = analyze_tone(vrms, df, WINDOWS[win][1], unit, enbw)
    return out


def analyze_tone(vrms, df: float, half: int, unit: str, enbw: float = 1.5) -> dict | None:
    """以最强非直流谱线为基波：谐波、THD、SNR、SINAD、SFDR、ENOB。功率都按 Vrms² 计。
    加窗后一个单音（或噪声）的功率分散在若干频点上，各频点功率之和 = 真实功率 × ENBW，所以除以 ENBW。"""
    import numpy as np
    nb = len(vrms)
    p = vrms.astype(float) ** 2
    lobe = half
    guard = half + 1                                      # 直流保护带：只按主瓣宽度
    half = half + 3                                       # 单音积分 / 排除带：主瓣外的泄漏旁瓣也算进单音（否则会被当成噪声 / 杂散）
    if nb < 4 * half + 4:
        return None
    k0 = int(np.argmax(p[guard + 1:])) + guard + 1        # 跳过直流附近
    if p[k0] <= 0:
        return None
    half = max(lobe, min(half, k0 // 2 - 1))              # 谐波间隔 = k0 个频点：排除带不能互相重叠

    def band(k):
        a, b = max(0, k - half), min(nb, k + half + 1)
        return a, b

    def tone_power(k):
        a, b = band(k)
        return float(p[a:b].sum()) / enbw

    # 频率：抛物线插值（对数幅度）
    if 0 < k0 < nb - 1:
        y0, y1, y2 = (math.log(max(p[k], 1e-300)) for k in (k0 - 1, k0, k0 + 1))
        den = y0 - 2 * y1 + y2
        delta = 0.5 * (y0 - y2) / den if den else 0.0
    else:
        delta = 0.0
    f0 = (k0 + max(-0.5, min(0.5, delta))) * df
    p_fund = tone_power(k0)
    used = np.zeros(nb, dtype=bool)
    used[:guard + 1] = True                               # 直流
    a, b = band(k0)
    used[a:b] = True
    harm = []
    for h in range(2, 11):
        kh = int(round(h * f0 / df))
        if kh + half >= nb:
            break
        lo, hi = max(0, kh - 1), min(nb, kh + 2)                     # 只在理论位置 ±1 频点内找峰
        kk = lo + int(np.argmax(p[lo:hi]))
        a, b = band(kk)
        if used[a:b].any():
            continue
        ph = tone_power(kk)
        used[a:b] = True
        harm.append({"n": h, "freq": kk * df, "vrms": math.sqrt(ph),
                     "dbc": round(10 * math.log10(max(ph, 1e-300) / p_fund), 2)})
    p_harm = sum(x["vrms"] ** 2 for x in harm)
    rest = p.copy()
    rest[used] = 0
    p_noise = float(rest.sum()) / enbw
    spurs = [(tone_power(int(np.argmax(rest))), int(np.argmax(rest)) * df)] if rest.any() else []
    spurs += [(x["vrms"] ** 2, x["freq"]) for x in harm]
    max_spur, spur_freq = max(spurs) if spurs else (0.0, None)
    db = (lambda r: round(10 * math.log10(max(r, 1e-300)), 2))
    sinad = db(p_fund / max(p_noise + p_harm, 1e-300))
    vf = math.sqrt(p_fund)
    return {"freq": f0, "vrms": vf, "level": round(float(to_unit([vf], unit)[0]), 3),
            "thd_pct": round(100 * math.sqrt(p_harm / p_fund), 4) if p_fund else None,
            "thd_db": db(p_harm / p_fund) if p_harm else None,
            "snr_db": db(p_fund / max(p_noise, 1e-300)), "sinad_db": sinad,
            "sfdr_dbc": db(p_fund / max(max_spur, 1e-300)),
            "spur_freq": spur_freq,
            "enob": round((sinad - 1.76) / 6.02, 2), "harmonics": harm,
            "noise_vrms": math.sqrt(max(p_noise, 0.0))}
