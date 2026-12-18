"""逻辑分析仪数据查询：鼠标处脉冲测量、区间边沿计数、按通道模式搜索。

所有函数都直接在 Capture 的边沿列表上用二分查找完成，几百万个边沿也很快。
通道一律用硬件编号（D0、D1…，即 Capture.indices 里的值）。

约定：Capture.trans[c] 里的采样点 t 表示“从 t 开始电平变了”，t 处的电平是新电平。
"""

from __future__ import annotations

import bisect
import time

from .base import InstrumentError

PATTERN_CHARS = set("X01RFC")


def _pos(cap, hw: int) -> int:
    """硬件编号 → Capture 内的位置。"""
    try:
        return cap.indices.index(int(hw))
    except ValueError as exc:
        raise InstrumentError(f"本次采集没有通道 D{hw}", "bad_request") from exc


def _new_level(cap, c: int, j: int) -> int:
    """第 j 个边沿之后的电平。"""
    return cap.init[c] ^ ((j + 1) & 1)


# ---------------------------------------------------------------------------
# 鼠标处脉冲测量
# ---------------------------------------------------------------------------
def pulse(cap, hw: int, sample: int) -> dict:
    """返回 sample 所在脉冲：电平、起止、脉宽、周期、频率、占空比（采样点与秒）。"""
    c = _pos(cap, hw)
    tr = cap.trans[c]
    sample = max(0, min(int(sample), cap.samples - 1))
    k = bisect.bisect_right(tr, sample)          # sample 之前（含）有 k 个边沿
    level = cap.init[c] ^ (k & 1)
    start = tr[k - 1] if k > 0 else None
    end = tr[k] if k < len(tr) else None
    rate = cap.samplerate or 1.0
    out = {"channel": int(hw), "sample": sample, "level": level,
           "start": start, "end": end, "width": None, "width_s": None,
           "period": None, "period_s": None, "freq": None, "duty": None,
           "complete": start is not None and end is not None}
    if start is not None and end is not None:
        out["width"] = end - start
        out["width_s"] = (end - start) / rate
    # 周期：同方向的相邻两个边沿（优先取包住当前脉冲的一对）
    period = None
    if k - 1 >= 0 and k + 1 < len(tr):
        period = tr[k + 1] - tr[k - 1]
    elif k - 2 >= 0 and k < len(tr):
        period = tr[k] - tr[k - 2]
    elif k + 2 < len(tr) and k >= 0:
        period = tr[k + 2] - tr[k]
    if period and period > 0:
        out["period"] = period
        out["period_s"] = period / rate
        out["freq"] = rate / period
        if out["width"] is not None:
            high = out["width"] if level else period - out["width"]
            out["duty"] = max(0.0, min(100.0, high / period * 100.0))
    return out


# ---------------------------------------------------------------------------
# 区间边沿计数
# ---------------------------------------------------------------------------
def _count_parity(lo: int, hi: int, parity: int) -> int:
    """[lo, hi) 中满足 j % 2 == parity 的整数个数。"""
    if hi <= lo:
        return 0
    first = lo if lo % 2 == parity else lo + 1
    return 0 if first >= hi else (hi - 1 - first) // 2 + 1


def edges(cap, start: int, end: int) -> dict:
    """[start, end) 内每个通道的上升沿、下降沿、总边沿数。键为硬件编号。"""
    a, b = int(min(start, end)), int(max(start, end))
    a, b = max(0, a), min(cap.samples, b)
    out = {}
    for c, tr in enumerate(cap.trans):
        lo = bisect.bisect_left(tr, a)
        hi = bisect.bisect_left(tr, b)
        # 第 j 个边沿后电平为 init ^ ((j+1)&1)；为 1 即上升沿
        rising_parity = 0 if cap.init[c] == 0 else 1
        rising = _count_parity(lo, hi, rising_parity)
        out[str(cap.indices[c])] = {"name": cap.names[c], "rising": rising,
                                     "falling": (hi - lo) - rising, "edges": hi - lo}
    return {"start": a, "end": b, "duration_s": (b - a) / (cap.samplerate or 1.0), "channels": out}


# ---------------------------------------------------------------------------
# 模式搜索
# ---------------------------------------------------------------------------
def _parse_pattern(cap, pattern: str) -> list:
    """pattern 第 i 个字符对应硬件通道 Di。返回 [(capture 位置, 字符)]（去掉 X）。"""
    pattern = (pattern or "").strip().upper()
    if not pattern or any(ch not in PATTERN_CHARS for ch in pattern):
        raise InstrumentError("搜索模式只能由 X 0 1 R F C 组成，每个字符对应一个通道", "bad_request")
    conds = []
    for hw, ch in enumerate(pattern):
        if ch == "X":
            continue
        conds.append((_pos(cap, hw), ch))
    if not conds:
        raise InstrumentError("搜索模式里至少要有一个通道不是 X", "bad_request")
    return conds


def _edge_ok(cap, c: int, ch: str, s: int) -> bool:
    tr = cap.trans[c]
    j = bisect.bisect_left(tr, s)
    if j >= len(tr) or tr[j] != s:
        return False
    if ch == "C":
        return True
    lv = _new_level(cap, c, j)
    return lv == (1 if ch == "R" else 0)


def _check(cap, conds, s: int) -> bool:
    for c, ch in conds:
        if ch in "01":
            if cap.level_at(c, s) != (ch == "1"):
                return False
        elif not _edge_ok(cap, c, ch, s):
            return False
    return True


def search(cap, pattern: str, start: int, direction: str = "next", timeout_s: float = 5.0) -> dict:
    """从 start（不含）起向后 / 向前找第一个满足模式的采样点。"""
    conds = _parse_pattern(cap, pattern)
    forward = direction != "prev"
    start = int(start)
    deadline = time.monotonic() + timeout_s
    edge_conds = [(c, ch) for c, ch in conds if ch in "RFC"]
    n = cap.samples

    if edge_conds:
        # 候选点：边沿最少的那个边沿条件通道的边沿
        c0, ch0 = min(edge_conds, key=lambda x: len(cap.trans[x[0]]))
        tr = cap.trans[c0]
        if forward:
            j = bisect.bisect_right(tr, start)
            rng = range(j, len(tr))
        else:
            j = bisect.bisect_left(tr, start) - 1
            rng = range(j, -1, -1)
        for k, idx in enumerate(rng):
            s = tr[idx]
            if _check(cap, conds, s):
                return {"found": True, "sample": s, "time_s": s / (cap.samplerate or 1.0)}
            if k % 4096 == 0 and time.monotonic() > deadline:
                raise InstrumentError("搜索超时，请缩小范围或换一个模式", "timeout")
        return {"found": False, "sample": None}

    # 只有电平条件：在各通道电平都不变的区间之间跳转
    chans = sorted({c for c, _ in conds})
    s = start + 1 if forward else start - 1
    loops = 0
    while 0 <= s < n:
        if _check(cap, conds, s):
            return {"found": True, "sample": s, "time_s": s / (cap.samplerate or 1.0)}
        if forward:
            nxt = None
            for c in chans:
                tr = cap.trans[c]
                j = bisect.bisect_right(tr, s)
                if j < len(tr) and (nxt is None or tr[j] < nxt):
                    nxt = tr[j]
            if nxt is None:
                break
            s = nxt
        else:
            last = None
            for c in chans:
                tr = cap.trans[c]
                j = bisect.bisect_right(tr, s) - 1
                if j >= 0 and (last is None or tr[j] > last):
                    last = tr[j]
            if last is None:
                break
            s = last - 1
        loops += 1
        if loops % 4096 == 0 and time.monotonic() > deadline:
            raise InstrumentError("搜索超时，请缩小范围或换一个模式", "timeout")
    return {"found": False, "sample": None}
