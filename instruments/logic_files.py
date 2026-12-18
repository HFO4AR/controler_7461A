"""逻辑分析仪文件格式：DSView 会话（.dsl）读写、sigrok（.sr）/ VCD / gnuplot 导出。

DSView .dsl（按 DSView 源码 pv/storesession.cpp 与 libsigrok4DSL/session_driver.c 实现）：
- zip 文件，内含 "header"（ini 文本）、"decoders"（JSON 数组）、"session"（JSON 对象）；
- 逻辑数据按通道、按块存放：L-<通道号>/<块号>，每块 2^24 个采样点（最后一块可以更短），
  每个采样点 1 位，低位在前（第 k 个采样点 = 第 k//8 字节的第 k%8 位）；
- header 关键字段：version = 3、device mode = 0（逻辑）、total samples、total probes、
  total blocks、samplerate（如 "100 MHz"）、trigger pos、probe<通道号> = 名称。
写出时总采样点数补齐到 64 的整数倍（与 DSView 自己保存的文件一致，补出的点沿用最后的电平）。
"""

from __future__ import annotations

import heapq
import io
import json
import re
import time
import zipfile

from . import logic as lg
from .base import InstrumentError

DSL_BLOCK_SAMPLES = 1 << 24          # DSView LogicSnapshot::LeafBlockSamples
DSL_HEADER_VERSION = 3
DSL_SESSION_VERSION = 3
SR_CHUNK_BYTES = 4 << 20
_CHUNK_BYTES = 1 << 16               # 位流转边沿时每次处理 64 KB


# ---------------------------------------------------------------------------
# 位流 ↔ 边沿
# ---------------------------------------------------------------------------
def bits_to_edges(blocks, total: int):
    """把低位在前的位流（若干 bytes 块）转成 (初始电平, 边沿列表)。只取前 total 个采样点。"""
    edges = []
    base = 0
    prev = None
    init = 0
    for blk in blocks:
        for off in range(0, len(blk), _CHUNK_BYTES):
            if base >= total:
                break
            chunk = blk[off:off + _CHUNK_BYTES]
            nbits = min(len(chunk) * 8, total - base)
            if nbits <= 0:
                break
            if prev is None:
                init = chunk[0] & 1
                prev = init
            # 整块都是同一电平且与前一电平相同：没有边沿
            if (prev == 0 and not chunk.strip(b"\x00")) or (prev == 1 and not chunk.strip(b"\xff")):
                base += nbits
                continue
            x = int.from_bytes(chunk, "little") & ((1 << nbits) - 1)
            t = (x ^ ((x << 1) | prev)) & ((1 << nbits) - 1)
            if t:
                s = bin(t)[:1:-1]          # 反转后第 i 个字符就是第 i 位
                p = s.find("1")
                while p >= 0:
                    g = base + p
                    if g > 0:
                        edges.append(g)
                    p = s.find("1", p + 1)
            prev = (x >> (nbits - 1)) & 1
            base += nbits
    return init, edges


def edges_to_block(init: int, edges: list, total: int, a: int, b: int) -> bytes:
    """生成 [a, b) 区间的位流（低位在前），b - a 必须是 8 的倍数。"""
    nbytes = (b - a) // 8
    ba = bytearray(nbytes)
    import bisect
    j = bisect.bisect_right(edges, a)
    level = init ^ (j & 1)
    pos = a
    while pos < b:
        nxt = edges[j] if j < len(edges) and edges[j] < b else b
        if level and nxt > pos:
            _fill_ones(ba, pos - a, nxt - a)
        pos = nxt
        level ^= 1
        j += 1
    return bytes(ba)


def _fill_ones(ba: bytearray, s: int, e: int):
    """把 ba 的第 s..e-1 位置 1。"""
    if e <= s:
        return
    sb, eb = s >> 3, e >> 3
    if sb == eb:
        ba[sb] |= ((1 << (e - s)) - 1) << (s & 7)
        return
    if s & 7:
        ba[sb] |= (0xFF << (s & 7)) & 0xFF
        sb += 1
    if eb > sb:
        ba[sb:eb] = b"\xff" * (eb - sb)
    if e & 7:
        ba[eb] |= (1 << (e & 7)) - 1


# ---------------------------------------------------------------------------
# DSView .dsl
# ---------------------------------------------------------------------------
def _parse_ini(text: str) -> dict:
    """DSView 的 header 是 GKeyFile 格式，部分键以空格开头；自己解析，避免 configparser 当成续行。"""
    out: dict = {}
    sec = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip()
            out.setdefault(sec, {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(sec, {})[k.strip()] = v.strip()
    return out


def parse_rate(text: str) -> float:
    """"100 MHz" / "12.500000 MHz" / "500 kHz" / "1 GHz" / "250000 Hz" → Hz。"""
    m = re.match(r"\s*([\d.]+)\s*([kKmMgG]?)", text or "")
    if not m:
        raise InstrumentError(f"无法识别的采样率：{text}", "bad_request")
    mul = {"": 1, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6, "g": 1e9, "G": 1e9}[m.group(2)]
    return float(m.group(1)) * mul


def rate_string(hz: float) -> str:
    """写出 DSView/libsigrok 能无损读回的采样率字符串（非整数倍时直接写 Hz）。"""
    x = int(round(hz))
    for div, unit in ((10 ** 9, "GHz"), (10 ** 6, "MHz"), (10 ** 3, "kHz")):
        if x >= div and x % div == 0:
            return f"{x // div} {unit}"
    return f"{x} Hz"


def is_dsl(filename: str, data: bytes) -> bool:
    if (filename or "").lower().endswith(".dsl"):
        return True
    if data[:2] != b"PK":
        return False
    try:
        names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    except zipfile.BadZipFile:
        return False
    return "header" in names and "metadata" not in names


def read_dsl(data: bytes, name: str = "") -> "lg.Capture":
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstrumentError("不是有效的 DSView .dsl 文件", "bad_request") from exc
    names = set(z.namelist())
    if "header" not in names:
        raise InstrumentError(".dsl 文件缺少 header", "bad_request")
    ini = _parse_ini(z.read("header").decode("utf-8", "replace"))
    ver = int((ini.get("version") or {}).get("version", "1") or 1)
    hdr = ini.get("header") or {}
    mode = int(hdr.get("device mode", "0") or 0)
    if mode != 0:
        raise InstrumentError("这是 DSView 示波器/数据记录模式的文件，逻辑分析仪只能打开逻辑模式文件", "bad_request")
    samplerate = parse_rate(hdr.get("samplerate", "1 MHz"))
    total = int(hdr.get("total samples", "0") or 0)
    nblocks = int(hdr.get("total blocks", "1") or 1)
    trig = hdr.get("trigger pos")
    probes = []
    for k, v in hdr.items():
        m = re.fullmatch(r"probe(\d+)", k)
        if m:
            probes.append((int(m.group(1)), v))
    probes.sort()
    if not probes:
        n = int(hdr.get("total probes", "0") or 0)
        probes = [(i, str(i)) for i in range(n)]
    init, trans, idx, chan_names = [], [], [], []
    if ver >= 2:
        # 数据目录按编号升序依次对应通道（与 DSView session_driver 的映射方式一致）
        dirs = sorted({int(m.group(1)) for n in names for m in [re.fullmatch(r"L-(\d+)/\d+", n)] if m})
        if not dirs:
            raise InstrumentError(".dsl 文件里没有逻辑数据", "bad_request")
        use_dir_map = not all(p in dirs for p, _ in probes)
        for k, (p, pname) in enumerate(probes):
            d = dirs[k] if use_dir_map else p
            if use_dir_map and k >= len(dirs):
                break
            blocks = []
            for b in range(nblocks):
                fn = f"L-{d}/{b}"
                if fn not in names:
                    break
                blocks.append(z.read(fn))
            avail = sum(len(x) for x in blocks) * 8
            n = min(total, avail) if total else avail
            i0, e = bits_to_edges(blocks, n)
            total = total or n
            init.append(i0)
            trans.append(e)
            idx.append(p)
            chan_names.append(pname if pname and not pname.isdigit() else f"D{p}")
    else:
        # 版本 1：单个 "data" 文件，每个采样点 unitsize 字节（与 sigrok 相同）
        if "data" not in names:
            raise InstrumentError(".dsl（版本 1）缺少 data", "bad_request")
        n = int(hdr.get("total probes", str(len(probes))) or len(probes))
        cap = lg.from_samples(_unit_values(z.read("data"), max(1, (n + 7) // 8)), n, samplerate)
        sel = [p for p, _ in probes if p < cap.nch]
        return lg.Capture(samplerate, cap.samples, [f"D{p}" if nm.isdigit() else nm for p, nm in probes if p < cap.nch],
                          [cap.init[p] for p in sel], [cap.trans[p] for p in sel], name or "DSView", None, sel)
    trig_pos = int(trig) if trig and trig.isdigit() and 0 < int(trig) < total else None
    return lg.Capture(samplerate, total, chan_names, init, trans, name or "DSView", trig_pos, idx)


def _unit_values(raw: bytes, unitsize: int):
    if unitsize == 1:
        return raw
    return [int.from_bytes(raw[i:i + unitsize], "little") for i in range(0, len(raw) - unitsize + 1, unitsize)]


def write_dsl(cap: "lg.Capture", decoders: list | None = None, title: str = "仪器调试中心") -> bytes:
    """生成 DSView 能打开的 .dsl 文件内容。"""
    total = ((cap.samples + 63) // 64) * 64
    nblocks = max(1, (total + DSL_BLOCK_SAMPLES - 1) // DSL_BLOCK_SAMPLES)
    lines = ["[version]", f"version = {DSL_HEADER_VERSION}", "[header]", "driver = DSLogic",
             "device mode = 0", "capturefile = data", f"total samples = {total}",
             f"total probes = {cap.nch}", f"total blocks = {nblocks}",
             f"samplerate = {rate_string(cap.samplerate)}",
             f"trigger time = {int(time.time() * 1000)}",
             f"trigger pos = {int(cap.trigger_pos or 0)}"]
    order = sorted(range(cap.nch), key=lambda c: cap.indices[c])
    for c in order:
        lines.append(f"probe{cap.indices[c]} = {cap.names[c]}")
    header = "\n".join(lines) + "\n"
    session = {
        "Version": DSL_SESSION_VERSION, "Device": "DSLogic", "DeviceMode": 0, "Language": 25,
        "Title": title,
        "channel": [{"index": cap.indices[c], "view_index": k, "type": 10000, "enabled": True,
                     "name": cap.names[c], "colour": "default", "strigger": 0}
                    for k, c in enumerate(order)],
        "decoder": decoders or [],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("header", header)
        z.writestr("decoders", json.dumps(decoders or [], ensure_ascii=False, indent=4))
        z.writestr("session", json.dumps(session, ensure_ascii=False, indent=4))
        for c in order:
            # 补齐的采样点沿用最后的电平：边沿列表不变即可
            for b in range(nblocks):
                a = b * DSL_BLOCK_SAMPLES
                e = min(total, a + DSL_BLOCK_SAMPLES)
                z.writestr(f"L-{cap.indices[c]}/{b}", edges_to_block(cap.init[c], cap.trans[c], total, a, e))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 合并各通道边沿（导出用）
# ---------------------------------------------------------------------------
def merged_changes(cap):
    """按时间顺序产出 (采样点, [变化的通道位置])。"""
    heap = [(tr[0], c, 0) for c, tr in enumerate(cap.trans) if tr]
    heapq.heapify(heap)
    while heap:
        s = heap[0][0]
        chans = []
        while heap and heap[0][0] == s:
            _, c, j = heapq.heappop(heap)
            chans.append(c)
            if j + 1 < len(cap.trans[c]):
                heapq.heappush(heap, (cap.trans[c][j + 1], c, j + 1))
        yield s, chans


# ---------------------------------------------------------------------------
# sigrok .sr（srzip v2）
# ---------------------------------------------------------------------------
def write_sr(cap: "lg.Capture") -> bytes:
    unitsize = max(1, (cap.nch + 7) // 8)
    meta = ["[global]", "sigrok version=0.5.2", "", "[device 1]", "capturefile=logic-1",
            f"total probes={cap.nch}", f"samplerate={rate_string(cap.samplerate)}", "total analog=0"]
    meta += [f"probe{c + 1}={cap.names[c]}" for c in range(cap.nch)]
    meta.append(f"unitsize={unitsize}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("version", "2")
        z.writestr("metadata", "\n".join(meta) + "\n")
        value = 0
        for c in range(cap.nch):
            value |= cap.init[c] << c
        part, chunk, pos = 1, bytearray(), 0

        def flush(final=False):
            nonlocal part, chunk
            while len(chunk) >= SR_CHUNK_BYTES or (final and chunk):
                z.writestr(f"logic-1-{part}", bytes(chunk[:SR_CHUNK_BYTES]))
                del chunk[:SR_CHUNK_BYTES]
                part += 1
        for s, chans in merged_changes(cap):
            if s >= cap.samples:
                break
            chunk += value.to_bytes(unitsize, "little") * (s - pos)
            for c in chans:
                value ^= 1 << c
            pos = s
            if len(chunk) >= SR_CHUNK_BYTES:
                flush()
        chunk += value.to_bytes(unitsize, "little") * (cap.samples - pos)
        flush(final=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# VCD / gnuplot（文本，逐块产出，适合流式下载）
# ---------------------------------------------------------------------------
def _timescale(rate: float):
    """选一个时间单位，使采样周期是它的整数倍。返回 (单位文字, 每个采样点的计数)。"""
    period = 1.0 / rate
    units = (("s", 1.0), ("ms", 1e-3), ("us", 1e-6), ("ns", 1e-9), ("ps", 1e-12), ("fs", 1e-15))
    # 优先让一个时间单位正好等于采样周期（VCD 只允许 1 / 10 / 100 倍）：时间戳就是采样点序号
    for name, val in units:
        for m in (1, 10, 100):
            if abs(period - m * val) <= period * 1e-9:
                return f"{m} {name}", 1
    for name, val in units:
        k = period / val
        if k >= 1 and abs(k - round(k)) < 1e-6:
            return f"1 {name}", int(round(k))
    return "1 fs", max(1, int(round(period / 1e-15)))


def _vcd_id(i: int) -> str:
    chars = "!\"#$%&'()*+,-./:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~"
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, len(chars))
        s = chars[r] + s
    return s


def iter_vcd(cap: "lg.Capture"):
    unit, k = _timescale(cap.samplerate)
    ids = [_vcd_id(c) for c in range(cap.nch)]
    head = [f"$date {time.strftime('%Y-%m-%d %H:%M:%S')} $end", "$version 仪器调试中心 逻辑分析仪 $end",
            f"$comment 采样率 {rate_string(cap.samplerate)} $end", f"$timescale {unit} $end",
            "$scope module logic $end"]
    for c in range(cap.nch):
        nm = re.sub(r"\s+", "_", cap.names[c]) or f"D{cap.indices[c]}"
        head.append(f"$var wire 1 {ids[c]} {nm} $end")
    head += ["$upscope $end", "$enddefinitions $end", "#0", "$dumpvars"]
    head += [f"{cap.init[c]}{ids[c]}" for c in range(cap.nch)]
    head.append("$end")
    yield "\n".join(head) + "\n"
    lv = list(cap.init)
    out = []
    for s, chans in merged_changes(cap):
        if s >= cap.samples:
            break
        out.append(f"#{s * k}")
        for c in chans:
            lv[c] ^= 1
            out.append(f"{lv[c]}{ids[c]}")
        if len(out) > 20000:
            yield "\n".join(out) + "\n"
            out = []
    out.append(f"#{cap.samples * k}")
    yield "\n".join(out) + "\n"


def iter_gnuplot(cap: "lg.Capture"):
    head = [f"# 仪器调试中心 逻辑分析仪导出（gnuplot），采样率 {rate_string(cap.samplerate)}",
            f"# 采样点数 {cap.samples}", "# 第 1 列：时间（秒）"]
    head += [f"# 第 {c + 2} 列：{cap.names[c]}（D{cap.indices[c]}）" for c in range(cap.nch)]
    yield "\n".join(head) + "\n"
    lv = list(cap.init)
    rate = cap.samplerate or 1.0

    def row(s):
        return f"{s / rate:.12g}\t" + "\t".join(str(v) for v in lv)
    out = [row(0)]
    for s, chans in merged_changes(cap):
        if s >= cap.samples:
            break
        out.append(row(s - 1) if s > 0 else row(0))      # 变化前一点，画成阶梯
        for c in chans:
            lv[c] ^= 1
        out.append(row(s))
        if len(out) > 20000:
            yield "\n".join(out) + "\n"
            out = []
    out.append(row(cap.samples - 1))
    yield "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# 让原有的“导入文件”也能打开 .dsl（不修改 logic.py：包装其 parse_file）
# ---------------------------------------------------------------------------
def install_import_hook():
    if getattr(lg.parse_file, "_dsl_hooked", False):
        return
    orig = lg.parse_file

    def parse_file(filename, data, samplerate=None):
        if is_dsl(filename, data):
            return read_dsl(data, filename)
        return orig(filename, data, samplerate)
    parse_file._dsl_hooked = True
    lg.parse_file = parse_file
