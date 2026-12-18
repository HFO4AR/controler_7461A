"""模拟波形数字化：把示波器通道按阈值（带迟滞）转成逻辑电平跳变，供协议解码使用。"""

from __future__ import annotations

from . import waveform as wf


def auto_threshold(values: list) -> tuple[float, float]:
    """自动阈值：顶/底电平的中点；迟滞取幅度的 10%。返回 (阈值, 迟滞)。"""
    if not values:
        return 0.0, 0.0
    step = max(1, len(values) // 50_000)
    m = wf.measure(values[::step], 1.0)
    top = m["top"] if m["top"] is not None else max(values)
    base = m["base"] if m["base"] is not None else min(values)
    return (top + base) / 2.0, abs(top - base) * 0.1


def to_edges(values: list, threshold: float, hysteresis: float = 0.0) -> tuple[int, list]:
    """返回 (初始电平, 跳变位置列表)。跳变位置是电平改变后的第一个采样点。"""
    if not values:
        return 0, []
    hi = threshold + hysteresis / 2.0
    lo = threshold - hysteresis / 2.0
    state = 1 if values[0] > threshold else 0
    init = state
    edges = []
    append = edges.append
    for i, v in enumerate(values):
        if state:
            if v < lo:
                state = 0
                append(i)
        elif v > hi:
            state = 1
            append(i)
    return init, edges
