"""逻辑分析仪：采集后端（sigrok-cli / 文件导入 / 模拟器）、紧凑存储、通道测量与协议解码。

璞石逻辑分析仪的具体型号与协议尚未确认，因此按通用方式实现：
- sigrok：通过 sigrok-cli 驱动（多数国产 8 通道 24 MHz 逻辑分析仪兼容 fx2lafw 驱动）
- file：没有可直接控制的设备时，用厂家软件导出 CSV / VCD / sigrok .sr 再导入
- sim：内置模拟器（D0 UART、D1/D2 I²C、D3-D6 SPI、D7 1 kHz 时钟）

采集结果按“每通道初始电平 + 跳变采样点列表”存储，百万级采样也只占很少内存。
跳变点 t 的含义：采样点 t 起电平翻转，即 level(i) = init ^ (#{t <= i} & 1)。
"""

from __future__ import annotations

import bisect
import configparser
import csv
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from collections import deque

from .base import InstrumentError

LOG = logging.getLogger("logic")

SAMPLERATES = [100e3, 200e3, 500e3, 1e6, 2e6, 4e6, 5e6, 8e6, 10e6, 12e6, 16e6, 20e6, 24e6,
               25e6, 50e6, 100e6, 200e6, 400e6]
SAMPLE_COUNTS = [1000, 10000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000, 10000000]
MAX_SAMPLES = 50_000_000            # 模拟器 / sigrok / 文件
DSL_MAX_SAMPLES = 16 * 1024 ** 3    # DSLogic 流模式（存边沿而不是采样点，内存与边沿数成正比）
DSL_EDGE_BUDGET = 20_000_000        # 一次采集所有通道合计最多保留的边沿数（防止占满内存）
CAPTURE_MODES = ("single", "repeat", "loop")
SIM_MAX_DURATION = 2.0
UART_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800,
              115200, 128000, 230400, 250000, 256000, 460800, 500000, 921600, 1000000,
              1500000, 2000000, 3000000]

SIGROK_DRIVERS = [
    ("fx2lafw", "fx2lafw（Cypress FX2 / Saleae 兼容 / 多数国产 24 MHz 8 通道）"),
    ("dreamsourcelab-dslogic", "DreamSourceLab DSLogic"),
    ("kingst-la2016", "Kingst 金思特 LA1010 / LA2016 / LA5016"),
    ("sipeed-slogic-analyzer", "Sipeed SLogic"),
    ("saleae-logic16", "Saleae Logic16"),
    ("saleae-logic-pro", "Saleae Logic Pro"),
    ("hantek-4032l", "Hantek 4032L"),
    ("asix-sigma", "ASIX SIGMA"),
    ("ols", "Open Bench Logic Sniffer"),
    ("zeroplus-logic-cube", "Zeroplus Logic Cube"),
]

# 模拟器与 DSLogic Plus 一样是 16 通道
SIM_NAMES = ["UART_TX", "I2C_SCL", "I2C_SDA", "SPI_SCK", "SPI_MOSI", "SPI_MISO", "SPI_CS", "CLK_1k",
             "PWM_20k", "CNT0", "CNT1", "CNT2", "CNT3", "CLK_100k", "SIG_50Hz", "D15"]
DSL_CHANNELS = 16          # DSLogic Plus 通道数（未连接时的默认通道列表）

INSTALL_HINT = ("未找到 sigrok-cli。请先安装：Fedora `sudo dnf install sigrok-cli`，"
                "Ubuntu/Debian `sudo apt install sigrok-cli`；也可在连接设置切换到「模拟器」试用，"
                "或用厂家软件导出 CSV/VCD 后选择「仅导入文件」。")


# ---------------------------------------------------------------------------
# 采集数据
# ---------------------------------------------------------------------------
class Capture:
    _seq = 0

    def __init__(self, samplerate: float, samples: int, names: list, init: list, trans: list,
                 source: str = "", trigger_pos: int | None = None, indices: list | None = None):
        Capture._seq += 1
        self.id = Capture._seq
        self.samplerate = float(samplerate)
        self.samples = int(samples)
        self.names = list(names)
        self.init = [int(x) & 1 for x in init]
        self.trans = trans
        self.source = source
        self.trigger_pos = trigger_pos
        self.indices = list(indices) if indices is not None else list(range(len(names)))
        self.created = time.time()

    @property
    def nch(self) -> int:
        return len(self.names)

    def level_at(self, ch: int, i: int) -> int:
        return self.init[ch] ^ (bisect.bisect_right(self.trans[ch], i) & 1)

    def crop(self, a: int, b: int, trigger_pos=None) -> "Capture":
        a, b = max(0, int(a)), min(self.samples, int(b))
        init = [self.level_at(c, a) for c in range(self.nch)]
        trans = []
        for tr in self.trans:
            lo = bisect.bisect_right(tr, a)
            hi = bisect.bisect_left(tr, b)
            trans.append([t - a for t in tr[lo:hi]])
        return Capture(self.samplerate, b - a, self.names, init, trans, self.source,
                       trigger_pos, self.indices)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "samplerate": self.samplerate,
            "samples": self.samples,
            "duration": self.samples / self.samplerate if self.samplerate else 0,
            "channels": [{"index": i, "hw": self.indices[i], "name": n} for i, n in enumerate(self.names)],
            "trigger_pos": self.trigger_pos,
            "edges_total": sum(len(t) for t in self.trans),
            "created": self.created,
        }


def from_samples(values, nch: int, samplerate: float, names=None, source="") -> Capture:
    """由逐采样的位值（整数，bit i = 通道 i）生成 Capture。"""
    init = [0] * nch
    trans = [[] for _ in range(nch)]
    n = 0
    prev = None
    for i, v in enumerate(values):
        n = i + 1
        if prev is None:
            prev = v
            init = [(v >> c) & 1 for c in range(nch)]
            continue
        if v != prev:
            x = v ^ prev
            c = 0
            while x:
                if x & 1 and c < nch:
                    trans[c].append(i)
                x >>= 1
                c += 1
            prev = v
    return Capture(samplerate, n, names or [f"D{i}" for i in range(nch)], init, trans, source)


def from_changes(changes: list, init: list, samplerate: float, samples: int, names: list,
                 source="") -> Capture:
    """changes[ch] = [(sample, level), ...]（已排序），同一采样点取最后的电平。"""
    trans = []
    for ch, ev in enumerate(changes):
        cur = init[ch]
        out = []
        k = 0
        while k < len(ev):
            idx = ev[k][0]
            lv = ev[k][1]
            while k + 1 < len(ev) and ev[k + 1][0] == idx:
                k += 1
                lv = ev[k][1]
            if 0 < idx < samples and lv != cur:
                out.append(idx)
                cur = lv
            elif idx <= 0:
                cur = lv
                init[ch] = lv
            k += 1
        trans.append(out)
    return Capture(samplerate, samples, names, init, trans, source)


# ---------------------------------------------------------------------------
# 通道测量
# ---------------------------------------------------------------------------
def channel_stats(cap: Capture, ch: int, a: int | None = None, b: int | None = None) -> dict:
    sr = cap.samplerate
    tr = cap.trans[ch]
    init = cap.init[ch]
    lo = 0 if a is None else bisect.bisect_right(tr, a)
    hi = len(tr) if b is None else bisect.bisect_left(tr, b)
    out = {"edges": hi - lo, "rising": 0, "falling": 0, "freq": None, "period": None,
           "duty": None, "high_min": None, "high_max": None, "low_min": None, "low_max": None,
           "level": cap.level_at(ch, cap.samples - 1) if cap.samples else init}
    rises = []
    highs, lows = [], []
    for j in range(lo, hi):
        lvl = init ^ ((j + 1) & 1)
        if lvl:
            rises.append(tr[j])
            out["rising"] += 1
        else:
            out["falling"] += 1
        if j + 1 < hi:
            w = (tr[j + 1] - tr[j]) / sr
            (highs if lvl else lows).append(w)
    if len(rises) >= 2:
        period = (rises[-1] - rises[0]) / (len(rises) - 1) / sr
        if period > 0:
            out["period"] = period
            out["freq"] = 1.0 / period
    if highs:
        out["high_min"], out["high_max"] = min(highs), max(highs)
    if lows:
        out["low_min"], out["low_max"] = min(lows), max(lows)
    if highs and lows:
        mh, ml = sum(highs) / len(highs), sum(lows) / len(lows)
        out["duty"] = mh / (mh + ml) * 100.0
    return out


# ---------------------------------------------------------------------------
# 窗口抽取（给浏览器画图）
# ---------------------------------------------------------------------------
def window(cap: Capture, start: int, end: int, max_edges: int = 20000) -> dict:
    """返回 [start, end] 内每个通道的绘图数据。

    items 中数字为跳变点；[a, b, level] 表示 a..b 之间跳变过密（已抽稀），之后电平为 level。
    """
    start = max(0, int(start))
    end = max(start + 1, min(cap.samples, int(end)))
    max_edges = max(100, min(int(max_edges), 50000))
    chans = []
    for ch in range(cap.nch):
        tr = cap.trans[ch]
        init_full = cap.init[ch]
        lo = bisect.bisect_right(tr, start)
        hi = bisect.bisect_right(tr, end)
        level0 = init_full ^ (lo & 1)
        if hi - lo <= max_edges:
            items = tr[lo:hi]
            dense = False
        else:
            dense = True
            nb = max(1, max_edges // 2)
            w = (end - start) / nb
            items = []
            j = lo
            prev_bucket = None
            while j < hi:
                bkt = int((tr[j] - start) / w)
                k = j
                while k + 1 < hi and int((tr[k + 1] - start) / w) == bkt:
                    k += 1
                cnt = k - j + 1
                if cnt <= 2:
                    items.extend(tr[j:k + 1])
                else:
                    lv = init_full ^ ((k + 1) & 1)
                    if items and isinstance(items[-1], list) and prev_bucket == bkt - 1:
                        items[-1][1] = tr[k]
                        items[-1][2] = lv
                    else:
                        items.append([tr[j], tr[k], lv])
                prev_bucket = bkt
                j = k + 1
        chans.append({"index": ch, "init": level0, "items": items, "decimated": dense})
    return {"start": start, "end": end, "channels": chans}


# ---------------------------------------------------------------------------
# 协议解码
# ---------------------------------------------------------------------------
def _ascii(v: int) -> str:
    if 32 <= v < 127:
        return chr(v)
    return {10: "\\n", 13: "\\r", 9: "\\t", 0: "\\0"}.get(v, "·")


def detect_baud(cap: Capture, ch: int) -> float | None:
    tr = cap.trans[ch]
    if len(tr) < 3:
        return None
    widths = sorted(tr[j + 1] - tr[j] for j in range(len(tr) - 1) if tr[j + 1] > tr[j])
    if not widths:
        return None
    c = widths[0]
    ref = widths[min(3, len(widths) - 1)]
    if c < 0.6 * ref:          # 剔除毛刺
        c = ref
    near = [w for w in widths if 0.75 * c <= w <= 1.25 * c]
    bit = sum(near) / len(near)
    raw = cap.samplerate / bit
    best = min(UART_BAUDS, key=lambda b: abs(b - raw) / b)
    return float(best) if abs(best - raw) / best < 0.08 else round(raw)


def decode_uart(cap: Capture, rx: int, baud="auto", data_bits=8, parity="none", stop_bits=1.0,
                inverted=False, max_frames=20000):
    baud_used = detect_baud(cap, rx) if baud in (None, "", "auto") else float(baud)
    if not baud_used:
        raise InstrumentError("无法自动识别波特率（跳变太少），请手动选择", "bad_request")
    data_bits = int(data_bits)
    stop_bits = float(stop_bits)
    if not 5 <= data_bits <= 9:
        raise InstrumentError("数据位应为 5~9", "bad_request")
    bp = cap.samplerate / baud_used
    if bp < 3:
        raise InstrumentError(f"采样率太低：每位只有 {bp:.1f} 个采样点，建议采样率 ≥ 8×波特率", "bad_request")
    inv = 1 if inverted else 0
    tr = cap.trans[rx]

    def lvl(i):
        return cap.level_at(rx, i) ^ inv

    has_par = parity in ("even", "odd")
    n_core = 1 + data_bits + (1 if has_par else 0)
    ann, rows = [], []
    j = 0
    while j < len(tr) and len(rows) < max_frames:
        t = tr[j]
        if lvl(t) != 0:
            j += 1
            continue

        def mid(k):
            return int(t + (k + 0.5) * bp)

        last = mid(n_core + max(0, math.ceil(stop_bits) - 1))
        if last >= cap.samples:
            break
        if lvl(mid(0)) != 0:     # 起始位上的毛刺
            j += 1
            continue
        val = 0
        for k in range(data_bits):
            val |= lvl(mid(1 + k)) << k
        errors = []
        if has_par:
            ones = bin(val).count("1") + lvl(mid(1 + data_bits))
            if (parity == "even" and ones % 2) or (parity == "odd" and ones % 2 == 0):
                errors.append("校验错误")
        if any(lvl(mid(n_core + k)) != 1 for k in range(max(1, int(stop_bits)))):
            errors.append("帧错误")
        end = int(t + (n_core + stop_bits) * bp)
        text = f"{val:02X}" + (f" '{_ascii(val)}'" if data_bits <= 8 else "")
        ann.append({"ch": rx, "start": t, "end": end, "text": text,
                    "kind": "error" if errors else "data"})
        rows.append({"start": t, "end": end, "t": t / cap.samplerate, "protocol": "UART",
                     "value": val, "hex": f"0x{val:02X}", "ascii": _ascii(val) if data_bits <= 8 else "",
                     "info": "，".join(errors)})
        nxt = t + (n_core + 0.5) * bp
        j = bisect.bisect_right(tr, int(nxt))
    return ann, rows, {"baud": baud_used, "frames": len(rows),
                       "text": "".join(chr(r["value"]) if 32 <= r["value"] < 127 or r["value"] in (10, 13, 9) else "·"
                                       for r in rows if r["value"] is not None)[:4000]}


def decode_i2c(cap: Capture, scl: int, sda: int, max_items=40000):
    events = [(t, 0) for t in cap.trans[scl]] + [(t, 1) for t in cap.trans[sda]]
    events.sort()
    lv_scl, lv_sda = cap.init[scl], cap.init[sda]
    ann, rows = [], []
    in_frame = False
    first = True
    rw = 0
    bits, at = [], []
    half_hint = None
    for t, which in events:
        if len(ann) > max_items:
            break
        if which == 0:
            lv_scl ^= 1
            if lv_scl and in_frame:
                bits.append(lv_sda)
                at.append(t)
                if len(bits) == 9:
                    val = 0
                    for b in bits[:8]:
                        val = (val << 1) | b
                    ack = bits[8]
                    half = max(1, (at[8] - at[0]) // 16)
                    half_hint = half
                    s0, s1 = at[0] - half, at[7] + half
                    if first:
                        rw = val & 1
                        addr = val >> 1
                        text = f"地址 0x{addr:02X} {'读' if rw else '写'}"
                        ann.append({"ch": sda, "start": s0, "end": s1, "text": text, "kind": "addr"})
                        rows.append({"start": s0, "end": s1, "t": s0 / cap.samplerate, "protocol": "I²C",
                                     "value": val, "hex": f"0x{addr:02X}", "ascii": "",
                                     "info": f"地址（{'读' if rw else '写'}）{'NACK' if ack else 'ACK'}"})
                        first = False
                    else:
                        ann.append({"ch": sda, "start": s0, "end": s1, "text": f"{val:02X}", "kind": "data"})
                        rows.append({"start": s0, "end": s1, "t": s0 / cap.samplerate, "protocol": "I²C",
                                     "value": val, "hex": f"0x{val:02X}", "ascii": _ascii(val),
                                     "info": f"{'读' if rw else '写'}数据 {'NACK' if ack else 'ACK'}"})
                    ann.append({"ch": sda, "start": at[8] - half, "end": at[8] + half,
                                "text": "N" if ack else "A", "kind": "nack" if ack else "ack"})
                    bits, at = [], []
        else:
            lv_sda ^= 1
            if lv_scl:
                w = half_hint or max(1, int(cap.samplerate * 2.5e-6))
                if lv_sda == 0:
                    ann.append({"ch": sda, "start": t - w, "end": t + w, "text": "Sr" if in_frame else "S",
                                "kind": "start"})
                    in_frame, first = True, True
                    bits, at = [], []
                else:
                    ann.append({"ch": sda, "start": t - w, "end": t + w, "text": "P", "kind": "stop"})
                    in_frame = False
                    bits, at = [], []
    return ann, rows, {"bytes": len(rows)}


def decode_spi(cap: Capture, sck: int, mosi=None, miso=None, cs=None, cpol=0, cpha=0,
               bit_order="msb", word_bits=8, cs_active="low", max_words=40000):
    if mosi is None and miso is None:
        raise InstrumentError("SPI 至少需要指定 MOSI 或 MISO", "bad_request")
    word_bits = int(word_bits)
    if not 1 <= word_bits <= 32:
        raise InstrumentError("字长应为 1~32 位", "bad_request")
    on_rising = int(cpol) == int(cpha)
    cs_level = 0 if cs_active == "low" else 1
    tr = cap.trans[sck]
    init = cap.init[sck]
    ann, rows = [], []
    bm, bs, at = [], [], []
    epoch = None
    for j, t in enumerate(tr):
        rising = (init ^ ((j + 1) & 1)) == 1
        if rising != on_rising:
            continue
        if cs is not None:
            if cap.level_at(cs, t) != cs_level:
                bm, bs, at = [], [], []
                continue
            e = bisect.bisect_right(cap.trans[cs], t)
            if e != epoch:
                bm, bs, at = [], [], []
                epoch = e
        if mosi is not None:
            bm.append(cap.level_at(mosi, t))
        if miso is not None:
            bs.append(cap.level_at(miso, t))
        at.append(t)
        if len(at) == word_bits:
            def val(bits):
                if not bits:
                    return None
                seq = bits if bit_order == "msb" else bits[::-1]
                v = 0
                for b in seq:
                    v = (v << 1) | b
                return v
            vm, vs = val(bm), val(bs)
            half = max(1, (at[-1] - at[0]) // (2 * max(1, word_bits - 1))) if word_bits > 1 else 1
            s0, s1 = at[0] - half, at[-1] + half
            width = (word_bits + 3) // 4
            if vm is not None:
                ann.append({"ch": mosi, "start": s0, "end": s1, "text": f"{vm:0{width}X}", "kind": "data"})
            if vs is not None:
                ann.append({"ch": miso, "start": s0, "end": s1, "text": f"{vs:0{width}X}", "kind": "data2"})
            parts = []
            if vm is not None:
                parts.append(f"MOSI 0x{vm:0{width}X}")
            if vs is not None:
                parts.append(f"MISO 0x{vs:0{width}X}")
            main = vm if vm is not None else vs
            rows.append({"start": s0, "end": s1, "t": s0 / cap.samplerate, "protocol": "SPI",
                         "value": main, "hex": " / ".join(parts), "ascii": _ascii(main) if word_bits == 8 else "",
                         "info": ""})
            bm, bs, at = [], [], []
            if len(rows) >= max_words:
                break
    return ann, rows, {"words": len(rows)}


def _opt_ch(v):
    if v in (None, "", "none", -1, "-1"):
        return None
    return int(v)


DECODERS = {
    "uart": {
        "label": "UART 串口",
        "channels": [{"key": "rx", "label": "数据线", "required": True}],
        "options": [
            {"key": "baud", "label": "波特率", "type": "select", "default": "auto",
             "options": [{"value": "auto", "label": "自动识别"}] + [{"value": b, "label": str(b)} for b in UART_BAUDS]},
            {"key": "data_bits", "label": "数据位", "type": "select", "default": 8,
             "options": [{"value": b, "label": str(b)} for b in (5, 6, 7, 8, 9)]},
            {"key": "parity", "label": "校验", "type": "select", "default": "none",
             "options": [{"value": "none", "label": "无"}, {"value": "even", "label": "偶校验"},
                         {"value": "odd", "label": "奇校验"}]},
            {"key": "stop_bits", "label": "停止位", "type": "select", "default": 1,
             "options": [{"value": 1, "label": "1"}, {"value": 1.5, "label": "1.5"}, {"value": 2, "label": "2"}]},
            {"key": "inverted", "label": "反相（空闲低电平）", "type": "bool", "default": False},
        ],
    },
    "i2c": {
        "label": "I²C",
        "channels": [{"key": "scl", "label": "SCL", "required": True},
                     {"key": "sda", "label": "SDA", "required": True}],
        "options": [],
    },
    "spi": {
        "label": "SPI",
        "channels": [{"key": "sck", "label": "SCK", "required": True},
                     {"key": "mosi", "label": "MOSI", "required": False},
                     {"key": "miso", "label": "MISO", "required": False},
                     {"key": "cs", "label": "CS", "required": False}],
        "options": [
            {"key": "mode", "label": "模式 (CPOL/CPHA)", "type": "select", "default": 0,
             "options": [{"value": m, "label": f"模式 {m}（CPOL={m >> 1}, CPHA={m & 1}）"} for m in range(4)]},
            {"key": "bit_order", "label": "位序", "type": "select", "default": "msb",
             "options": [{"value": "msb", "label": "高位在前"}, {"value": "lsb", "label": "低位在前"}]},
            {"key": "word_bits", "label": "字长", "type": "select", "default": 8,
             "options": [{"value": b, "label": f"{b} 位"} for b in (4, 8, 9, 12, 16, 24, 32)]},
            {"key": "cs_active", "label": "片选有效电平", "type": "select", "default": "low",
             "options": [{"value": "low", "label": "低有效"}, {"value": "high", "label": "高有效"}]},
        ],
    },
}


def decode(cap: Capture, protocol: str, channels: dict, options: dict):
    if cap is None:
        raise InstrumentError("还没有采集数据", "bad_request")
    spec = DECODERS.get(protocol)
    if not spec:
        raise InstrumentError(f"不支持的协议：{protocol}", "bad_request")
    chs = {}
    for c in spec["channels"]:
        v = _opt_ch((channels or {}).get(c["key"]))
        if v is not None and not 0 <= v < cap.nch:
            raise InstrumentError(f"{c['label']} 通道号超出范围", "bad_request")
        if c["required"] and v is None:
            raise InstrumentError(f"请为 {c['label']} 选择通道", "bad_request")
        chs[c["key"]] = v
    o = {opt["key"]: (options or {}).get(opt["key"], opt["default"]) for opt in spec["options"]}
    try:
        if protocol == "uart":
            return decode_uart(cap, chs["rx"], o["baud"], int(o["data_bits"]), o["parity"],
                               float(o["stop_bits"]), o["inverted"] in (True, "true", "1", 1))
        if protocol == "i2c":
            return decode_i2c(cap, chs["scl"], chs["sda"])
        mode = int(o["mode"])
        return decode_spi(cap, chs["sck"], chs["mosi"], chs["miso"], chs["cs"], mode >> 1, mode & 1,
                          o["bit_order"], int(o["word_bits"]), o["cs_active"])
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"解码参数无效：{exc}", "bad_request") from exc


# ---------------------------------------------------------------------------
# 协议解码（sigrok / DSView 解码器引擎 + 内置解码器兜底）
# ---------------------------------------------------------------------------
BUILTIN_PREFIX = "builtin:"
TABLE_SKIP_HINTS = ("bit", "Bit", "位")   # 表格默认隐藏逐位注解行


def _builtin_meta(key: str, spec: dict) -> dict:
    """把内置解码器描述转换成与引擎一致的元数据格式。"""
    req = [c for c in spec["channels"] if c["required"]]
    opt = [c for c in spec["channels"] if not c["required"]]
    options = []
    for o in spec["options"]:
        if o.get("type") == "bool":
            vals = ["no", "yes"]
            default = "yes" if o["default"] else "no"
        else:
            vals = [x["value"] for x in o.get("options", [])] or None
            default = o["default"]
        options.append({"id": o["key"], "desc": o["label"], "default": default, "values": vals})
    return {
        "id": BUILTIN_PREFIX + key, "dir": "", "name": spec["label"] + "（内置）",
        "longname": spec["label"], "desc": "内置简易解码器（未找到 DSView 解码器时使用）",
        "license": "", "inputs": ["logic"], "outputs": [], "tags": ["内置"],
        "channels": [{"id": c["key"], "name": c["label"], "desc": ""} for c in req],
        "optional_channels": [{"id": c["key"], "name": c["label"], "desc": ""} for c in opt],
        "options": options,
        "annotations": [["data", "数据"], ["mark", "标记"], ["error", "错误"]],
        "annotation_types": ["", "", ""],
        "annotation_rows": [["data", "数据", [0, 1, 2]]],
        "binary": [],
        "builtin": True,
    }


def engine_status() -> dict:
    try:
        from .srd import engine
        return engine.status()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "message": f"解码引擎加载失败：{exc}", "count": 0, "failed": {}, "dir": ""}


def decoder_list() -> list:
    """全部可用解码器元数据：DSView/sigrok 解码器在前，内置解码器在后。"""
    out = []
    if engine_status()["available"]:
        from .srd import engine
        out.extend(engine.list_decoders())
    out.extend(_builtin_meta(k, v) for k, v in DECODERS.items())
    return out


def _run_builtin(cap: Capture, item: dict, index: int) -> dict:
    key = item["id"][len(BUILTIN_PREFIX):]
    opts = dict(item.get("options") or {})
    spec = DECODERS.get(key)
    if spec is None:
        raise InstrumentError(f"没有内置解码器 {key}", "bad_request")
    for o in spec["options"]:
        if o.get("type") == "bool" and o["key"] in opts:
            opts[o["key"]] = opts[o["key"]] in (True, "yes", "true", "1", 1)
    ann, _rows, info = decode(cap, key, item.get("channels") or {}, opts)
    kind_cls = {"data": 0, "addr": 0, "error": 2, "nack": 2}
    anns = [{"start": a["start"], "end": a["end"], "decoder": item["id"], "decoder_index": index,
             "row": "data", "row_desc": "数据", "ann": kind_cls.get(a.get("kind"), 1),
             "ann_id": a.get("kind", "data"), "texts": [a["text"]]} for a in ann]
    return {"annotations": anns,
            "rows": [{"decoder": item["id"], "decoder_name": spec["label"] + "（内置）",
                      "decoder_index": index, "row": "data", "desc": "数据", "count": len(anns)}],
            "binary": [], "errors": [], "logs": [], "truncated": False, "elapsed_s": 0.0,
            "stack": [{"id": item["id"], "name": spec["label"], "options": opts}], "info": info}


def decode_stack(cap: Capture, stack: list, start: int | None = None, end: int | None = None,
                 num_format: str = "hex", max_annotations: int = 200000, timeout_s: float = 30.0) -> dict:
    """运行一个解码栈。stack 中通道映射的值是本次采集的通道序号（0..nch-1）。"""
    if cap is None:
        raise InstrumentError("还没有采集数据", "bad_request")
    if not stack or not isinstance(stack, list):
        raise InstrumentError("请先选择解码器", "bad_request")
    first = stack[0]
    if start is not None or end is not None:
        a = max(0, int(start or 0))
        b = min(cap.samples, int(end if end is not None else cap.samples))
        if b <= a:
            raise InstrumentError("解码区间无效（结束点必须在起始点之后）", "bad_request")
        start, end = a, b
    if str(first.get("id", "")).startswith(BUILTIN_PREFIX):
        if start is not None:
            # 内置解码器：在区间内解码，再把位置换回整段数据的坐标
            res = _run_builtin(cap.crop(start, end), first, 0)
            for a in res["annotations"]:
                a["start"] += start
                a["end"] += start
            return res
        return _run_builtin(cap, first, 0)
    st = engine_status()
    if not st["available"]:
        raise InstrumentError(st["message"], "unsupported")
    from .srd import engine
    chans = {i: (cap.init[i], cap.trans[i]) for i in range(cap.nch)}
    clean = []
    for item in stack:
        mapping = {}
        for k, v in (item.get("channels") or {}).items():
            v = _opt_ch(v)
            if v is not None:
                if not 0 <= v < cap.nch:
                    raise InstrumentError(f"通道 {k} 超出范围", "bad_request")
                mapping[str(k)] = v
        clean.append({"id": str(item.get("id", "")), "channels": mapping, "options": item.get("options") or {}})
    try:
        return engine.run(cap.samplerate, cap.samples, chans, clean, start or 0, end,
                          max_annotations=max_annotations, timeout_s=timeout_s, num_format=num_format)
    except ValueError as exc:
        raise InstrumentError(str(exc), "bad_request") from exc


class DecodeResult:
    """一次解码（可含多个解码栈）的结果缓存，支持按时间窗口取注解与分页表格。"""

    def __init__(self, cap: Capture, stacks: list, results: list):
        self.capture_id = cap.id
        self.samplerate = cap.samplerate
        self.samples = cap.samples
        self.stacks = stacks
        self.rows: list = []          # 行描述（顺序即显示顺序）
        self.by_row: dict = {}        # 行 key → (起点列表, 注解列表)
        self.errors: list = []
        self.truncated = False
        self.elapsed = 0.0
        self.binary: list = []
        for si, res in enumerate(results):
            self.errors += [f"解码栈 {si + 1}：{e}" for e in res["errors"]]
            self.truncated |= bool(res["truncated"])
            self.elapsed += res["elapsed_s"]
            for b in res.get("binary", []):
                self.binary.append({"stack": si, **b})
            groups: dict = {}
            for a in res["annotations"]:
                a["_key"] = f"{si}:{a['decoder_index']}:{a['row']}"
                groups.setdefault(a["_key"], []).append(a)
            for r in res["rows"]:
                key = f"{si}:{r['decoder_index']}:{r['row']}"
                anns = groups.get(key, [])
                anns.sort(key=lambda x: x["start"])
                self.by_row[key] = ([a["start"] for a in anns], anns)
                self.rows.append({"key": key, "stack": si, "decoder": r["decoder"],
                                  "decoder_name": r.get("decoder_name", r["decoder"]),
                                  "decoder_index": r["decoder_index"], "row": r["row"], "desc": r["desc"],
                                  "count": len(anns),
                                  "table": not any(h in (r["desc"] + " " + r["row"]) for h in TABLE_SKIP_HINTS)})

    def summary(self) -> dict:
        return {"capture_id": self.capture_id, "rows": self.rows, "errors": self.errors,
                "truncated": self.truncated, "elapsed_s": round(self.elapsed, 3),
                "total": sum(r["count"] for r in self.rows), "binary": self.binary}

    def window(self, start: int, end: int, max_per_row: int = 2500, buckets: int = 300) -> dict:
        """窗口内各行注解；过密的行改为按区段计数（dense）。"""
        out = {}
        span = max(1, end - start)
        for key, (starts, anns) in self.by_row.items():
            if not anns:
                continue
            lo = bisect.bisect_left(starts, start)
            back = lo
            while back > 0 and lo - back < 64 and anns[back - 1]["end"] >= start:
                back -= 1
            hi = bisect.bisect_left(starts, end)
            items = anns[back:hi]
            if len(items) <= max_per_row:
                out[key] = {"items": [[a["start"], a["end"], a["ann"], a["texts"]] for a in items]}
            else:
                counts = [0] * buckets
                for a in items:
                    b = int((max(a["start"], start) - start) * buckets / span)
                    counts[min(buckets - 1, max(0, b))] += 1
                out[key] = {"dense": [[start + int(i * span / buckets), start + int((i + 1) * span / buckets), c]
                                      for i, c in enumerate(counts) if c]}
        return out

    def _stream(self, keys, ql):
        import heapq
        lists = [self.by_row[k][1] for k in keys if k in self.by_row]
        stream = heapq.merge(*lists, key=lambda a: a["start"]) if lists else iter(())
        for a in stream:
            if ql:
                text = a["texts"][0] if a["texts"] else ""
                if ql not in text.lower() and ql not in a.get("hex", "").lower():
                    continue
            yield a

    def table(self, rows: list | None, q: str = "", offset: int = 0, limit: int = 500,
              around: int | None = None) -> dict:
        """分页表格；around 给定时自动定位到起点 >= around 的第一行附近。"""
        keys = rows if rows else [r["key"] for r in self.rows if r["table"]]
        meta = {r["key"]: r for r in self.rows}
        ql = q.strip().lower()
        focus = None
        if around is not None:
            for i, a in enumerate(self._stream(keys, ql)):
                if a["start"] >= around:
                    focus = i
                    break
            if focus is not None:
                offset = max(0, focus - limit // 4)
        out, total = [], 0
        for a in self._stream(keys, ql):
            text = a["texts"][0] if a["texts"] else ""
            if offset <= total < offset + limit:
                r = meta.get(a["_key"], {})
                out.append({"start": a["start"], "end": a["end"],
                            "t": a["start"] / self.samplerate if self.samplerate else 0,
                            "decoder": r.get("decoder_name", a["decoder"]), "row": r.get("desc", a["row_desc"]),
                            "key": a["_key"], "text": text, "texts": a["texts"], "hex": a.get("hex", ""),
                            "ann": a["ann"]})
            total += 1
        return {"rows": out, "total": total, "offset": offset, "focus": focus}


def decode_many(cap: Capture, stacks: list, num_format: str = "hex", timeout_s: float = 30.0,
                rng_start=None, rng_end=None) -> DecodeResult:
    if not stacks:
        raise InstrumentError("请先添加解码器", "bad_request")
    if len(stacks) > 8:
        raise InstrumentError("最多同时运行 8 个解码栈", "bad_request")
    results, plain = [], []
    for st in stacks:
        layers, a, b = _stack_range(st, rng_start, rng_end)
        plain.append(layers)
        results.append(decode_stack(cap, layers, a, b, num_format=num_format, timeout_s=timeout_s))
    return DecodeResult(cap, plain, results)


def _stack_range(st, g_start=None, g_end=None):
    """解码栈可以是层列表，也可以是 {"layers": [...], "start": 采样点, "end": 采样点}；
    区间也可以写在第一层里，或作为整次解码的全局 start/end。返回 (层列表, start, end)。"""
    if isinstance(st, dict):
        layers = st.get("layers") or st.get("stack") or []
        a, b = st.get("start"), st.get("end")
    else:
        layers = st
        first = st[0] if st else {}
        a, b = first.get("start"), first.get("end")
    a = g_start if a is None else a
    b = g_end if b is None else b
    return layers, (None if a is None else int(float(a))), (None if b is None else int(float(b)))


# ---------------------------------------------------------------------------
# 模拟器
# ---------------------------------------------------------------------------
class _Wave:
    def __init__(self, init):
        self.init = init
        self.ev: list = []

    def set(self, t, lv):
        self.ev.append((t, lv))


def _sim_signals(t0: float, t1: float):
    """在 [t0, t1] 时间段生成 16 路模拟信号，返回 _Wave 列表。"""
    w = [_Wave(1), _Wave(1), _Wave(1), _Wave(0), _Wave(0), _Wave(0), _Wave(1), _Wave(0)] + \
        [_Wave(0) for _ in range(8)]
    # D0 UART 115200 8N1，每 2 ms 一帧文本
    baud = 115200.0
    bt = 1.0 / baud
    period = 2e-3
    n = int(t0 // period) - 1
    while n * period + 0.1e-3 < t1:
        ts = n * period + 0.1e-3
        text = f"Hello LAB #{n % 1000:03d}\r\n".encode()
        for byte in text:
            bits = [0] + [(byte >> k) & 1 for k in range(8)] + [1]
            for k, b in enumerate(bits):
                w[0].set(ts + k * bt, b)
            ts += 11 * bt
        n += 1
    # D1 SCL / D2 SDA：I²C 100 kHz，每 2 ms 写寄存器 + 读两个字节
    T = 10e-6
    n = int(t0 // period) - 1
    while n * period + 0.3e-3 < t1:
        t = n * period + 0.3e-3
        scl, sda = w[1], w[2]

        def byte_tx(t, val, ack):
            for b in [(val >> (7 - i)) & 1 for i in range(8)] + [ack]:
                sda.set(t + T / 4, b)
                scl.set(t + T / 2, 1)
                scl.set(t + T, 0)
                t += T
            return t
        sda.set(t, 0)                 # START
        scl.set(t + T / 2, 0)
        t += T / 2
        t = byte_tx(t, 0x50 << 1, 0)
        t = byte_tx(t, 0x10, 0)
        sda.set(t + T / 4, 1)          # 重复起始
        scl.set(t + T / 2, 1)
        sda.set(t + 3 * T / 4, 0)
        scl.set(t + T, 0)
        t += T
        t = byte_tx(t, (0x50 << 1) | 1, 0)
        t = byte_tx(t, (n * 7) & 0xFF, 0)
        t = byte_tx(t, 0x5A, 1)
        sda.set(t + T / 4, 0)          # STOP
        scl.set(t + T / 2, 1)
        sda.set(t + T, 1)
        n += 1
    # D3 SCK D4 MOSI D5 MISO D6 CS：SPI 模式 0，1 MHz，每 1 ms 读 JEDEC ID
    T = 1e-6
    sp = 1e-3
    n = int(t0 // sp) - 1
    while n * sp + 0.5e-3 < t1:
        t = n * sp + 0.5e-3
        sck, mo, mi, cs = w[3], w[4], w[5], w[6]
        cs.set(t, 0)
        t += T
        for vm, vs in ((0x9F, 0xFF), (0x00, 0xEF), (0x00, 0x40), (0x00, 0x18 + (n & 7))):
            for i in range(8):
                mo.set(t, (vm >> (7 - i)) & 1)
                mi.set(t, (vs >> (7 - i)) & 1)
                sck.set(t + T / 2, 1)
                sck.set(t + T, 0)
                t += T
        cs.set(t + T / 2, 1)
        mo.set(t + T / 2, 0)
        mi.set(t + T / 2, 0)
        n += 1
    # D7 1 kHz 时钟
    k = int(t0 // 0.5e-3) - 1
    while k * 0.5e-3 < t1:
        w[7].set(k * 0.5e-3, (k + 1) % 2)
        k += 1
    # D8 PWM 20 kHz，占空比 25%
    per = 50e-6
    k = int(t0 // per) - 1
    while k * per < t1:
        w[8].set(k * per, 1)
        w[8].set(k * per + per * 0.25, 0)
        k += 1
    # D9–D12 4 位二进制计数器（10 kHz 计数时钟，CNT0 为最低位）
    tick = 100e-6
    k = int(t0 // tick) - 1
    while k * tick < t1:
        for b in range(4):
            w[9 + b].set(k * tick, (k >> b) & 1)
        k += 1
    # D13 100 kHz 时钟
    half = 5e-6
    k = int(t0 // half) - 1
    while k * half < t1:
        w[13].set(k * half, (k + 1) % 2)
        k += 1
    # D14 50 Hz 方波；D15 空闲（低电平）
    k = int(t0 // 10e-3) - 1
    while k * 10e-3 < t1:
        w[14].set(k * 10e-3, (k + 1) % 2)
        k += 1
    return w


def sim_capture(samplerate: float, samples: int, trigger=None, pretrigger: float = 10.0) -> tuple:
    """返回 (Capture, 提示信息)。trigger 为触发设置（新旧格式均可）。"""
    note = ""
    max_samples = int(SIM_MAX_DURATION * samplerate)
    if samples > max_samples:
        samples = max_samples
        note = f"模拟器单次最长 {SIM_MAX_DURATION:g} s，已截短为 {samples} 个采样点"
    spec = None
    if trigger:
        spec = validate_trigger(trigger if "mode" in trigger else {**trigger, "position": pretrigger})
        if spec["mode"] == "none":
            spec = None
    extra = 0
    if spec:
        # 多生成一段数据用来找触发点（模拟信号最慢的周期是 D14 的 20 ms）
        extra = min(max(samples, int(25e-3 * samplerate)), max(max_samples - samples, int(5e-3 * samplerate)))
    total = samples + extra
    t0 = (time.time() % 3600.0)
    dur = total / samplerate
    waves = _sim_signals(t0, t0 + dur)
    changes, init = [], []
    for wv in waves:
        wv.ev.sort(key=lambda e: e[0])
        lv0 = wv.init
        ev = []
        for t, lv in wv.ev:
            if t < t0:
                lv0 = lv
            else:
                ev.append((int((t - t0) * samplerate), lv))
        init.append(lv0)
        changes.append(ev)
    cap = from_changes(changes, init, samplerate, total, SIM_NAMES, "模拟器")
    if spec:
        cap, hit = position_capture(cap, spec, samples)
        if not hit:
            note = (note + "；" if note else "") + f"在 {extra / samplerate * 1e3:.1f} ms 内没有找到触发条件，返回未触发数据"
    return cap, note


# ---------------------------------------------------------------------------
# 触发（与 DSView 触发面板相同的三种方式）：设置校验 + 在边沿数据上查找触发点（软件触发）
# ---------------------------------------------------------------------------
TRIG_CHARS = "X01RFC"
MAX_TRIG_STAGES = 16


def validate_trigger(spec, nch: int = 16) -> dict:
    """校验并规范化触发设置（兼容旧格式 {"type": "rising", "channel": 3}）。"""
    from .dslogic import normalize_trigger
    t = normalize_trigger(spec)
    mode = t.get("mode", "none")
    if mode not in ("none", "simple", "advanced", "serial"):
        raise InstrumentError(f"未知触发方式：{mode}", "bad_request")
    try:
        pos = float(t.get("position", 10))
    except (TypeError, ValueError) as exc:
        raise InstrumentError("触发位置必须是数字", "bad_request") from exc
    if not 0 <= pos <= 100:
        raise InstrumentError("触发位置范围 0 ~ 100 %", "bad_request")
    out = {"mode": mode, "position": pos}

    def chk_map(d, what):
        res = {}
        for k, v in (d or {}).items():
            try:
                ch = int(k)
            except (TypeError, ValueError) as exc:
                raise InstrumentError(f"{what}：通道号无效 {k}", "bad_request") from exc
            c = str(v).upper()[:1] or "X"
            if c not in TRIG_CHARS:
                raise InstrumentError(f"{what}：条件只能是 X 0 1 R F C", "bad_request")
            if not 0 <= ch < max(nch, 1):
                raise InstrumentError(f"{what}：通道 D{ch} 不存在", "bad_request")
            if c != "X":
                res[str(ch)] = c
        return res

    def chk_pat(p, what):
        p = str(p or "").upper().replace(" ", "")
        if any(c not in TRIG_CHARS for c in p):
            raise InstrumentError(f"{what}：条件只能是 X 0 1 R F C", "bad_request")
        return p[:32]

    out["simple"] = chk_map(t.get("simple"), "简单触发")
    adv = t.get("advanced") or {}
    lst = []
    for i, st in enumerate((adv.get("list") or [])[:MAX_TRIG_STAGES]):
        logic = str(st.get("logic", "and")).lower()
        if logic not in ("and", "or"):
            raise InstrumentError(f"第 {i + 1} 级：逻辑只能是 and / or", "bad_request")
        try:
            count = int(st.get("count0", st.get("count", 1)) or 1)
        except (TypeError, ValueError) as exc:
            raise InstrumentError(f"第 {i + 1} 级：计数必须是整数", "bad_request") from exc
        if not 1 <= count <= 65535:
            raise InstrumentError(f"第 {i + 1} 级：计数范围 1 ~ 65535", "bad_request")
        lst.append({"value0": chk_pat(st.get("value0"), f"第 {i + 1} 级"),
                    "value1": chk_pat(st.get("value1"), f"第 {i + 1} 级"),
                    "logic": logic, "inv0": bool(st.get("inv0")), "inv1": bool(st.get("inv1")),
                    "count0": count, "count1": int(st.get("count1", 0) or 0),
                    "contiguous": bool(st.get("contiguous", st.get("contiguous0", False)))})
    stages = int(adv.get("stages", len(lst) or 1) or 1)
    if not 1 <= stages <= MAX_TRIG_STAGES:
        raise InstrumentError(f"触发级数范围 1 ~ {MAX_TRIG_STAGES}", "bad_request")
    while len(lst) < stages:
        lst.append({"value0": "", "value1": "", "logic": "and", "inv0": False, "inv1": False,
                    "count0": 1, "count1": 0, "contiguous": False})
    out["advanced"] = {"stages": stages, "list": lst}
    ser = t.get("serial") or {}
    try:
        bits = int(ser.get("bits", 8))
        data_ch = int(ser.get("data_channel", 0))
        value = int(ser.get("value", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise InstrumentError("串行触发：位数、数据通道、数据值必须是整数", "bad_request") from exc
    if not 1 <= bits <= 16:
        raise InstrumentError("串行触发：数据位数范围 1 ~ 16", "bad_request")
    if not 0 <= data_ch < max(nch, 1):
        raise InstrumentError("串行触发：数据通道不存在", "bad_request")
    out["serial"] = {"start": chk_map(ser.get("start"), "串行触发起始标志"),
                     "stop": chk_map(ser.get("stop"), "串行触发停止标志"),
                     "clock": chk_map(ser.get("clock"), "串行触发时钟标志"),
                     "data_channel": data_ch, "bits": bits, "value": value & 0xFFFF}
    if ser.get("value_pattern"):
        out["serial"]["value_pattern"] = chk_pat(ser["value_pattern"], "串行触发数据值")
    if mode == "serial" and not out["serial"]["clock"]:
        raise InstrumentError("串行触发需要设置时钟标志（例如时钟通道 R）", "bad_request")
    return out


def trigger_summary(t: dict) -> str:
    m = (t or {}).get("mode", "none")
    if m == "none":
        return "不触发"
    if m == "simple":
        return "简单：" + "，".join(f"D{k}={v}" for k, v in sorted(t.get("simple", {}).items(), key=lambda x: int(x[0]))) \
            if t.get("simple") else "简单（未设置条件）"
    if m == "advanced":
        return f"高级：{t['advanced']['stages']} 级"
    return f"串行：D{t['serial']['data_channel']}，{t['serial']['bits']} 位"


class _TrigView:
    """在 Capture 上按硬件通道号查电平 / 边沿。"""

    def __init__(self, cap: "Capture"):
        self.cap = cap
        self.k = {hw: k for k, hw in enumerate(cap.indices)}

    def has(self, ch: int) -> bool:
        return ch in self.k

    def level(self, ch: int, i: int) -> int:
        k = self.k.get(ch)
        return 0 if k is None else self.cap.level_at(k, i)

    def edge(self, ch: int, i: int) -> str | None:
        """采样点 i 处是否为边沿：返回 'R' / 'F' / None（边沿记在电平改变后的第一个点）。"""
        k = self.k.get(ch)
        if k is None:
            return None
        tr = self.cap.trans[k]
        j = bisect.bisect_left(tr, i)
        if j < len(tr) and tr[j] == i:
            return "R" if self.cap.level_at(k, i) else "F"
        return None

    def edges_from(self, chans, start: int):
        """所有相关通道在 start 之后的边沿位置（升序去重）。"""
        out = set()
        for ch in chans:
            k = self.k.get(ch)
            if k is None:
                continue
            tr = self.cap.trans[k]
            out.update(tr[bisect.bisect_left(tr, start):])
        return sorted(out)


def _pat_map(p) -> dict:
    """"XX1R" 字符串（第 i 个字符 = 通道 i）或 {"3": "R"} → {3: 'R'}（去掉 X）。"""
    if isinstance(p, dict):
        return {int(k): str(v).upper() for k, v in p.items() if str(v).upper() != "X"}
    return {i: c for i, c in enumerate(str(p or "").upper()) if c != "X"}


def _match(view: _TrigView, pat: dict, i: int, edges_ok: bool = True) -> bool:
    for ch, c in pat.items():
        if c in "01":
            if view.level(ch, i) != int(c):
                return False
        else:
            if not edges_ok:
                return False
            e = view.edge(ch, i)
            if e is None or (c == "R" and e != "R") or (c == "F" and e != "F"):
                return False
    return True


def _stage_find(view: _TrigView, st: dict, start: int, end: int) -> int | None:
    """高级触发的一级：从 start 起找第 count 次满足条件的采样点（contiguous 时要求连续）。"""
    p0, p1 = _pat_map(st.get("value0")), _pat_map(st.get("value1"))
    inv0, inv1 = bool(st.get("inv0")), bool(st.get("inv1"))
    use_and = st.get("logic", "and") == "and"
    count = max(1, int(st.get("count0", 1) or 1))
    contiguous = bool(st.get("contiguous"))

    def cond(i, edges_ok=True):
        a = (_match(view, p0, i, edges_ok) if p0 else True) != inv0
        b = (_match(view, p1, i, edges_ok) if p1 else True) != inv1
        return (a and b) if use_and else (a or b)

    chans = set(p0) | set(p1)
    events = [e for e in view.edges_from(chans, start) if e < end]
    ev_set = set(events)
    seen = 0
    pos = start
    bounds = events + [end]
    for nxt in bounds:
        # 区间 [pos, nxt) 内电平不变、没有边沿（pos 本身若是边沿点在下面单独判断）
        if pos < nxt:
            first = pos
            if pos in ev_set or pos == start:
                ok = cond(pos)
                if ok:
                    seen += 1
                    if seen >= count:
                        return pos
                elif contiguous:
                    seen = 0
                first = pos + 1
            if first < nxt:
                ok = cond(first, edges_ok=False)
                n = nxt - first
                if ok:
                    if seen + n >= count:
                        return first + (count - seen) - 1
                    seen += n
                elif contiguous:
                    seen = 0
        pos = nxt
    return None


def find_trigger(cap: "Capture", spec: dict, start: int = 0, end: int | None = None) -> int | None:
    """在采集数据上查找第一个满足触发条件的采样点；mode=none 返回 None。"""
    if not spec or spec.get("mode", "none") == "none" or cap.samples <= 0:
        return None
    end = cap.samples if end is None else min(end, cap.samples)
    view = _TrigView(cap)
    mode = spec["mode"]
    if mode == "simple":
        pat = _pat_map(spec.get("simple") or {})
        if not pat:
            return None
        if any(not view.has(ch) for ch in pat):
            return None
        edge_chs = [ch for ch, c in pat.items() if c in "RFC"]
        if edge_chs:
            cands = view.edges_from([edge_chs[0]], start)
        else:
            cands = [start] + view.edges_from(list(pat), start)
        for i in cands:
            if i >= end:
                break
            if _match(view, pat, i):
                return i
        return None
    if mode == "advanced":
        adv = spec.get("advanced") or {}
        stages = (adv.get("list") or [])[: int(adv.get("stages", 1) or 1)]
        pos = start
        hit = None
        for st in stages:
            hit = _stage_find(view, st, pos, end)
            if hit is None:
                return None
            pos = hit + 1
        return hit
    if mode == "serial":
        ser = spec.get("serial") or {}
        p_start, p_stop, p_clk = _pat_map(ser.get("start")), _pat_map(ser.get("stop")), _pat_map(ser.get("clock"))
        if not p_clk:
            return None
        from .dslogic import serial_value_pattern
        bits = int(ser.get("bits", 8))
        vpat = serial_value_pattern(ser, bits)
        data_ch = int(ser.get("data_channel", 0))
        chans = set(p_start) | set(p_stop) | set(p_clk)
        started = not p_start
        reg = nb = 0
        for i in [start] + view.edges_from(chans, start + 1):
            if i >= end:
                break
            if not started:
                if _match(view, p_start, i):
                    started = True
                    reg = nb = 0
                continue
            if p_stop and _match(view, p_stop, i):
                started = not p_start
                reg = nb = 0
                continue
            if _match(view, p_clk, i):
                reg = ((reg << 1) | view.level(data_ch, i)) & 0xFFFF
                nb += 1
                if nb >= bits:
                    if all(c == "X" or ((reg >> b) & 1) == int(c) for b, c in enumerate(vpat[:bits])):
                        return i
                    reg = nb = 0
        return None
    return None


def position_capture(cap: "Capture", spec: dict, samples: int, search_from: int = 0):
    """软件触发：找触发点并按触发位置截取 samples 个点。返回 (Capture, 是否触发)。"""
    pre = int(samples * float(spec.get("position", 10)) / 100.0)
    hit = find_trigger(cap, spec, start=max(search_from, pre))
    if hit is None or hit - pre + samples > cap.samples:
        return cap.crop(0, min(samples, cap.samples)), False
    return cap.crop(hit - pre, hit - pre + samples, trigger_pos=pre), True


# ---------------------------------------------------------------------------
# 文件导入
# ---------------------------------------------------------------------------
_TIME_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}


def _nice_rate(rate: float) -> float:
    rate = min(max(rate, 1e3), 1e10)
    exp = math.floor(math.log10(rate))
    for m in (1, 2, 2.5, 4, 5, 8, 10):
        if m * 10 ** exp >= rate * 0.999:
            return float(m * 10 ** exp)
    return float(10 ** (exp + 1))


def parse_csv(text: str, samplerate: float | None = None, name="") -> Capture:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith((";", "#"))]
    if not lines:
        raise InstrumentError("CSV 文件为空", "bad_request")
    m = re.search(r"samplerate[:=]\s*([\d.]+)\s*([kMG]?)Hz", text[:2000], re.I)
    if m and not samplerate:
        samplerate = float(m.group(1)) * {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}[m.group(2)]
    dialect = csv.Sniffer().sniff(lines[0], delimiters=",;\t") if any(d in lines[0] for d in ",;\t") else None
    rows = list(csv.reader(lines, dialect) if dialect else ([ln.strip()] for ln in lines))
    header = rows[0]

    def isnum(s):
        try:
            float(s)
            return True
        except ValueError:
            return False
    if all(isnum(c.strip()) for c in header):
        names = [f"D{i}" for i in range(len(header))]
        body = rows
    else:
        names = [c.strip() for c in header]
        body = rows[1:]
    if not body:
        raise InstrumentError("CSV 没有数据行", "bad_request")
    time_col = None
    for i, n in enumerate(names):
        if re.match(r"^(time|t|时间)\b", n.strip(), re.I):
            time_col = i
            break
    if time_col is None and len(names) > 1:
        vals = {r[0].strip() for r in body[:200] if r}
        if vals - {"0", "1"} and all(isnum(v) for v in vals):
            time_col = 0
    data_cols = [i for i in range(len(names)) if i != time_col]

    def bit(s):
        s = s.strip().upper()
        return 1 if s in ("1", "H", "HIGH", "TRUE") or (isnum(s) and float(s) >= 0.5) else 0
    ch_names = [names[i] for i in data_cols]
    if time_col is None:
        rate = samplerate or 1e6
        values = []
        for r in body:
            v = 0
            for k, i in enumerate(data_cols):
                if i < len(r) and bit(r[i]):
                    v |= 1 << k
            values.append(v)
        cap = from_samples(values, len(data_cols), rate, ch_names, name)
        return cap
    times = []
    levels = []
    for r in body:
        if len(r) <= time_col or not isnum(r[time_col].strip()):
            continue
        times.append(float(r[time_col]))
        levels.append([bit(r[i]) if i < len(r) else 0 for i in data_cols])
    if not times:
        raise InstrumentError("CSV 时间列无有效数据", "bad_request")
    t0 = times[0]
    if not samplerate:
        diffs = [b - a for a, b in zip(times, times[1:]) if b > a]
        samplerate = _nice_rate(1.0 / min(diffs)) if diffs else 1e6
    samples = int(round((times[-1] - t0) * samplerate)) + 1
    if samples > MAX_SAMPLES * 20:
        raise InstrumentError("CSV 时间跨度相对采样率过大，请指定较低的采样率", "bad_request")
    changes = [[] for _ in data_cols]
    init = list(levels[0])
    for t, lv in zip(times, levels):
        idx = int(round((t - t0) * samplerate))
        for k in range(len(data_cols)):
            changes[k].append((idx, lv[k]))
    return from_changes(changes, init, samplerate, samples, ch_names, name)


def parse_vcd(text: str, name="") -> Capture:
    m = re.search(r"\$timescale\s+(\d+)\s*([a-zµ]+)\s*\$end", text, re.S)
    scale = int(m.group(1)) * _TIME_UNITS.get(m.group(2), 1e-9) if m else 1e-9
    vars_ = []   # (id, name, width)
    for vm in re.finditer(r"\$var\s+\w+\s+(\d+)\s+(\S+)\s+(\S+)(?:\s+\[[^\]]*\])?\s+\$end", text):
        vars_.append((vm.group(2), vm.group(3), int(vm.group(1))))
    if not vars_:
        raise InstrumentError("VCD 中没有信号定义", "bad_request")
    chan_of: dict = {}
    names = []
    for vid, vname, width in vars_:
        if vid in chan_of:
            continue
        idxs = []
        for b in range(width):
            idxs.append(len(names))
            names.append(vname if width == 1 else f"{vname}[{width - 1 - b}]")
        chan_of[vid] = idxs
    body_at = text.find("$enddefinitions")
    body = text[body_at:] if body_at >= 0 else text
    body = body.split("$end", 1)[1] if "$end" in body else body
    t = 0
    events = [[] for _ in names]
    tokens = body.split()
    k = 0
    while k < len(tokens):
        tok = tokens[k]
        if tok.startswith("#"):
            try:
                t = int(tok[1:])
            except ValueError:
                pass
        elif tok[0] in "01xXzZ" and len(tok) > 1 and tok[1:] in chan_of:
            for c in chan_of[tok[1:]]:
                events[c].append((t, 1 if tok[0] == "1" else 0))
        elif tok[0] in "bB" and k + 1 < len(tokens) and tokens[k + 1] in chan_of:
            bits = tok[1:]
            idxs = chan_of[tokens[k + 1]]
            bits = bits.rjust(len(idxs), "0")[-len(idxs):]
            for c, bch in zip(idxs, bits):
                events[c].append((t, 1 if bch == "1" else 0))
            k += 1
        k += 1
    all_t = sorted({e[0] for ev in events for e in ev})
    g = 0
    for x in all_t:
        g = math.gcd(g, x)
    g = g or 1
    samplerate = 1.0 / (scale * g)
    end = (all_t[-1] // g + 1) if all_t else 1
    init = []
    changes = []
    for ev in events:
        init.append(ev[0][1] if ev and ev[0][0] == 0 else 0)
        changes.append([(tt // g, lv) for tt, lv in ev])
    return from_changes(changes, init, samplerate, end, names, name)


def parse_sr(data: bytes, name="") -> Capture:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstrumentError("不是有效的 sigrok .sr 文件", "bad_request") from exc
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.read_string(z.read("metadata").decode("utf-8", "replace"))
    sec = next((s for s in cp.sections() if s.startswith("device")), None)
    if not sec:
        raise InstrumentError(".sr 文件缺少 device 段", "bad_request")
    d = cp[sec]
    rate_txt = d.get("samplerate", "1 MHz")
    mm = re.match(r"([\d.]+)\s*([kMG]?)", rate_txt.strip())
    samplerate = float(mm.group(1)) * {"": 1, "k": 1e3, "M": 1e6, "G": 1e9}[mm.group(2)] if mm else 1e6
    total = int(d.get("total probes", d.get("total channels", "8")))
    unitsize = int(d.get("unitsize", "1"))
    prefix = d.get("capturefile", "logic-1")
    probes = []
    for i in range(1, total + 1):
        nm = d.get(f"probe{i}")
        if nm:
            probes.append((i - 1, nm))
    files = sorted((n for n in z.namelist() if n == prefix or n.startswith(prefix + "-")),
                   key=lambda n: int(n.rsplit("-", 1)[1]) if n != prefix and n.rsplit("-", 1)[1].isdigit() else 0)
    raw = b"".join(z.read(n) for n in files)
    nsamp = len(raw) // unitsize
    if unitsize == 1:
        values = raw
    else:
        values = [int.from_bytes(raw[i * unitsize:(i + 1) * unitsize], "little") for i in range(nsamp)]
    full = from_samples(values, total, samplerate, [f"D{i}" for i in range(total)], name)
    if not probes:
        probes = [(i, f"D{i}") for i in range(total)]
    sel = [p[0] for p in probes]
    return Capture(samplerate, full.samples, [p[1] for p in probes], [full.init[i] for i in sel],
                   [full.trans[i] for i in sel], name, None, sel)


def parse_file(filename: str, data: bytes, samplerate: float | None = None) -> Capture:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".sr" or data[:2] == b"PK":
        return parse_sr(data, filename)
    text = data.decode("utf-8-sig", "replace")
    if ext == ".vcd" or "$enddefinitions" in text[:20000]:
        return parse_vcd(text, filename)
    return parse_csv(text, samplerate, filename)


def export_csv(cap: Capture, start: int = 0, end: int | None = None) -> str:
    """按跳变点导出（time_s + 各通道 0/1），可被本程序再次导入。"""
    end = cap.samples if end is None else min(end, cap.samples)
    pts = {start}
    for tr in cap.trans:
        lo, hi = bisect.bisect_left(tr, start), bisect.bisect_left(tr, end)
        pts.update(tr[lo:hi])
    if end - 1 > start:
        pts.add(end - 1)
    out = io.StringIO()
    out.write(f"; samplerate: {cap.samplerate:g} Hz\n")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["time_s"] + cap.names)
    for p in sorted(pts):
        w.writerow([f"{(p - start) / cap.samplerate:.12g}"] + [cap.level_at(c, p) for c in range(cap.nch)])
    return out.getvalue()


# ---------------------------------------------------------------------------
# sigrok-cli
# ---------------------------------------------------------------------------
def sigrok_path() -> str | None:
    return shutil.which("sigrok-cli")


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------
class LogicAnalyzer:
    kind = "logic"
    vendor = "DreamSourceLab"
    model = "DSLogic Plus"
    title = "逻辑分析仪"
    # dslogic：DSView 官方 libsigrok4DSL 驱动（instruments/dslogic.py，需先 bash tools/build_dslogic.sh）
    conn_types = ("dslogic", "sigrok", "file", "sim")

    def __init__(self, dev_id="logic", conn=None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.conn = {"type": "dslogic", "driver": "fx2lafw", "sigrok_conn": "", "dsl_device": "auto",
                     "autoconnect": True}
        self._dsl = None             # DSLogicNative（连接 dslogic 时）
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        if self.conn["type"] not in self.conn_types:
            self.conn["type"] = "sim"
        self.state = "offline"
        self.message = "未连接"
        self.idn = ""
        self.warning = ""
        self.connected_at = None
        self.next_retry = 0.0
        self.fail_count = 0
        self.user_disconnected = False
        self.hw_channels: list = []
        self.capture: Capture | None = None
        self.decoded = None          # DecodeResult：最近一次解码结果
        self.console = deque(maxlen=200)
        self._console_seq = 0
        self.settings = {
            "samplerate": 10e6,
            "samples": 200000,
            "channels": self._default_channels(),
            "trigger": {"mode": "none", "position": 10, "simple": {},
                        "advanced": {"stages": 1, "list": []}, "serial": {}},
            "pretrigger": 10,
            "capture_mode": "single",     # single 单次 / repeat 重复 / loop 循环
            "repeat_interval": 1.0,       # 重复采集间隔（秒）
            "instant": False,             # 立即采集（忽略触发）
        }
        self.settings["trigger"] = validate_trigger(self.settings["trigger"])
        # 后台采集
        self._cap_thread = None
        self._cap_stop = threading.Event()
        self._cap_keep = True
        self.cap_status = {"state": "idle", "progress": 0.0, "message": "", "mode": "single", "count": 0,
                           "started_at": None, "triggered": False}

    # -- 基本接口 ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.state == "online"

    def _log(self, direction, text):
        self._console_seq += 1
        self.console.append({"seq": self._console_seq, "t": time.time(), "dir": direction,
                             "text": text[:400]})

    def console_since(self, seq=0):
        with self.lock:
            return [e for e in self.console if e["seq"] > seq]

    def scpi(self, text):
        raise InstrumentError("逻辑分析仪不支持 SCPI 命令", "unsupported")

    def _set_state(self, state, message):
        changed = (state, message) != (self.state, self.message)
        self.state, self.message = state, message
        if changed and self.on_event:
            try:
                self.on_event("device", self.status())
            except Exception:  # noqa: BLE001
                pass

    def _default_channels(self) -> list:
        """未连接时的通道列表：模拟器用信号名，DSLogic 等用 D0–D15。"""
        if self.conn.get("type") == "sim":
            return [{"index": i, "name": n, "enabled": True} for i, n in enumerate(SIM_NAMES)]
        return [{"index": i, "name": f"D{i}", "enabled": True} for i in range(DSL_CHANNELS)]

    def configure(self, conn: dict) -> dict:
        new = dict(self.conn)
        if "type" in conn:
            if conn["type"] not in self.conn_types:
                raise InstrumentError(f"不支持的连接方式：{conn['type']}", "bad_request")
            new["type"] = conn["type"]
        if "driver" in conn:
            drv = str(conn["driver"] or "").strip()
            if drv and not re.match(r"^[A-Za-z0-9_\-]+$", drv):
                raise InstrumentError("驱动名只能包含字母、数字、- 和 _", "bad_request")
            new["driver"] = drv
        if "sigrok_conn" in conn:
            c = str(conn["sigrok_conn"] or "").strip()
            if c and not re.match(r"^[A-Za-z0-9_.:/\-]+$", c):
                raise InstrumentError("连接串包含非法字符", "bad_request")
            new["sigrok_conn"] = c
        if "dsl_device" in conn:
            v = str(conn["dsl_device"])
            if v not in ("auto", "demo") and not re.match(r"^index:\d{1,3}$", v):
                raise InstrumentError("DSLogic 设备选项无效", "bad_request")
            new["dsl_device"] = v
        if "autoconnect" in conn:
            new["autoconnect"] = bool(conn["autoconnect"])
        if new["type"] == "sigrok" and not new["driver"]:
            raise InstrumentError("请选择 sigrok 驱动", "bad_request")
        type_changed = new["type"] != self.conn.get("type")
        self.conn = new
        if type_changed and not self.online:
            self.settings["channels"] = self._default_channels()
        return dict(new)

    def _driver_arg(self) -> str:
        arg = self.conn["driver"]
        if self.conn.get("sigrok_conn"):
            arg += ":conn=" + self.conn["sigrok_conn"]
        return arg

    def _run(self, args: list, timeout: float):
        exe = sigrok_path()
        if not exe:
            raise InstrumentError(INSTALL_HINT, "connect_failed")
        cmd = [exe] + args
        self._log("tx", " ".join(cmd[1:]))
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self._log("err", "超时")
            raise InstrumentError("sigrok-cli 执行超时（设备没有响应或触发条件未满足）", "timeout") from exc
        except OSError as exc:
            raise InstrumentError(f"无法运行 sigrok-cli：{exc}", "connect_failed") from exc
        out = (p.stdout or "") + (p.stderr or "")
        self._log("rx", out.strip()[:400] or f"退出码 {p.returncode}")
        return p.returncode, p.stdout or "", p.stderr or ""

    def connect(self) -> dict:
        with self.lock:
            self.user_disconnected = False
            self._set_state("connecting", "正在连接…")
            kind = self.conn["type"]
            try:
                if kind == "sim":
                    self.idn = f"模拟逻辑分析仪 · {len(SIM_NAMES)} 通道"
                    self.hw_channels = list(SIM_NAMES)
                    self._apply_hw_channels()
                    msg = "已连接（模拟器）"
                elif kind == "file":
                    self.idn = "仅导入文件"
                    msg = "文件模式：导入 CSV / VCD / .sr 查看与解码"
                elif kind == "dslogic":
                    msg = self._dsl_connect()
                else:
                    code, out, errout = self._run(["--driver", self._driver_arg(), "--scan"], 15)
                    m = re.search(r"^(\S+)\s+-\s+(.*?)\s+with\s+(\d+)\s+channels?:\s*(.*)$", out, re.M)
                    if code != 0 or not m:
                        detail = (errout.strip() or out.strip() or "没有发现设备").splitlines()[-1]
                        raise InstrumentError(f"sigrok 未找到 {self.conn['driver']} 设备：{detail}",
                                              "connect_failed")
                    self.idn = f"{m.group(2)}（{m.group(1)}，{m.group(3)} 通道）"
                    self.hw_channels = m.group(4).split()
                    self._apply_hw_channels()
                    msg = f"已连接（sigrok {self.conn['driver']}）"
            except InstrumentError as exc:
                self.fail_count += 1
                self.next_retry = time.monotonic() + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self._set_state("error", str(exc))
                raise
            self.fail_count = 0
            self.connected_at = time.time()
            self.warning = ""
            self._set_state("online", msg)
            return self.status()

    def _apply_hw_channels(self):
        old = {c["index"]: c for c in self.settings["channels"]}
        chans = []
        for i, n in enumerate(self.hw_channels):
            c = old.get(i, {})
            keep = c.get("name") and c.get("name") not in SIM_NAMES and not re.match(r"^D\d+$", c.get("name", ""))
            chans.append({"index": i, "name": c["name"] if keep else n,
                          "hw": n, "enabled": c.get("enabled", True)})
        self.settings["channels"] = chans

    # -- DSLogic（libsigrok4DSL）-----------------------------------------
    def _dsl_connect(self) -> str:
        from . import dslogic
        dev = dslogic.default()
        ok_, reason = dev.available()
        if not ok_:
            raise InstrumentError(reason, "connect_failed")
        choice = str(self.conn.get("dsl_device", "auto"))
        found = dev.scan()
        self._dsl_devices = found
        demo = choice == "demo"
        if demo:
            idx = next((d["index"] for d in found if d.get("demo")), None)
            if idx is None:
                raise InstrumentError("libsigrok4DSL 没有提供演示设备", "connect_failed")
            info = dev.open(idx, allow_demo=True)
        elif choice.startswith("index:"):
            idx = int(choice.split(":", 1)[1])
            match = next((d for d in found if d["index"] == idx), None)
            if match is None:
                raise InstrumentError(f"设备列表里没有第 {idx} 台设备（重新插拔后序号可能变化，可改回“自动”）",
                                      "connect_failed")
            demo = bool(match.get("demo"))
            info = dev.open(idx, allow_demo=demo)
        else:
            info = dev.open(None, allow_demo=False)
        self._dsl = dev
        self._dsl_sync(info, first=True)
        return f"已连接（{'DSView 演示设备' if demo else 'DSLogic USB'}）"

    def _dsl_sync(self, info: dict | None = None, first: bool = False):
        """按设备当前通道模式同步通道列表、采样率与点数。"""
        info = info or self._dsl.info()
        mx = info.get("max_samplerate") or max(info.get("samplerates") or [0])
        self.idn = f"{info.get('name', 'DSLogic')}（{len(info.get('channels', []))} 通道" + \
                   (f"，最高 {mx / 1e6:g} MHz）" if mx else "）")
        self.hw_channels = [f"D{c['index']}" if str(c.get("name", "")).isdigit() or not c.get("name")
                             else c["name"] for c in info.get("channels", [])]
        self._apply_hw_channels()
        rates = info.get("samplerates") or []
        if rates and (first or self.settings["samplerate"] not in rates):
            sr = info.get("samplerate") or rates[0]
            self.settings["samplerate"] = float(sr if sr in rates else max(r for r in rates if r <= max(rates)))
        if first and info.get("limit_samples"):
            self.settings["samples"] = int(min(info["limit_samples"], MAX_SAMPLES))

    def _dsl_capture(self, progress=None, cancel=None, sync_timeout: bool = True) -> Capture:
        s = self.settings
        enabled = [c for c in s["channels"] if c.get("enabled", True)]
        if not enabled:
            raise InstrumentError("至少启用一个通道", "bad_request")
        dev = self._dsl
        dev.configure(samplerate=int(s["samplerate"]), samples=int(s["samples"]),
                      channels=[c["index"] for c in enabled])
        spec = s["trigger"]
        instant = bool(s.get("instant"))
        dev.set_trigger(spec, nch=max(16, len(s["channels"])), instant=instant)
        triggered_mode = spec["mode"] != "none" and not instant
        dev.start_capture(max_edges=max(1_000_000, DSL_EDGE_BUDGET // len(enabled)))
        limit = int(s["samples"])
        t0 = time.monotonic()
        timeout = s["samples"] / s["samplerate"] * 3 + (30 if triggered_mode else 10)
        done = stopped = False
        while True:
            done = dev.wait(150)
            if done:
                break
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            if sync_timeout and time.monotonic() - t0 > timeout:
                break
            if progress:
                st = dev.status()
                if st.get("status_ok"):
                    trig = bool(st.get("triggered"))
                    cap_n = int(st.get("captured", 0))
                    frac = ((limit - cap_n) / limit if trig else cap_n / limit) if limit else 0.0
                    state = "capturing" if trig or not triggered_mode else "waiting_trigger"
                else:
                    trig = False
                    frac = int(st.get("received", 0)) / limit if limit else 0.0
                    state = "capturing" if (frac > 0 or not triggered_mode) else "waiting_trigger"
                progress(state, max(0.0, min(1.0, frac)), trig)
        if not done:
            if progress:
                progress("uploading", None, None)
            dev.stop()
            dev.wait(5000)        # 缓冲模式“上传已采数据”时等设备传完
            res = dev.collect(timed_out=not stopped)
            if res["samples"] == 0:
                if stopped:
                    raise InstrumentError("采集已停止，没有采到数据", "stopped")
                raise InstrumentError(f"采集超时（{timeout:.0f} s 内没有数据；触发条件未满足？）", "timeout")
        else:
            res = dev.collect()
        idx = sorted(int(k) for k in res["channels"])
        by_index = {c["index"]: c for c in s["channels"]}
        names = [by_index.get(i, {}).get("name") or f"D{i}" for i in idx]
        ch = res["channels"]
        cap = Capture(res["samplerate"], res["samples"], names,
                      [(ch[i] if i in ch else ch[str(i)])["init"] for i in idx],
                      [(ch[i] if i in ch else ch[str(i)])["edges"] for i in idx],
                      f"DSLogic {res.get('device', '')}".strip(), res.get("trigger_pos"), idx)
        notes = []
        if stopped:
            notes.append("采集被中止，保留了已采到的数据")
        if res.get("overflow") or res.get("hw_overflow"):
            notes.append("边沿过多已截断")
        if res.get("data_error"):
            notes.append("USB 数据错误（建议用 USB 3.0 口或降低采样率）")
        if res.get("message"):
            notes.append(res["message"])
        self.warning = "；".join(notes)
        return cap

    def disconnect(self, user=True):
        with self.lock:
            if self._dsl is not None:
                try:
                    self._dsl.close()
                except Exception:  # noqa: BLE001
                    pass
                self._dsl = None
            self.user_disconnected = user
            self._set_state("offline", "已断开" if user else "未连接")

    def poll(self):
        """sigrok 设备无需轮询。"""

    def status(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "vendor": self.vendor, "model": self.model,
            "title": self.title, "state": self.state, "message": self.message, "idn": self.idn,
            "warning": self.warning, "conn": dict(self.conn), "conn_types": list(self.conn_types),
            "connected_at": self.connected_at, "sim": self.conn.get("type") == "sim",
            "conn_fields": [
                {"key": "dsl_device", "label": "设备", "for": "dslogic",
                 "options": [{"value": "auto", "label": "自动：第一台 DSLogic（USB）"},
                             {"value": "demo", "label": "DSView 演示设备（无硬件时测试）"}]
                 + [{"value": f"index:{d['index']}", "label": f"{d.get('name', '设备')}（第 {d['index']} 台）"}
                    for d in getattr(self, "_dsl_devices", []) if not d.get("demo")]
                 + ([{"value": self.conn["dsl_device"], "label": self.conn["dsl_device"]}]
                    if str(self.conn.get("dsl_device", "")).startswith("index:") and not any(
                        f"index:{d['index']}" == self.conn["dsl_device"] for d in getattr(self, "_dsl_devices", []))
                    else []),
                 "hint": "使用 DSView 官方 libsigrok4DSL 驱动。首次使用先在项目目录运行 "
                         "bash tools/build_dslogic.sh 编译；建议接 USB 3.0 口。"},
                {"key": "driver", "label": "sigrok 驱动", "for": "sigrok",
                 "options": [{"value": v, "label": label} for v, label in SIGROK_DRIVERS]
                 + ([] if any(v == self.conn.get("driver") for v, _ in SIGROK_DRIVERS) or not self.conn.get("driver")
                    else [{"value": self.conn["driver"], "label": self.conn["driver"]}]),
                 "hint": "其它逻辑分析仪可通过 sigrok-cli 使用（需安装 sigrok-cli）；"
                         "不被支持时请用厂家软件导出 CSV/VCD 后导入。"},
                {"key": "sigrok_conn", "label": "连接串（可选）", "for": "sigrok",
                 "placeholder": "例如 1.5（USB 总线.地址）或 /dev/ttyUSB0"},
            ],
            "extra": {
                "capture": self.capture.summary() if self.capture else None,
                "sigrok_available": bool(sigrok_path()),
                "backend": self.conn.get("type"),
                "channels": len(self.settings["channels"]),
            },
        }

    def emit(self, event, data):
        if self.on_event:
            try:
                self.on_event(event, data)
            except Exception:  # noqa: BLE001
                pass

    # -- 设置 -------------------------------------------------------------
    def update_settings(self, d: dict) -> dict:
        s = self.settings
        with self.lock:
            if "samplerate" in d:
                sr = float(d["samplerate"])
                if not 1e3 <= sr <= 5e9:
                    raise InstrumentError("采样率超出范围", "bad_request")
                s["samplerate"] = sr
            if "samples" in d:
                n = int(d["samples"])
                top = self.max_samples()
                if not 100 <= n <= top:
                    raise InstrumentError(f"采样点数范围 100 ~ {top}", "bad_request")
                s["samples"] = n
            if "pretrigger" in d:
                p = float(d["pretrigger"])
                if not 0 <= p <= 100:
                    raise InstrumentError("触发位置范围 0 ~ 100 %", "bad_request")
                s["pretrigger"] = p
                s["trigger"]["position"] = p
            if "trigger" in d:
                t = dict(d["trigger"] or {})
                if "mode" not in t and "type" not in t:
                    t = {**s["trigger"], **t}           # 只改了部分字段（例如只改触发位置）
                t.setdefault("position", s["pretrigger"])
                s["trigger"] = validate_trigger(t, nch=max(16, len(s["channels"])))
                s["pretrigger"] = s["trigger"]["position"]
            if "capture_mode" in d:
                m = str(d["capture_mode"])
                if m not in CAPTURE_MODES:
                    raise InstrumentError("采集方式只能是 single / repeat / loop", "bad_request")
                s["capture_mode"] = m
            if "repeat_interval" in d:
                iv = float(d["repeat_interval"])
                if not 0 <= iv <= 3600:
                    raise InstrumentError("重复采集间隔范围 0 ~ 3600 s", "bad_request")
                s["repeat_interval"] = iv
            if "instant" in d:
                s["instant"] = bool(d["instant"])
            if "device_options" in d:
                opts = d["device_options"] or {}
                if not isinstance(opts, dict):
                    raise InstrumentError("device_options 应为对象", "bad_request")
                self.apply_device_options(opts)
            if "channels" in d:
                by = {int(c["index"]): c for c in d["channels"] if "index" in c}
                for c in s["channels"]:
                    u = by.get(c["index"])
                    if u:
                        if "enabled" in u:
                            c["enabled"] = bool(u["enabled"])
                        if "name" in u:
                            nm = str(u["name"]).strip()[:24]
                            c["name"] = nm or c.get("hw") or f"D{c['index']}"
        return self.get_settings()

    def max_samples(self) -> int:
        return DSL_MAX_SAMPLES if self.conn.get("type") == "dslogic" else MAX_SAMPLES

    def get_settings(self) -> dict:
        t = json.loads(json.dumps(self.settings["trigger"]))
        # 兼容旧界面：单通道上升/下降沿的简单触发同时给出 type/channel
        simple = t.get("simple") or {}
        if t["mode"] == "simple" and len(simple) == 1 and list(simple.values())[0] in ("R", "F"):
            ch, c = next(iter(simple.items()))
            t["type"], t["channel"] = ("rising" if c == "R" else "falling"), int(ch)
        else:
            t["type"], t["channel"] = ("none" if t["mode"] == "none" else t["mode"]), 0
        t["summary"] = trigger_summary(self.settings["trigger"])
        return {**self.settings, "channels": [dict(c) for c in self.settings["channels"]],
                "trigger": t, "max_samples": self.max_samples(),
                "capture_modes": list(CAPTURE_MODES),
                "device_options": self.device_options()}

    # -- 设备专属选项（由具体后端覆盖，例如 DSLogic 的阈值电压、通道模式） -----------
    def device_options(self) -> list:
        """返回 [{key, label, type: 'select'|'number', options, value, unit, min, max, hint}]。"""
        if self.conn.get("type") == "dslogic" and self._dsl is not None and self.online:
            try:
                return self._dsl.device_options()
            except InstrumentError:
                return []
        return []

    def apply_device_options(self, values: dict):
        """应用设备专属选项；默认后端没有可调项。"""
        if values and self.conn.get("type") == "dslogic" and self._dsl is not None and self.online:
            known = {o["key"] for o in self.device_options()}
            bad = [k for k in values if k not in known]
            if bad:
                raise InstrumentError(f"当前设备不支持选项：{', '.join(bad)}", "bad_request")
            kw = {}
            if "op_mode" in values:
                kw["op_mode"] = int(values["op_mode"])
            if "ch_mode" in values:
                kw["ch_mode"] = int(values["ch_mode"])
            if "vth" in values:
                kw["vth"] = float(values["vth"])
            if "samplerate" in values:
                kw["samplerate"] = int(float(values["samplerate"]))
            if kw:
                self._dsl.configure(**kw)
            opts = {}
            for key in ("filter", "rle", "clock_type", "clock_edge", "buffer_option"):
                if key in values:
                    v = values[key]
                    opts[key] = (1 if v in (True, "true", "1", 1) else 0) if key in ("rle", "clock_type", "clock_edge") \
                        else int(v)
            if opts:
                self._dsl.set_options(opts)
            self._dsl_sync()
            if "samplerate" in kw:
                self.settings["samplerate"] = float(kw["samplerate"])
            if "samples" in values:
                n = int(float(values["samples"]))
                if not 100 <= n <= self.max_samples():
                    raise InstrumentError("采样深度超出范围", "bad_request")
                self.settings["samples"] = n
            return
        if values:
            known = {o["key"] for o in self.device_options()}
            bad = [k for k in values if k not in known]
            if bad:
                raise InstrumentError(f"当前设备不支持选项：{', '.join(bad)}", "bad_request")

    # -- 采集 -------------------------------------------------------------
    def _capture_once(self, progress=None, cancel=None, sync_timeout: bool = True):
        """采一次，返回 (Capture, 提示)。调用方持有 self.lock。"""
        if not self.online:
            raise InstrumentError("逻辑分析仪未连接", "offline")
        kind = self.conn["type"]
        s = self.settings
        spec = s["trigger"]
        instant = bool(s.get("instant"))
        note = ""
        if kind == "file":
            # 导入的数据：在现有数据上找触发点（软件触发），只标记不裁剪
            if self.capture is None:
                raise InstrumentError("文件模式请先导入文件；导入后可用触发设置查找触发点", "unsupported")
            if spec["mode"] == "none" or instant:
                raise InstrumentError("文件模式不能采集新数据；设置触发条件后可在导入的数据里查找触发点", "unsupported")
            hit = find_trigger(self.capture, spec)
            self.capture.trigger_pos = hit
            note = "已在导入的数据中找到触发点" if hit is not None else "导入的数据中没有满足触发条件的位置"
            return self.capture, note
        if kind == "sim":
            if progress:
                progress("capturing", 0.0, False)
            cap, note = sim_capture(s["samplerate"], s["samples"], None if instant else spec, s["pretrigger"])
        elif kind == "dslogic":
            cap = self._dsl_capture(progress, cancel, sync_timeout)
            note = self.warning
        else:
            cap, note = self._sigrok_capture(None if instant else spec)
        enabled = [c for c in s["channels"] if c.get("enabled", True)]
        if kind == "sim" and enabled and len(enabled) < cap.nch:
            sel = [c["index"] for c in enabled if c["index"] < cap.nch]
            cap = Capture(cap.samplerate, cap.samples, [s["channels"][i]["name"] for i in sel],
                          [cap.init[i] for i in sel], [cap.trans[i] for i in sel], cap.source,
                          cap.trigger_pos, sel)
        elif kind == "sim":
            cap.names = [c["name"] for c in s["channels"][:cap.nch]]
        return cap, note

    def capture_now(self, overrides: dict | None = None) -> dict:
        """同步采集一次（旧接口，单次）。"""
        if overrides:
            self.update_settings(overrides)
        if self._cap_thread is not None and self._cap_thread.is_alive():
            raise InstrumentError("正在后台采集，请先停止", "busy")
        with self.lock:
            cap, note = self._capture_once()
            self.capture = cap
            self.warning = note
        summ = cap.summary()
        summ["note"] = note
        self.emit("logic_capture", summ)
        return summ

    # -- 后台采集（单次 / 重复 / 循环，可随时停止） ----------------------
    def capture_status(self) -> dict:
        st = dict(self.cap_status)
        st["running"] = bool(self._cap_thread is not None and self._cap_thread.is_alive())
        if st.get("started_at"):
            st["elapsed"] = round(time.time() - st["started_at"], 3)
        return st

    def _set_cap(self, **kw):
        changed = any(self.cap_status.get(k) != v for k, v in kw.items() if k != "progress")
        prog_jump = "progress" in kw and kw["progress"] is not None and \
            abs((self.cap_status.get("progress") or 0) - kw["progress"]) >= 0.05
        for k, v in kw.items():
            if v is not None or k != "progress":
                self.cap_status[k] = v
        if changed or prog_jump:
            self.emit("logic_state", self.capture_status())

    def start_capture(self, overrides: dict | None = None) -> dict:
        if overrides:
            self.update_settings(overrides)
        if not self.online:
            raise InstrumentError("逻辑分析仪未连接", "offline")
        if self._cap_thread is not None and self._cap_thread.is_alive():
            raise InstrumentError("已经在采集", "busy")
        self._cap_stop.clear()
        self._cap_keep = True
        mode = self.settings.get("capture_mode", "single")
        self._set_cap(state="capturing", progress=0.0, message="开始采集", mode=mode, count=0,
                      started_at=time.time(), triggered=False)
        self._cap_thread = threading.Thread(target=self._capture_loop, name="logic-capture", daemon=True)
        self._cap_thread.start()
        return self.capture_status()

    def stop_capture(self, keep: bool = True) -> dict:
        """停止后台采集；keep=True 时保留中止前已采到的数据（DSView 的“使用中止的数据”）。"""
        self._cap_keep = bool(keep)
        self._cap_stop.set()
        if self.conn.get("type") == "dslogic" and self._dsl is not None:
            try:
                self._dsl.stop()
            except Exception:  # noqa: BLE001
                pass
        t = self._cap_thread
        if t is not None and t.is_alive():
            t.join(8.0)
        return self.capture_status()

    def _capture_loop(self):
        s = self.settings
        mode = s.get("capture_mode", "single")
        count = 0
        final = "done"
        msg = ""

        def progress(state, frac, trig):
            self._set_cap(state=state, progress=frac, triggered=bool(trig) if trig is not None else
                          self.cap_status.get("triggered"),
                          message={"waiting_trigger": "等待触发…", "capturing": "采集中…",
                                   "uploading": "正在上传数据…"}.get(state, ""))
        try:
            while True:
                waiting = s["trigger"]["mode"] != "none" and not s.get("instant")
                self._set_cap(state="waiting_trigger" if waiting else "capturing", progress=0.0,
                              message="等待触发…" if waiting else "采集中…")
                try:
                    with self.lock:
                        cap, note = self._capture_once(progress, self._cap_stop, sync_timeout=False)
                except InstrumentError as exc:
                    if self._cap_stop.is_set():
                        final, msg = "stopped", "已停止"
                    else:
                        final, msg = "error", str(exc)
                    break
                if self._cap_stop.is_set() and not self._cap_keep:
                    final, msg = "stopped", "已停止（丢弃中止的数据）"
                    break
                count += 1
                with self.lock:
                    self.capture = cap
                    self.warning = note
                summ = cap.summary()
                summ["note"] = note
                summ["count"] = count
                self._set_cap(count=count, progress=1.0, triggered=cap.trigger_pos is not None)
                self.emit("logic_capture", summ)
                if self._cap_stop.is_set():
                    final, msg = "stopped", "已停止，保留了已采到的数据"
                    break
                if mode == "single" or self.conn.get("type") == "file":
                    final, msg = "done", note or "采集完成"
                    break
                gap = float(s.get("repeat_interval", 1.0)) if mode == "repeat" else 0.05
                self._set_cap(state="capturing", message=f"第 {count} 次完成，{gap:g} s 后继续")
                if self._cap_stop.wait(gap):
                    final, msg = "stopped", f"已停止（共 {count} 次）"
                    break
        except Exception as exc:  # noqa: BLE001
            LOG.exception("后台采集异常")
            final, msg = "error", f"内部错误：{exc}"
        self._set_cap(state=final, message=msg, count=count)

    def _sigrok_capture(self, spec: dict | None = None):
        """sigrok 采集；触发用软件实现（多采一段再在数据里找触发点），返回 (Capture, 提示)。"""
        s = self.settings
        want = int(s["samples"])
        soft = spec is not None and spec.get("mode", "none") != "none"
        enabled = [c for c in s["channels"] if c.get("enabled", True)]
        if not enabled:
            raise InstrumentError("至少启用一个通道", "bad_request")
        names = [c.get("hw") or f"D{c['index']}" for c in enabled]
        cfg = f"samplerate={int(s['samplerate'])}"
        args = ["--driver", self._driver_arg(), "--channels", ",".join(names),
                "--samples", str(want * 2 if soft else want)]
        fd, path = tempfile.mkstemp(suffix=".sr", prefix="lab_logic_")
        os.close(fd)
        try:
            args += ["--config", cfg, "-O", "srzip", "-o", path]
            dur = s["samples"] / s["samplerate"]
            code, out, errout = self._run(args, timeout=dur * 3 + 20)
            if code != 0:
                raise InstrumentError("采集失败：" + ((errout or out).strip().splitlines() or ["未知错误"])[-1],
                                      "io_error")
            with open(path, "rb") as f:
                data = f.read()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        cap = parse_sr(data, f"sigrok {self.conn['driver']}")
        name_by_hw = {(c.get("hw") or f"D{c['index']}"): c["name"] for c in enabled}
        cap.names = [name_by_hw.get(n, n) for n in cap.names]
        cap.indices = [c["index"] for c in enabled][:cap.nch] if len(enabled) >= cap.nch else cap.indices
        note = ""
        if soft:
            cap, hit = position_capture(cap, spec, want)
            if not hit:
                note = "采到的数据里没有满足触发条件的位置，返回未触发数据"
        return cap, note

    def import_file(self, filename: str, data: bytes, samplerate: float | None = None) -> dict:
        try:
            cap = parse_file(filename, data, samplerate)
        except InstrumentError:
            raise
        except (ValueError, KeyError, IndexError, UnicodeError, configparser.Error, csv.Error) as exc:
            raise InstrumentError(f"无法解析文件：{exc}", "bad_request") from exc
        if cap.nch == 0 or cap.samples <= 0:
            raise InstrumentError("文件中没有通道数据", "bad_request")
        with self.lock:
            self.capture = cap
        summ = cap.summary()
        summ["note"] = f"已导入 {filename}"
        self.emit("logic_capture", summ)
        return summ

    # -- 测量（联合测量也会调用） -------------------------------------------
    def measure_all(self) -> dict:
        cap = self.capture
        if cap is None:
            raise InstrumentError("还没有采集数据", "bad_request")
        return {str(c): {"name": cap.names[c], **channel_stats(cap, c)} for c in range(cap.nch)}

    def measure_channel(self, ch: int, capture_first: bool = True) -> dict:
        """测量第 ch 个硬件通道（settings 中的 index）。capture_first 时先采集一次。"""
        if capture_first:
            self.capture_now()
        cap = self.capture
        if cap is None:
            raise InstrumentError("还没有采集数据", "bad_request")
        ch = int(ch)
        pos = cap.indices.index(ch) if ch in cap.indices else (ch if 0 <= ch < cap.nch else None)
        if pos is None:
            raise InstrumentError(f"通道 D{ch} 未采集", "bad_request")
        st = channel_stats(cap, pos)
        st["name"] = cap.names[pos]
        return st
