"""协议解码引擎对外接口。

    available() -> (bool, 原因)
    list_decoders() -> [元数据]
    get_decoder(id) -> 元数据 | None
    run(samplerate, num_samples, channels, stack, start=0, end=None,
        max_annotations=200000, timeout_s=30) -> 结果

channels：{采集通道号: (初始电平, 跳变采样点列表)}，跳变点 t 表示从采样 t 起电平翻转，
即 level(i) = init ^ (#{t <= i} & 1)。
stack：[{"id": 解码器 id, "channels": {解码器通道 id: 采集通道号}, "options": {...}}, ...]，
第一个是直接解码逻辑数据的底层解码器，后面的依次堆叠在前一个的 OUTPUT_PYTHON 上。

wait() 在跳变点之间跳转（二分查找），不逐个采样遍历，百万级采样也很快。
"""

from __future__ import annotations

import bisect
import re
import threading
import time
import traceback

from . import loader
from . import sigrokdecode as srd

MAX_TEXT_LEN = 200
BINARY_HEAD = 4096


class _Abort(srd.TerminateDecoding):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# 公共接口
# ---------------------------------------------------------------------------
def available() -> tuple[bool, str]:
    reg = loader.load()
    if loader.source_dir() is None:
        return False, ("未找到协议解码器目录：请运行 tools/fetch_dsview.sh 获取 DSView 解码器，"
                       "或设置环境变量 SRD_DECODERS_DIR")
    if not reg:
        return False, f"解码器目录 {loader.source_dir()} 中没有可加载的解码器"
    return True, f"已加载 {len(reg)} 个解码器（{loader.source_dir()}）"


def list_decoders() -> list[dict]:
    reg = loader.load()
    return sorted((e["meta"] for e in reg.values()), key=lambda m: (m["name"].lower(), m["id"]))


def get_decoder(dec_id: str) -> dict | None:
    e = loader.load().get(dec_id)
    return e["meta"] if e else None


def status() -> dict:
    ok, msg = available()
    return {"available": ok, "message": msg, "count": len(loader.load()),
            "failed": loader.failed(), "dir": str(loader.source_dir() or "")}


# ---------------------------------------------------------------------------
# 运行时
# ---------------------------------------------------------------------------
class _Signal:
    __slots__ = ("init", "edges")

    def __init__(self, init: int, edges: list):
        self.init = int(init) & 1
        self.edges = edges

    def value(self, s: int) -> int:
        return self.init ^ (bisect.bisect_right(self.edges, s) & 1)

    def is_edge(self, s: int) -> bool:
        i = bisect.bisect_left(self.edges, s)
        return i < len(self.edges) and self.edges[i] == s

    def next_edge(self, s: int):
        """>= s 的第一个跳变点。"""
        i = bisect.bisect_left(self.edges, s)
        return self.edges[i] if i < len(self.edges) else None


class _Session:
    def __init__(self, samplerate, start, end, max_annotations, deadline, num_format="hex"):
        self.num_format = num_format if num_format in NUM_FORMATS else "hex"
        self.samplerate = samplerate
        self.start = start
        self.end = end
        self.max_annotations = max_annotations
        self.deadline = deadline
        self.annotations: list = []
        self.row_counts: dict = {}
        self.binary: dict = {}
        self.errors: list = []
        self.logs: list = []
        self.truncated = False
        self.abort = None
        self._tick = 0

    def check(self):
        if self.abort:
            raise _Abort(self.abort)
        self._tick += 1
        if (self._tick & 63) == 0 and time.monotonic() > self.deadline:
            self.abort = "解码超时"
            raise _Abort(self.abort)


class _Runtime:
    """一个解码器实例的运行时（数据访问、输出注册、注解收集、堆叠转发）。"""

    def __init__(self, session: _Session, index: int, entry: dict, signals: list | None):
        self.s = session
        self.index = index
        self.meta = entry["meta"]
        self.cls = entry["cls"]
        self.signals = signals          # 底层解码器：每个解码器通道一个 _Signal 或 None
        self.outputs: list = []         # (类型, proto_id)
        self.upper: list = []           # 堆叠在本解码器上的运行时
        self.obj = None
        self.ann_rows = {}
        for r_id, r_desc, anns in self.meta["annotation_rows"]:
            for a in anns:
                self.ann_rows.setdefault(a, (r_id, r_desc))
        # wait() 状态（对应 libsigrokdecode 的 abs_cur_samplenum / abs_cur_matched / first_pos）
        self.num_format = session.num_format
        self.num_bits = None
        self.cur = session.start
        self.cur_matched = False
        self.first_pos = True
        self.had_conds = False
        self.dead = False

    # -- 解码器 API -------------------------------------------------------
    def register(self, output_type, proto_id=None, meta=None):
        self.outputs.append((int(output_type), proto_id))
        return len(self.outputs) - 1

    def has_channel(self, index):
        if self.signals is None:
            return False
        return 0 <= int(index) < len(self.signals) and self.signals[int(index)] is not None

    def log(self, msg):
        if len(self.s.logs) < 200:
            self.s.logs.append(f"{self.meta['id']}: {msg}")

    def put(self, ss, es, oid, data):
        s = self.s
        s.check()
        try:
            otype = self.outputs[oid][0]
        except (IndexError, TypeError):
            raise ValueError(f"put() 使用了未注册的输出 {oid}") from None
        ss, es = int(ss), int(es)
        if otype == srd.OUTPUT_ANN:
            self._put_ann(ss, es, data)
        elif otype == srd.OUTPUT_PYTHON:
            for up in self.upper:
                if up.dead:
                    continue
                try:
                    up.obj.decode(ss, es, data)
                except srd.TerminateDecoding:
                    raise
                except Exception as exc:  # noqa: BLE001
                    up.dead = True
                    s.errors.append(_fmt_exc(up.meta["id"], exc))
        elif otype == srd.OUTPUT_BINARY:
            if isinstance(data, (list, tuple)) and len(data) == 2:
                cls_idx, payload = data
                key = (self.index, int(cls_idx))
                b = s.binary.setdefault(key, bytearray())
                if isinstance(payload, (bytes, bytearray)) and len(b) < BINARY_HEAD:
                    b.extend(payload[:BINARY_HEAD - len(b)])
                s.binary.setdefault(("n",) + key, [0])[0] += len(payload) if hasattr(payload, "__len__") else 0

    def _put_ann(self, ss, es, data):
        s = self.s
        if not (isinstance(data, (list, tuple)) and len(data) == 2):
            raise ValueError("注解格式应为 [类别, [文本, ...]]")
        cls_idx, texts = data
        cls_idx = int(cls_idx)
        anns = self.meta["annotations"]
        if not 0 <= cls_idx < len(anns):
            raise ValueError(f"注解类别 {cls_idx} 未定义")
        if len(s.annotations) >= s.max_annotations:
            s.truncated = True
            s.abort = f"注解数量超过上限 {s.max_annotations}，已停止解码"
            raise _Abort(s.abort)
        raw, hexs = [], None
        for t in (texts if isinstance(texts, (list, tuple)) else [texts]):
            if isinstance(t, bool):
                t = int(t)
            if isinstance(t, int):
                hexs = f"{t:02X}" if t >= 0 else f"-{-t:02X}"
                continue
            t = str(t)
            if t.startswith("@") and len(t) > 1:
                body = t[1:].strip()
                if _HEX_RE.match(body):
                    # DSView 扩展：@ 开头为十六进制数值，按解码器的 format 选项显示
                    hexs = body.upper()
                    continue
                t = t[1:]      # @ 后不是十六进制：去掉 @ 当普通文本
            raw.append(t[:MAX_TEXT_LEN])
        rec = {"start": ss, "end": max(ss, es), "decoder": self.meta["id"], "decoder_index": self.index,
               "ann": cls_idx, "ann_id": anns[cls_idx][0]}
        if hexs is not None:
            num = _fmt_num(hexs, self.num_format, self.num_bits)
            out = [t.replace("{$}", num) for t in raw] if raw else [num]
            rec["hex"] = hexs
            try:
                if len(hexs) <= 16 and " " not in hexs:
                    rec["value"] = int(hexs, 16)
            except ValueError:
                pass
        else:
            out = raw
        row_id, row_desc = self.ann_rows.get(cls_idx, (anns[cls_idx][0], anns[cls_idx][1]))
        rec["row"] = row_id
        rec["row_desc"] = row_desc
        rec["texts"] = out or [""]
        s.annotations.append(rec)
        k = (self.index, row_id)
        s.row_counts[k] = s.row_counts.get(k, 0) + 1

    # -- wait() -----------------------------------------------------------
    def _parse(self, conds):
        """返回条件列表；每个条件是 [(通道, 类型)] 与 skip 数（或 None）。"""
        if conds is None:
            return None
        if isinstance(conds, dict):
            conds = [conds] if conds else []
        if not isinstance(conds, (list, tuple)):
            raise TypeError("wait() 的条件必须是 dict 或 list")
        if len(conds) == 0:
            return None
        out = []
        for c in conds:
            if not isinstance(c, dict):
                raise TypeError("wait() 的条件必须是 dict")
            terms, skip = [], None
            for k, v in c.items():
                if isinstance(k, str):
                    skip = int(v)
                else:
                    t = str(v)[:1]
                    if t not in "hlrfen" or not t:
                        raise ValueError(f"未知的条件类型 {v!r}")
                    terms.append((int(k), t))
            out.append((terms, skip))
        return out

    def _val(self, ch, s):
        sig = self.signals[ch] if 0 <= ch < len(self.signals) else None
        return sig.value(s) if sig is not None else 0

    def _old(self, ch, s):
        # 第一个采样之前的“旧值”取第一个采样本身（SRD_INITIAL_PIN_SAME_AS_SAMPLE0）
        return self._val(ch, s - 1) if s > self.s.start else self._val(ch, s)

    def _term_ok(self, ch, t, s):
        v = self._val(ch, s)
        if t == "h":
            return v == 1
        if t == "l":
            return v == 0
        o = self._old(ch, s)
        if t == "r":
            return o == 0 and v == 1
        if t == "f":
            return o == 1 and v == 0
        if t == "e":
            return o != v
        return o == v   # 'n'

    def _all_ok(self, terms, s):
        for ch, t in terms:
            if not self._term_ok(ch, t, s):
                return False
        return True

    def _earliest(self, terms, skip, a):
        """条件（与）在 >= a 的最早满足位置；数据结束前不满足返回 None。"""
        end = self.s.end
        if skip is not None:
            target = self.cur + skip
            if target >= end or target < self.s.start:
                return None
            if target < a and not (skip == 0 and self.cur_matched):
                return None
            return target if self._all_ok(terms, target) else None
        if a >= end:
            return None
        edge_terms = [(ch, t) for ch, t in terms if t in "rfe"]
        if edge_terms:
            # 选“后续跳变最少”的边沿通道作为候选来源
            best = None
            for ch, _t in edge_terms:
                sig = self.signals[ch] if 0 <= ch < len(self.signals) else None
                if sig is None:
                    return None        # 未连接的通道永远没有边沿
                i = bisect.bisect_left(sig.edges, max(a, self.s.start + 1))
                rem = len(sig.edges) - i
                if best is None or rem < best[0]:
                    best = (rem, sig, i)
            _rem, sig, i = best
            edges = sig.edges
            n = len(edges)
            while i < n:
                s = edges[i]
                if s >= end:
                    return None
                if self._all_ok(terms, s):
                    return s
                i += 1
                if (i & 1023) == 0:
                    self.s.check()
            return None
        # 只有电平 / 无边沿条件：从 a 开始，在相关通道的跳变点（及其后一个采样）上检查
        chans = sorted({ch for ch, _t in terms if 0 <= ch < len(self.signals) and self.signals[ch] is not None})
        s = a
        guard = 0
        while s < end:
            if self._all_ok(terms, s):
                return s
            nxt = None
            for ch in chans:
                sig = self.signals[ch]
                e = sig.next_edge(s + 1)
                if e is not None and (nxt is None or e < nxt):
                    nxt = e
                if sig.is_edge(s) and (nxt is None or s + 1 < nxt):
                    nxt = s + 1   # 'n' 条件在跳变点不满足，下一个采样可能满足
            if nxt is None:
                return None
            s = nxt
            guard += 1
            if (guard & 1023) == 0:
                self.s.check()
        return None

    def wait(self, conds=None):
        if self.signals is None:
            raise RuntimeError("堆叠解码器不能调用 wait()")
        self.s.check()
        parsed = self._parse(conds)
        if parsed is None:
            # 无条件：首次返回采样 0，之后返回下一个采样
            if not self.first_pos and self.cur != self.s.start:
                n = 1
            elif not self.had_conds:
                n = 0
            else:
                n = 1
            parsed = [([], n)]
        a = self.cur + 1 if self.cur_matched else self.cur
        found = None
        for terms, skip in parsed:
            for ch, _t in terms:
                if ch < 0 or ch >= len(self.signals):
                    raise ValueError(f"wait() 引用了不存在的通道 {ch}")
            s = self._earliest(terms, skip, a)
            if s is not None and (found is None or s < found):
                found = s
        self.had_conds = True
        self.first_pos = False
        if found is None:
            raise srd.TerminateDecoding()
        mask = 0
        for j, (terms, skip) in enumerate(parsed):
            if skip is not None:
                ok = (self.cur + skip == found) and self._all_ok(terms, found)
            else:
                ok = self._all_ok(terms, found)
            if ok:
                mask |= 1 << j
        self.cur = found
        self.cur_matched = True
        obj = self.obj
        obj.samplenum = found
        obj.matched = mask or 1
        return tuple(sig.value(found) if sig is not None else 0xFF for sig in self.signals)


NUM_FORMATS = ("hex", "dec", "oct", "bin", "ascii")


_HEX_RE = re.compile(r"^[0-9A-Fa-f]+( [0-9A-Fa-f]+)*$")


def _fmt_num(hexs: str, fmt: str, bits: int | None = None) -> str:
    """按 DSView 的数值显示格式（ascii/dec/hex/oct/bin）转换十六进制字符串。

    多字节（空格分隔）时逐字节转换；bin 按解码器位宽补零（未知时按十六进制位数×4）。
    """
    if not hexs:
        return hexs
    if " " in hexs:
        if fmt == "hex":
            return hexs
        parts = [_fmt_num(h, fmt, 8 if bits is None else min(bits, 8)) for h in hexs.split(" ")]
        return ("" if fmt == "ascii" else " ").join(parts)
    if fmt == "hex":
        return hexs
    try:
        neg = hexs.startswith("-")
        v = int(hexs.lstrip("-"), 16)
    except ValueError:
        return hexs
    if fmt == "dec":
        return ("-" if neg else "") + str(v)
    if fmt == "oct":
        return ("-" if neg else "") + format(v, "o")
    if fmt == "bin":
        width = bits if bits and bits > 0 else 4 * len(hexs.lstrip("-"))
        return format(v, "0%db" % width)
    if fmt == "ascii":
        return chr(v) if 32 <= v < 127 else f"[{hexs.lstrip('-').zfill(2)}]"
    return hexs


def _fmt_exc(dec_id, exc) -> str:
    tb = traceback.extract_tb(exc.__traceback__)
    where = ""
    for fr in reversed(tb):
        if "_srdpd" in fr.filename or "decoders" in fr.filename:
            where = f"（{fr.filename.split('decoders/')[-1]}:{fr.lineno}）"
            break
    return f"{dec_id}: {type(exc).__name__}: {exc}{where}"


def _coerce_options(meta: dict, given: dict) -> dict:
    out = {}
    given = given or {}
    for o in meta["options"]:
        oid, default = o["id"], o["default"]
        v = given.get(oid, default)
        try:
            if isinstance(default, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif isinstance(default, int):
                v = int(float(v))
            elif isinstance(default, float):
                v = float(v)
            elif default is not None:
                v = str(v)
        except (TypeError, ValueError):
            raise ValueError(f"{meta['id']} 选项 {oid} 的值无效：{v!r}") from None
        if o["values"] and v != default:      # 默认值不检查（个别解码器的默认值不在列表里）
            vals = o["values"]
            if v not in vals:
                # 选项值类型可能与传入不同（如 "8" 与 8）
                match = [x for x in vals if str(x) == str(v)]
                if not match:
                    raise ValueError(f"{meta['id']} 选项 {oid} 只能取 {vals}")
                v = match[0]
        out[oid] = v
    return out


def _instantiate(rt: _Runtime, options: dict, samplerate: float):
    cls = rt.cls
    obj = cls.__new__(cls)
    obj._srd_rt = rt
    obj.options = dict(options)
    obj.samplenum = 0
    obj.matched = 0
    rt.obj = obj
    if cls.__init__ is not object.__init__:
        obj.__init__()
    obj.options = dict(options)
    if samplerate and hasattr(obj, "metadata"):
        obj.metadata(srd.SRD_CONF_SAMPLERATE, int(samplerate) if float(samplerate).is_integer() else samplerate)
    if hasattr(obj, "start"):
        obj.start()
    obj.samplenum = 0
    obj.matched = 0


def run(samplerate: float, num_samples: int, channels: dict, stack: list, start: int = 0,
        end: int | None = None, max_annotations: int = 200000, timeout_s: float = 30.0,
        num_format: str = "hex") -> dict:
    t0 = time.monotonic()
    reg = loader.load()
    if not stack:
        raise ValueError("解码栈为空")
    end = int(num_samples if end is None else min(int(end), int(num_samples)))
    start = max(0, int(start))
    if end <= start:
        raise ValueError("解码范围为空")
    session = _Session(float(samplerate or 0), start, end, int(max_annotations),
                       t0 + float(timeout_s), num_format)
    rts: list[_Runtime] = []
    for i, item in enumerate(stack):
        dec_id = item.get("id")
        entry = reg.get(dec_id)
        if entry is None:
            raise ValueError(f"没有解码器 {dec_id}")
        meta = entry["meta"]
        if i == 0:
            if "logic" not in meta["inputs"]:
                raise ValueError(f"{meta['name']} 不能直接解码逻辑信号（输入为 {meta['inputs']}），需要堆叠在其它解码器上")
            mapping = item.get("channels") or {}
            pd_chs = meta["channels"] + meta["optional_channels"]
            signals = []
            for k, ch in enumerate(pd_chs):
                cap = mapping.get(ch["id"])
                if cap is None or cap == "" or (isinstance(cap, int) and cap < 0):
                    if k < len(meta["channels"]):
                        raise ValueError(f"{meta['name']} 缺少必需通道 {ch['name']}")
                    signals.append(None)
                    continue
                cap = int(cap)
                if cap not in channels:
                    raise ValueError(f"{meta['name']} 的通道 {ch['name']} 映射到不存在的采集通道 {cap}")
                init, edges = channels[cap]
                signals.append(_Signal(init, edges))
            rt = _Runtime(session, i, entry, signals)
        else:
            lower = rts[-1].meta
            if not set(meta["inputs"]) & set(lower["outputs"]):
                raise ValueError(f"{meta['name']}（输入 {meta['inputs']}）不能堆叠在 "
                                 f"{lower['name']}（输出 {lower['outputs']}）上")
            rt = _Runtime(session, i, entry, None)
            rts[-1].upper.append(rt)
        rt.options = _coerce_options(meta, item.get("options") or {})
        fmt = rt.options.get("format")
        if isinstance(fmt, str) and fmt.lower() in NUM_FORMATS:
            rt.num_format = fmt.lower()       # 解码器自带 format 选项时以它为准（与 DSView 一致）
        for key in ("num_data_bits", "wordsize", "bits", "word_size", "data_bits"):
            v = rt.options.get(key)
            if isinstance(v, int) and 0 < v <= 128:
                rt.num_bits = v
                break
        rts.append(rt)

    result_box: dict = {}

    def work():
        try:
            for rt in rts:
                try:
                    _instantiate(rt, rt.options, session.samplerate)
                except srd.TerminateDecoding:
                    raise
                except Exception as exc:  # noqa: BLE001
                    session.errors.append(_fmt_exc(rt.meta["id"], exc))
                    if rt.index == 0:
                        return
                    rt.dead = True
            try:
                rts[0].obj.decode()
            except _Abort:
                raise
            except srd.TerminateDecoding:
                pass
            # 数据结束：与 DSView 一样设置 last_samplenum 并调用各解码器的 end() 收尾
            for rt in rts:
                if rt.dead or rt.obj is None or not hasattr(rt.obj, "end"):
                    continue
                rt.obj.last_samplenum = session.end
                try:
                    rt.obj.end()
                except srd.TerminateDecoding:
                    pass
                except Exception as exc:  # noqa: BLE001
                    session.errors.append(_fmt_exc(rt.meta["id"], exc))
        except _Abort as exc:
            if exc.reason and exc.reason not in session.errors:
                session.errors.append(exc.reason)
        except Exception as exc:  # noqa: BLE001
            session.errors.append(_fmt_exc(rts[0].meta["id"], exc))
        finally:
            result_box["done"] = True

    th = threading.Thread(target=work, name="srd-run", daemon=True)
    th.start()
    th.join(float(timeout_s) + 2.0)
    if th.is_alive():
        session.abort = "解码器无响应（超时），已放弃"
        session.errors.append(session.abort)
        session.truncated = True
        th.join(1.0)

    rows = []
    for rt in rts:
        for r_id, r_desc, _anns in rt.meta["annotation_rows"]:
            rows.append({"decoder": rt.meta["id"], "decoder_name": rt.meta["name"], "decoder_index": rt.index,
                         "row": r_id, "desc": r_desc, "count": session.row_counts.get((rt.index, r_id), 0)})
    binary = []
    for key, data in session.binary.items():
        if key and key[0] == "n":
            continue
        idx, cls_idx = key
        meta = rts[idx].meta
        name = meta["binary"][cls_idx][1] if cls_idx < len(meta["binary"]) else str(cls_idx)
        binary.append({"decoder_index": idx, "decoder": meta["id"], "class": cls_idx, "name": name,
                       "bytes": session.binary.get(("n", idx, cls_idx), [len(data)])[0],
                       "head_hex": bytes(data).hex()})
    anns = session.annotations
    anns.sort(key=lambda a: (a["start"], a["decoder_index"]))
    return {
        "annotations": anns,
        "rows": rows,
        "binary": binary,
        "errors": session.errors,
        "logs": session.logs,
        "truncated": session.truncated,
        "elapsed_s": round(time.monotonic() - t0, 4),
        "stack": [{"id": rt.meta["id"], "name": rt.meta["name"], "options": rt.options} for rt in rts],
    }

