"""任意波数据：文件解析、公式生成、内置波形、重采样。

一个任意波就是“一个周期”的采样点序列（任意单位），下载到信号源时再按最小 / 最大值映射到
DAC 0–16383，幅度与偏置由信号源的 VOLT / VOLT:OFFS 决定。
"""

from __future__ import annotations

import ast
import csv
import io
import math
import random
import re
import struct
import wave

from .base import InstrumentError

MAX_SOURCE_POINTS = 1_000_000       # 导入文件的最大点数（下载前会重采样到 ≤ 4096）

PRESET_GROUPS = ("基础", "脉冲", "调制与噪声", "电力", "窗函数与数学", "生物医学")

PRESETS = {
    # key: (中文名, 公式（x 为周期内相位 0~1）, 分组)
    # 基础
    "sine": ("正弦", "sin(2*pi*x)", "基础"),
    "square": ("方波", "square(x)", "基础"),
    "triangle": ("三角波", "tri(x)", "基础"),
    "ramp_up": ("上升锯齿", "saw(x)", "基础"),
    "ramp_down": ("下降锯齿", "-saw(x)", "基础"),
    "trapezoid": ("梯形", "clip(2*tri(x), -1, 1)", "基础"),
    "stair": ("8 级阶梯", "floor(x*8)/7", "基础"),
    "stair_updown": ("上下阶梯", "floor((tri(x)+1)/2*7.999)/7", "基础"),
    "sin2": ("正弦平方", "sin(pi*x)**2", "基础"),
    "parabola": ("抛物线", "(2*x-1)**2", "基础"),
    # 脉冲
    "sinc": ("sinc 脉冲", "sinc(12*pi*(x-0.5))", "脉冲"),
    "gauss": ("高斯脉冲", "exp(-((x-0.5)/0.08)**2)", "脉冲"),
    "gauss_mono": ("高斯单周期脉冲", "-(x-0.5)/0.05*exp(-((x-0.5)/0.05)**2)", "脉冲"),
    "mexhat": ("墨西哥帽小波", "(1-((x-0.5)/0.05)**2)*exp(-((x-0.5)/0.05)**2/2)", "脉冲"),
    "lorentz": ("洛伦兹脉冲", "1/(1+((x-0.5)/0.02)**2)", "脉冲"),
    "haversine": ("升余弦脉冲", "(x>0.25)*(x<0.75)*(1-cos(4*pi*(x-0.25)))/2", "脉冲"),
    "pulse10": ("窄脉冲（10%）", "(x<0.1)", "脉冲"),
    "pulse_train": ("脉冲串（5 个）", "(x<0.5)*((x*10 % 1) < 0.5)", "脉冲"),
    "exp_rise": ("指数上升", "1-exp(-6*x)", "脉冲"),
    "exp_fall": ("指数下降", "exp(-6*x)", "脉冲"),
    "rc": ("RC 充放电", "(x<0.5)*(1-exp(-12*x)) + (x>=0.5)*(1-exp(-6))*exp(-12*(x-0.5))", "脉冲"),
    "step_ring": ("阶跃过冲振铃", "(x>=0.1)*(1-exp(-30*(x-0.1))*cos(2*pi*15*(x-0.1)))", "脉冲"),
    "damped": ("阻尼振荡", "exp(-5*x)*sin(2*pi*10*x)", "脉冲"),
    "tanh_step": ("tanh 软阶跃", "tanh(20*(x-0.5))", "脉冲"),
    # 调制与噪声
    "am": ("调幅（载波 20 倍）", "(1+0.5*sin(2*pi*x))*sin(2*pi*20*x)", "调制与噪声"),
    "dsb": ("双边带抑制载波", "sin(2*pi*x)*sin(2*pi*20*x)", "调制与噪声"),
    "fm": ("调频（载波 20 倍，β=5）", "sin(2*pi*20*x + 5*sin(2*pi*x))", "调制与噪声"),
    "burst": ("正弦猝发（5 周期）", "(x<0.25)*sin(2*pi*20*x)", "调制与噪声"),
    "beat": ("拍频（20 与 22 倍）", "sin(2*pi*20*x) + sin(2*pi*22*x)", "调制与噪声"),
    "chirp": ("线性扫频", "sin(2*pi*(2*x+12*x*x))", "调制与噪声"),
    "pwm": ("PWM 渐变", "(x*16 % 1) < x", "调制与噪声"),
    "spwm": ("SPWM（正弦脉宽调制）", "(x*24 % 1) < (0.5+0.45*sin(2*pi*x))", "调制与噪声"),
    "noise": ("均匀噪声", "rand()*2-1", "调制与噪声"),
    "noise_gauss": ("高斯噪声（近似）", "rand()+rand()+rand()+rand()+rand()+rand()-3", "调制与噪声"),
    "sine_noise": ("正弦 + 噪声", "sin(2*pi*x) + 0.2*(rand()*2-1)", "调制与噪声"),
    # 电力
    "halfsine": ("半波整流", "abs(sin(2*pi*x))*(x<0.5)", "电力"),
    "fullsine": ("全波整流", "abs(sin(2*pi*x))", "电力"),
    "flat_top": ("平顶正弦（含 3 次谐波）", "sin(2*pi*x) + sin(6*pi*x)/6", "电力"),
    "clipped": ("削顶正弦", "clip(1.3*sin(2*pi*x), -1, 1)", "电力"),
    "dimmer": ("可控硅调光（90° 导通角）", "sin(2*pi*x)*((x % 0.5) >= 0.25)", "电力"),
    "harmonics": ("畸变电网（3/5/7 次谐波）", "sin(2*pi*x) + 0.15*sin(6*pi*x) + 0.1*sin(10*pi*x) + 0.05*sin(14*pi*x)", "电力"),
    # 窗函数与数学
    "hann": ("汉宁窗", "0.5-0.5*cos(2*pi*x)", "窗函数与数学"),
    "hamming": ("汉明窗", "0.54-0.46*cos(2*pi*x)", "窗函数与数学"),
    "blackman": ("布莱克曼窗", "0.42-0.5*cos(2*pi*x)+0.08*cos(4*pi*x)", "窗函数与数学"),
    "sqrt": ("平方根", "sqrt(x)", "窗函数与数学"),
    "log": ("对数", "log(1+99*x)", "窗函数与数学"),
    # 生物医学
    "ecg": ("心电（近似）", "1.2*exp(-((x-0.30)/0.012)**2) - 0.25*exp(-((x-0.27)/0.01)**2) - 0.3*exp(-((x-0.33)/0.01)**2)"
                       " + 0.15*exp(-((x-0.12)/0.03)**2) + 0.3*exp(-((x-0.55)/0.05)**2)", "生物医学"),
    "ppg": ("脉搏波（近似）", "exp(-((x-0.2)/0.06)**2) + 0.4*exp(-((x-0.45)/0.08)**2)", "生物医学"),
}

_FUNCS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "asin": math.asin, "acos": math.acos,
    "atan": math.atan, "atan2": math.atan2, "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "exp": math.exp, "log": math.log, "log10": math.log10, "sqrt": math.sqrt, "abs": abs,
    "floor": math.floor, "ceil": math.ceil, "round": round, "min": min, "max": max,
    "pow": pow, "sign": lambda v: (v > 0) - (v < 0),
    "sinc": lambda v: 1.0 if v == 0 else math.sin(v) / v,
    "square": lambda v, d=0.5: 1.0 if (v % 1.0) < d else -1.0,
    "tri": lambda v: 4 * abs((v % 1.0) - 0.5) - 1,
    "saw": lambda v: 2 * (v % 1.0) - 1,
    "clip": lambda v, lo=-1.0, hi=1.0: max(lo, min(hi, v)),
    "rand": random.random,
}
_CONSTS = {"pi": math.pi, "e": math.e}
_ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp, ast.IfExp, ast.Call, ast.Name,
            ast.Load, ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow, ast.FloorDiv,
            ast.USub, ast.UAdd, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq, ast.And, ast.Or, ast.Not)


def compile_formula(expr: str):
    """把公式编译成 f(x, n, i)。只允许数学运算、上面列出的函数与常量、变量 x（0~1）/ i（点序号）/ n（点数）。"""
    expr = (expr or "").strip().replace("^", "**").replace("π", "pi")
    if not expr or len(expr) > 2000:
        raise InstrumentError("公式为空或太长", "bad_request")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise InstrumentError(f"公式语法错误：{exc.msg}", "bad_request") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise InstrumentError(f"公式里不能使用「{type(node).__name__}」", "bad_request")
        if isinstance(node, ast.Name) and node.id not in _FUNCS and node.id not in _CONSTS \
                and node.id not in ("x", "i", "n", "t"):
            raise InstrumentError(f"未知的名字「{node.id}」（可用变量 x、i、n）", "bad_request")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS):
            raise InstrumentError("只能调用内置数学函数", "bad_request")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise InstrumentError("公式里只能有数字常量", "bad_request")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow) and isinstance(node.right, ast.Constant) \
                and isinstance(node.right.value, (int, float)) and abs(node.right.value) > 100:
            raise InstrumentError("指数太大", "bad_request")
    code = compile(tree, "<公式>", "eval")
    env = {"__builtins__": {}, **_FUNCS, **_CONSTS}

    def f(x, n, i):
        return eval(code, env, {"x": x, "t": x, "n": n, "i": i})     # noqa: S307  已用 AST 白名单限制
    return f


def from_formula(expr: str, points: int = 4096) -> list:
    points = int(points)
    if not 2 <= points <= 16384:
        raise InstrumentError("点数范围 2 ~ 16384", "bad_request")
    f = compile_formula(expr)
    out = []
    for i in range(points):
        try:
            v = float(f(i / points, points, i))
        except (ValueError, ZeroDivisionError, OverflowError, TypeError) as exc:
            raise InstrumentError(f"公式在 x={i / points:.4f} 处无法计算：{exc}", "bad_request") from exc
        if not math.isfinite(v):
            raise InstrumentError(f"公式在 x={i / points:.4f} 处结果不是有限数", "bad_request")
        out.append(v)
    return out


def from_preset(key: str, points: int = 4096) -> list:
    if key not in PRESETS:
        raise InstrumentError("没有这个内置波形", "bad_request")
    return from_formula(PRESETS[key][1], points)


# ---------------------------------------------------------------------------
# 正弦叠加
# ---------------------------------------------------------------------------
MAX_SINES = 64
MIN_POINTS_PER_CYCLE = 4        # 最高频分量每周期至少的点数（再少就不像正弦了）


def _freq_gcd(freqs: list) -> float:
    """按 1 mHz 分辨率求各频率的最大公约数（Hz）。"""
    g = 0
    for f in freqs:
        g = math.gcd(g, int(round(f * 1000)))
    return g / 1000


def from_sines(components: list, points: int = 4096, mode: str = "hz") -> dict:
    """多个正弦分量叠加成一个周期。

    components：[{freq, amp, phase(度)}]。
    mode="hz"：freq 是实际频率（Hz）。各频率按 1 mHz 取公约数得到基频 f0，任意波以 f0 重复，
      每个分量正好是 f0 的整数倍，所以输出里每个分量就是填写的频率。返回 freq=f0。
    mode="harmonic"：freq 是基波的倍数（可以是小数，但非整数倍在周期衔接处会跳变）。
    """
    points = int(points)
    if not 2 <= points <= 16384:
        raise InstrumentError("点数范围 2 ~ 16384", "bad_request")
    if mode not in ("hz", "harmonic"):
        raise InstrumentError("mode 只能是 hz 或 harmonic", "bad_request")
    if not isinstance(components, list) or not components:
        raise InstrumentError("至少需要一个正弦分量", "bad_request")
    if len(components) > MAX_SINES:
        raise InstrumentError(f"最多 {MAX_SINES} 个分量", "bad_request")
    comps = []
    for k, c in enumerate(components, 1):
        try:
            f = float(c.get("freq"))
            a = float(c.get("amp", 1))
            ph = float(c.get("phase", 0) or 0)
        except (TypeError, ValueError, AttributeError) as exc:
            raise InstrumentError(f"第 {k} 个分量的数值无效", "bad_request") from exc
        if not all(map(math.isfinite, (f, a, ph))):
            raise InstrumentError(f"第 {k} 个分量的数值无效", "bad_request")
        if f <= 0:
            raise InstrumentError(f"第 {k} 个分量的频率必须大于 0", "bad_request")
        if mode == "hz" and f < 0.001:
            raise InstrumentError(f"第 {k} 个分量的频率太低（最低 1 mHz）", "bad_request")
        if a == 0:
            continue
        comps.append((f, a, ph))
    if not comps:
        raise InstrumentError("所有分量的幅度都是 0", "bad_request")

    notes = []
    f0 = None
    if mode == "hz":
        f0 = _freq_gcd([f for f, _, _ in comps])
        rounded = [round(f * 1000) / 1000 for f, _, _ in comps]
        if any(abs(r - f) > 1e-9 * max(1.0, f) for r, (f, _, _) in zip(rounded, comps)):
            notes.append("频率已按 1 mHz 取整")
        mults = [round(r / f0) for r in rounded]
    else:
        mults = [f for f, _, _ in comps]
        if any(abs(m - round(m)) > 1e-9 for m in mults):
            notes.append("含非整数倍分量：周期首尾不连续，输出会有跳变")
    top = max(mults)
    if top * MIN_POINTS_PER_CYCLE > points:
        if mode == "hz":
            raise InstrumentError(
                f"各频率的公共基频只有 {f0:g} Hz，最高分量是它的 {top:g} 倍，"
                f"一个周期至少要 {int(top * MIN_POINTS_PER_CYCLE)} 点（现在 {points} 点）。"
                "请让频率之间的比例简单些，例如 1k 与 1.5k（基频 500 Hz）", "bad_request")
        raise InstrumentError(f"最高 {top:g} 次谐波至少需要 {int(top * MIN_POINTS_PER_CYCLE)} 点"
                              f"（现在 {points} 点）", "bad_request")
    ppc = points / top
    if ppc < 16:
        notes.append(f"最高分量每周期只有 {ppc:.0f} 点，波形会比较粗糙")

    rad = [(2 * math.pi * m, a, math.radians(ph)) for m, (_, a, ph) in zip(mults, comps)]
    samples = []
    for i in range(points):
        x = i / points
        samples.append(sum(a * math.sin(w * x + p) for w, a, p in rad))
    return {"samples": samples, "freq": f0, "harmonics": mults, "note": "；".join(notes)}


_NUM = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")


def parse_file(name: str, data: bytes) -> dict:
    """解析任意波文件。返回 {samples, count, dt（若有时间列）, freq（建议频率）, source}。"""
    lower = (name or "").lower()
    if lower.endswith(".wav"):
        return _parse_wav(data)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gbk", errors="replace")
    rows = []
    sample = text[:4096]
    delim = "\t" if "\t" in sample else (";" if sample.count(";") > sample.count(",") else ",")
    for row in csv.reader(io.StringIO(text), delimiter=delim):
        cells = [c.strip() for c in row if c.strip()]
        if not cells:
            continue
        if len(cells) == 1 and " " in cells[0]:
            cells = cells[0].split()
        nums = [c for c in cells if _NUM.match(c)]
        if len(nums) != len(cells):
            continue                      # 表头或注释行
        rows.append([float(c) for c in nums])
        if len(rows) > MAX_SOURCE_POINTS:
            raise InstrumentError(f"文件超过 {MAX_SOURCE_POINTS} 行", "bad_request")
    if len(rows) < 2:
        raise InstrumentError("文件里没有找到至少 2 行数字（支持：一列数值，或「时间, 数值」两列）", "bad_request")
    ncol = max(len(r) for r in rows)
    out = {"source": name, "dt": None, "freq": None}
    if ncol >= 2:
        rows = [r for r in rows if len(r) >= 2]
        times = [r[0] for r in rows]
        samples = [r[1] for r in rows]
        steps = [b - a for a, b in zip(times, times[1:])]
        if steps and min(steps) > 0:
            dt = (times[-1] - times[0]) / (len(times) - 1)
            out["dt"] = dt
            out["freq"] = 1.0 / (dt * len(samples))
        else:
            samples = [r[-1] for r in rows]
    else:
        samples = [r[0] for r in rows]
    out["samples"] = samples
    out["count"] = len(samples)
    return out


def _parse_wav(data: bytes) -> dict:
    try:
        w = wave.open(io.BytesIO(data), "rb")
    except (wave.Error, EOFError) as exc:
        raise InstrumentError(f"无法读取 WAV 文件：{exc}", "bad_request") from exc
    nch, width, rate, nframes = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
    if nframes > MAX_SOURCE_POINTS:
        nframes = MAX_SOURCE_POINTS
    raw = w.readframes(nframes)
    fmt = {1: "B", 2: "h", 4: "i"}.get(width)
    if not fmt:
        raise InstrumentError("只支持 8/16/32 位 PCM 的 WAV", "bad_request")
    vals = struct.unpack(f"<{len(raw) // width}{fmt}", raw[:len(raw) // width * width])
    samples = [float(v - 128 if width == 1 else v) for v in vals[::nch]]      # 取第一个声道
    return {"source": "wav", "samples": samples, "count": len(samples), "dt": 1.0 / rate,
            "freq": rate / len(samples) if samples else None}


def resample(samples: list, n: int) -> list:
    """把一个周期的采样点线性插值到 n 点（按周期采样：第 k 点对应相位 k/n）。"""
    m = len(samples)
    if m == n:
        return list(samples)
    if m == 0:
        return [0.0] * n
    out = []
    for k in range(n):
        pos = k * m / n
        i = int(pos)
        frac = pos - i
        a = samples[i]
        b = samples[i + 1] if i + 1 < m else samples[-1]
        out.append(a + (b - a) * frac)
    return out


def to_dac(samples: list, dac_max: int = 16383) -> list:
    """按最小 / 最大值映射到 0 ~ dac_max（波形形状铺满 DAC 量程，幅度由信号源设置决定）。"""
    lo, hi = min(samples), max(samples)
    if hi - lo < 1e-15:
        return [dac_max // 2] * len(samples)
    k = dac_max / (hi - lo)
    return [int(round((v - lo) * k)) for v in samples]


def preview(samples: list, n: int = 512) -> list:
    """归一化到 -1~1 并抽点，供页面画预览。"""
    if not samples:
        return []
    lo, hi = min(samples), max(samples)
    span = (hi - lo) or 1.0
    step = max(1, len(samples) // n)
    return [round((v - lo) / span * 2 - 1, 4) for v in samples[::step]]
