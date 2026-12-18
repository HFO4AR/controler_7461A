"""DreamSourceLab 逻辑分析仪（DSLogic Plus 等）原生驱动的 Python 封装。

底层是 DSView 官方 libsigrok4DSL（GPLv3）加本项目的 native/dslcap.c，
编译为 native/build/libdslcap.so：

    bash tools/fetch_dsview.sh     # 没有 third_party/DSView 时先下载固定版本源码
    bash tools/build_dslogic.sh    # 编译（需要 gcc、glib2-devel、libusb1-devel、zlib-devel）

设备一直保持打开（FPGA 位流只在打开时下载一次），同一时间只做一次采集。
采集结果是每个通道的初始电平与跳变样本序号，和 logic.py 的 Capture 结构一致。

DSLogic Plus 的通道模式（缓冲模式）：100 MHz × 16、200 MHz × 8、400 MHz × 4；
流模式：20 MHz × 16、25 MHz × 12、50 MHz × 6、100 MHz × 3。阈值电压 0~5 V。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import time
from pathlib import Path

from .base import InstrumentError

BASE_DIR = Path(__file__).resolve().parents[1]
LIB_DEFAULT = BASE_DIR / "native" / "build" / "libdslcap.so"
RES_DEFAULT = BASE_DIR / "native" / "res"
BUILD_HINT = "运行 bash tools/build_dslogic.sh 编译驱动（缺少源码时先运行 bash tools/fetch_dsview.sh）"

LO_OP_BUFFER = 0
LO_OP_STREAM = 1
OP_MODE_LABEL = {LO_OP_BUFFER: "缓冲模式（Buffer）", LO_OP_STREAM: "流模式（Stream）", 2: "内部测试",
                 3: "外部测试", 4: "内存回环测试"}
FILTER_LABEL = {0: "无", 1: "1T（滤除 1 个采样时钟宽的毛刺）"}
BUFFER_LABEL = {0: "立即停止（丢弃）", 1: "上传已采集的数据"}
TRIG_MODE = {"simple": 0, "advanced": 1, "serial": 2}
TRIGGER_CODE = {"none": "X", "rising": "R", "falling": "F", "high": "1", "low": "0", "edge": "C",
                "any": "C"}

_LOCK = threading.RLock()


def _fmt_depth(n: int) -> str:
    for div, unit in ((1024 ** 3, "G"), (1024 ** 2, "M"), (1024, "K")):
        if n >= div and n % div == 0:
            return f"{n // div}{unit} 点"
    for div, unit in ((1e9, "G"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:g}{unit} 点"
    return f"{n} 点"


def normalize_trigger(spec: dict | None) -> dict:
    """把旧格式 {"type": "rising", "channel": 3} 转成新格式 {"mode": "simple", "simple": {"3": "R"}}。"""
    spec = dict(spec or {})
    if "mode" not in spec:
        t = spec.get("type", "none")
        code = TRIGGER_CODE.get(t, "X")
        if code == "X":
            spec = {"mode": "none", "position": spec.get("position", 10)}
        else:
            spec = {"mode": "simple", "position": spec.get("position", 10),
                    "simple": {str(int(spec.get("channel", 0) or 0)): code}}
    spec.setdefault("position", 10)
    return spec


def serial_value_pattern(ser: dict, bits: int) -> str:
    """串行触发数据值 → 每位一个字符（第 i 个字符为第 i 位，X 表示不关心）。"""
    patt = ser.get("value_pattern")
    if patt:     # 直接给出二进制模式（高位在前，如 "1010XXXX"）
        p = str(patt).upper().replace(" ", "")[-16:]
        return "".join(reversed(p)).ljust(16, "X")
    v = int(ser.get("value", 0) or 0)
    return "".join(str((v >> i) & 1) if i < bits else "X" for i in range(16))
_LIB = None
_INITED = False


def _fmt_rate(hz: int) -> str:
    for div, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if hz >= div:
            v = hz / div
            return f"{v:g} {unit}"
    return f"{hz} Hz"


def _mode_label(name: str) -> str:
    """把 "Use Channels 0~3 (Max 400MHz)" 之类转成 "400 MHz × 4 通道"。"""
    m_rate = re.search(r"Max\s*([\d.]+)\s*([GMk]?)Hz", name or "", re.I)
    m_n = re.search(r"Channels\s*0~(\d+)", name or "") or re.search(r"Use\s+(\d+)\s+Channels", name or "")
    if not m_rate or not m_n:
        return name
    n = int(m_n.group(1)) + (1 if "~" in m_n.group(0) else 0)
    return f"{m_rate.group(1)} {m_rate.group(2).upper() if m_rate.group(2) != 'k' else 'k'}Hz × {n} 通道"


class DSLogicNative:
    """单例式封装：libsigrok4DSL 是进程级全局状态，只能有一个活动设备。"""

    def __init__(self, lib_path: str | None = None, res_dir: str | None = None):
        self.lib_path = Path(lib_path or os.environ.get("DSLOGIC_LIB") or LIB_DEFAULT)
        self.res_dir = Path(res_dir or os.environ.get("DSLOGIC_RES") or RES_DEFAULT)
        self.opened = False
        self.device_name = ""
        self.is_demo = False
        self._info: dict = {}

    # -- 库加载 -----------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        if not self.lib_path.exists():
            return False, f"未找到 DSLogic 驱动库 {self.lib_path.relative_to(BASE_DIR) if self.lib_path.is_relative_to(BASE_DIR) else self.lib_path}；{BUILD_HINT}"
        try:
            self._load()
        except InstrumentError as exc:
            return False, str(exc)
        return True, "DSLogic 驱动可用"

    def _load(self):
        global _LIB, _INITED
        with _LOCK:
            if _LIB is None:
                try:
                    lib = ctypes.CDLL(str(self.lib_path))
                except OSError as exc:
                    raise InstrumentError(f"加载 {self.lib_path.name} 失败：{exc}；{BUILD_HINT}", "unsupported") from exc
                self._bind(lib)
                _LIB = lib
            if not _INITED:
                user_dir = self.lib_path.parent / "user"
                for sub in ("demo/logic", "demo/dso", "demo/analog"):
                    (user_dir / sub).mkdir(parents=True, exist_ok=True)
                r = _LIB.dslc_init(str(self.res_dir).encode(), str(user_dir).encode(),
                                   int(os.environ.get("DSLOGIC_LOG", "1")))
                if r != 0:
                    raise InstrumentError(f"DSLogic 驱动初始化失败：{self._err()}", "device_error")
                _INITED = True
            return _LIB

    @staticmethod
    def _bind(lib):
        c = ctypes
        sig = {
            "dslc_init": ([c.c_char_p, c.c_char_p, c.c_int], c.c_int),
            "dslc_exit": ([], c.c_int),
            "dslc_list": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_reload": ([], c.c_int),
            "dslc_open": ([c.c_int], c.c_int),
            "dslc_close": ([], c.c_int),
            "dslc_info": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_init_status": ([], c.c_int),
            "dslc_set_samplerate": ([c.c_uint64], c.c_int),
            "dslc_set_limit": ([c.c_uint64], c.c_int),
            "dslc_set_vth": ([c.c_double], c.c_int),
            "dslc_set_op_mode": ([c.c_int], c.c_int),
            "dslc_set_ch_mode": ([c.c_int], c.c_int),
            "dslc_set_filter": ([c.c_int], c.c_int),
            "dslc_enable_channel": ([c.c_int, c.c_int], c.c_int),
            "dslc_set_trigger": ([c.c_int, c.c_int, c.c_int, c.c_int], c.c_int),
            "dslc_set_max_edges": ([c.c_uint64], None),
            "dslc_start": ([], c.c_int),
            "dslc_wait": ([c.c_int], c.c_int),
            "dslc_stop": ([], c.c_int),
            "dslc_is_collecting": ([], c.c_int),
            "dslc_result": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_edge_count": ([c.c_int], c.c_uint64),
            "dslc_copy_edges": ([c.c_int, c.POINTER(c.c_uint64), c.c_uint64], c.c_uint64),
            "dslc_channel_init": ([c.c_int], c.c_int),
            "dslc_test_feed": ([c.POINTER(c.c_int), c.c_int, c.c_uint64, c.c_char_p, c.c_uint64], c.c_int),
            "dslc_set_option": ([c.c_char_p, c.c_double], c.c_int),
            "dslc_options": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_status": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_trigger_setup": ([c.c_int, c.c_int, c.c_int, c.c_int], c.c_int),
            "dslc_trigger_probe": ([c.c_int, c.c_int, c.c_int], c.c_int),
            "dslc_trigger_stage": ([c.c_int, c.c_char_p, c.c_char_p, c.c_int, c.c_int, c.c_int, c.c_int,
                                    c.c_int], c.c_int),
            "dslc_trigger_dump": ([c.c_char_p, c.c_int], c.c_int),
            "dslc_last_error": ([], c.c_char_p),
            "dslc_last_message": ([], c.c_char_p),
            "dslc_version": ([], c.c_char_p),
        }
        for name, (args, res) in sig.items():
            fn = getattr(lib, name)
            fn.argtypes = args
            fn.restype = res

    def _err(self) -> str:
        if _LIB is None:
            return ""
        return (_LIB.dslc_last_error() or b"").decode("utf-8", "replace")

    def _json(self, fn) -> dict | list:
        n = fn(None, 0)
        buf = ctypes.create_string_buffer(n + 16)
        fn(buf, n + 16)
        return json.loads(buf.value.decode("utf-8", "replace") or "null")

    def _check(self, r: int, what: str):
        if r != 0:
            raise InstrumentError(f"{what}失败：{self._err() or f'错误码 {r}'}", "device_error")

    # -- 设备 -------------------------------------------------------------
    def scan(self) -> list:
        lib = self._load()
        with _LOCK:
            return self._json(lib.dslc_list)

    def open(self, index: int | None = None, allow_demo: bool = False) -> dict:
        lib = self._load()
        with _LOCK:
            devices = self._json(lib.dslc_list)
            if index is None:
                real = [d for d in devices if not d["demo"]]
                if real:
                    index = real[0]["index"]
                elif allow_demo and devices:
                    index = devices[0]["index"]
                else:
                    raise InstrumentError("没有发现 DreamSourceLab 设备：检查 USB 线（建议接 USB 3.0 口）"
                                          "与 udev 规则 60-dreamsourcelab.rules", "connect_failed")
            dev = next((d for d in devices if d["index"] == index), None)
            if dev is None:
                raise InstrumentError(f"没有序号为 {index} 的设备", "connect_failed")
            if dev["demo"] and not allow_demo:
                raise InstrumentError("只找到演示设备（Demo Device），没有连接实物", "connect_failed")
            self._check(lib.dslc_open(int(index)), f"打开 {dev['name']} ")
            # 硬件设备打开时要下载 FPGA 位流，等初始化完成
            deadline = time.monotonic() + 10
            while lib.dslc_init_status() == 1 and time.monotonic() < deadline:   # SR_ST_INITIALIZING
                time.sleep(0.05)
            self.opened = True
            self.device_name = dev["name"]
            self.is_demo = bool(dev["demo"])
            return self.info()

    def info(self) -> dict:
        lib = self._load()
        with _LOCK:
            info = self._json(lib.dslc_info)
        if not info.get("active"):
            self.opened = False
            raise InstrumentError("DSLogic 未打开", "offline")
        for m in info.get("ch_modes") or []:
            m["label"] = _mode_label(m.get("name", ""))
        self._info = info
        return info

    def close(self):
        if _LIB is None:
            return
        with _LOCK:
            _LIB.dslc_close()
            self.opened = False

    @staticmethod
    def shutdown():
        """退出进程前释放库（关闭热插拔线程）。"""
        global _INITED
        with _LOCK:
            if _LIB is not None and _INITED:
                _LIB.dslc_exit()
                _INITED = False

    # -- 设置 -------------------------------------------------------------
    def configure(self, samplerate=None, samples=None, vth=None, op_mode=None, ch_mode=None,
                  channels=None, trigger=None) -> dict:
        lib = self._load()
        if not self.opened:
            raise InstrumentError("DSLogic 未打开", "offline")
        with _LOCK:
            if lib.dslc_is_collecting():
                raise InstrumentError("正在采集，不能修改设置", "busy")
            # 先改运行模式/通道模式（会重设通道数与采样率范围），再改采样率与点数
            if op_mode is not None:
                self._check(lib.dslc_set_op_mode(int(op_mode)), "设置运行模式")
            if ch_mode is not None:
                self._check(lib.dslc_set_ch_mode(int(ch_mode)), "设置通道模式")
            info = self.info()
            if samplerate is not None:
                rate = int(samplerate)
                rates = info.get("samplerates") or []
                maxr = info.get("max_samplerate")
                if rates and rate not in rates:
                    raise InstrumentError(f"采样率 {_fmt_rate(rate)} 不在当前模式支持的列表中", "bad_request")
                if maxr and rate > maxr:
                    raise InstrumentError(f"当前通道模式最高 {_fmt_rate(maxr)}，请切换通道模式", "bad_request")
                self._check(lib.dslc_set_samplerate(rate), "设置采样率")
            if samples is not None:
                n = int(samples)
                if n <= 0:
                    raise InstrumentError("采样点数必须大于 0", "bad_request")
                self._check(lib.dslc_set_limit(n), "设置采样点数")
            if vth is not None:
                v = float(vth)
                if not 0.0 <= v <= 5.0:
                    raise InstrumentError("阈值电压范围 0 ~ 5 V", "bad_request")
                if "vth" in info:
                    self._check(lib.dslc_set_vth(v), "设置阈值电压")
            if channels is not None:
                wanted = {int(c) for c in channels}
                present = [c["index"] for c in info.get("channels", [])]
                if not wanted & set(present):
                    raise InstrumentError("至少启用一个当前通道模式下可用的通道", "bad_request")
                for idx in present:
                    lib.dslc_enable_channel(idx, 1 if idx in wanted else 0)
            if trigger is not None:
                t = (trigger or {}).get("type", "none")
                code = TRIGGER_CODE.get(t)
                if code is None:
                    raise InstrumentError(f"不支持的触发类型：{t}", "bad_request")
                ch = int((trigger or {}).get("channel", 0) or 0)
                pos = int(float((trigger or {}).get("position", 10) or 0))
                lib.dslc_set_trigger(0 if code == "X" else 1, ch, ord(code), pos)
            return self.info()

    def device_options(self) -> list:
        """给网页通用渲染的设备专属选项。"""
        info = self._info or (self.info() if self.opened else {})
        opts = []
        if info.get("op_modes"):
            opts.append({
                "key": "op_mode", "label": "运行模式", "type": "select",
                "options": [{"value": m["id"], "label": OP_MODE_LABEL.get(m["id"], m["name"])}
                            for m in info["op_modes"] if m["id"] in (LO_OP_BUFFER, LO_OP_STREAM)],
                "value": info.get("op_mode"),
                "hint": "缓冲模式先存进设备内存再上传，采样率最高；流模式边采边传，时长不受内存限制",
            })
        if info.get("ch_modes"):
            opts.append({
                "key": "ch_mode", "label": "通道模式", "type": "select",
                "options": [{"value": m["id"], "label": m.get("label") or m["name"]} for m in info["ch_modes"]],
                "value": info.get("ch_mode"),
                "hint": "采样率越高可用通道越少",
            })
        if "vth" in info:
            opts.append({"key": "vth", "label": "阈值电压", "type": "number", "value": info["vth"],
                         "unit": "V", "min": 0.0, "max": 5.0, "step": 0.1,
                         "hint": "高于阈值判为 1；3.3 V 逻辑常用 1.6 V，5 V 逻辑 2.5 V"})
        if info.get("samplerates"):
            maxr = info.get("max_samplerate")
            rates = [r for r in info["samplerates"] if not maxr or r <= maxr]
            opts.append({"key": "samplerate", "label": "采样率", "type": "select",
                         "options": [{"value": r, "label": _fmt_rate(r)} for r in rates],
                         "value": info.get("samplerate")})
        depths = self.depth_list(info)
        if depths:
            opts.append({"key": "samples", "label": "采样深度", "type": "select",
                         "options": [{"value": d, "label": _fmt_depth(d)} for d in depths],
                         "value": info.get("limit_samples"),
                         "hint": "缓冲模式受设备内存限制（256 Mbit ÷ 启用通道数）；流模式受电脑内存限制"})
        o = self.options() if self.opened else {}
        sup = set(o.get("supported") or [])
        if "filter" in sup or "filter" in o:
            opts.append({"key": "filter", "label": "毛刺滤波", "type": "select",
                         "options": [{"value": it["id"], "label": FILTER_LABEL.get(it["id"], it["name"])}
                                     for it in (o.get("filter_list") or [{"id": 0, "name": "None"},
                                                                          {"id": 1, "name": "1T"}])],
                         "value": o.get("filter", 0)})
        if "rle" in sup or "rle" in o:
            opts.append({"key": "rle", "label": "RLE 硬件压缩", "type": "bool", "value": bool(o.get("rle")),
                         "hint": "信号变化少时可以在设备内存里存下更长的时间"})
        if "clock_type" in sup or "clock_type" in o:
            opts.append({"key": "clock_type", "label": "时钟", "type": "select",
                         "options": [{"value": 0, "label": "内部时钟"}, {"value": 1, "label": "外部时钟（CLK 输入）"}],
                         "value": 1 if o.get("clock_type") else 0})
        if "clock_edge" in sup or "clock_edge" in o:
            opts.append({"key": "clock_edge", "label": "外部时钟边沿", "type": "select",
                         "options": [{"value": 0, "label": "上升沿采样"}, {"value": 1, "label": "下降沿采样"}],
                         "value": 1 if o.get("clock_edge") else 0})
        if "buffer_option" in sup or "buffer_option" in o:
            opts.append({"key": "buffer_option", "label": "提前停止时", "type": "select",
                         "options": [{"value": it["id"], "label": BUFFER_LABEL.get(it["id"], it["name"])}
                                     for it in (o.get("buffer_list") or [{"id": 0, "name": "Stop"},
                                                                          {"id": 1, "name": "Upload"}])],
                         "value": o.get("buffer_option", 0),
                         "hint": "缓冲模式下中途停止采集时，是丢弃还是把设备里已采到的数据传回来"})
        return opts

    def depth_list(self, info: dict | None = None) -> list:
        """采样深度可选值（与 DSView 的深度下拉框一致的 1-2-5 档）。"""
        info = info or self._info or {}
        n_en = max(1, sum(1 for c in info.get("channels", []) if c.get("enabled", True)))
        stream = info.get("op_mode") == LO_OP_STREAM or info.get("stream")
        if stream:
            top = 16 * 1024 ** 3          # 流模式：受电脑内存限制
        else:
            hw = int(info.get("hw_depth") or 256 * 1024 * 1024)
            top = hw // n_en
        out, k = [], 1024
        while k <= top:
            for m in (1, 2, 5):
                v = m * k
                if v <= top:
                    out.append(v)
            k *= 10
        if top not in out:
            out.append(top)
        return sorted(set(out))

    # -- 新增：选项 / 状态 / 触发 ----------------------------------------
    def options(self) -> dict:
        lib = self._load()
        if not self.opened:
            return {}
        try:
            return self._json(lib.dslc_options)
        except (ValueError, OSError):
            return {}

    def set_options(self, values: dict) -> dict:
        """按名字设置设备选项：filter / rle / clock_type / clock_edge / buffer_option / op_mode / ch_mode / ..."""
        lib = self._load()
        if not self.opened:
            raise InstrumentError("DSLogic 未打开", "offline")
        order = ["op_mode", "ch_mode", "filter", "rle", "clock_type", "clock_edge", "buffer_option",
                 "threshold", "instant"]
        with _LOCK:
            if lib.dslc_is_collecting():
                raise InstrumentError("正在采集，不能修改设置", "busy")
            for k in sorted(values, key=lambda x: order.index(x) if x in order else 99):
                v = values[k]
                if isinstance(v, bool):
                    v = 1 if v else 0
                self._check(lib.dslc_set_option(k.encode(), float(v)), f"设置 {k} ")
            self._info = None
            return self.info()

    def status(self) -> dict:
        """采集状态（不加锁，采集进行中也能调用）。"""
        if _LIB is None:
            return {}
        try:
            return self._json(_LIB.dslc_status)
        except (ValueError, OSError):
            return {}

    def set_trigger(self, spec: dict | None, nch: int = 16, instant: bool = False):
        """按接口约定设置触发（简单 / 高级 / 串行）；instant 或 mode=none 时关闭触发。"""
        lib = self._load()
        spec = normalize_trigger(spec)
        pos = int(spec.get("position", 10))
        mode = spec.get("mode", "none")
        with _LOCK:
            if instant or mode == "none":
                lib.dslc_trigger_setup(0, pos, 1, 0)
                return
            if mode == "simple":
                simple = {int(k): str(v).upper() for k, v in (spec.get("simple") or {}).items()}
                active = {k: v for k, v in simple.items() if v != "X"}
                lib.dslc_trigger_setup(0, pos, 1, 1 if active else 0)
                for ch, code in active.items():
                    self._check(lib.dslc_trigger_probe(ch, ord(code[0]), ord("X")), "设置触发")
                return
            if mode == "advanced":
                adv = spec.get("advanced") or {}
                stages = adv.get("list") or []
                n = max(1, min(int(adv.get("stages", len(stages) or 1)), 16))
                lib.dslc_trigger_setup(1, pos, n, 1)
                for i in range(n):
                    st = stages[i] if i < len(stages) else {}
                    logic = (2 if st.get("contiguous", st.get("contiguous0")) else 0) + \
                        (1 if st.get("logic", "and") == "and" else 0)
                    self._check(lib.dslc_trigger_stage(
                        i, str(st.get("value0", "")).encode(), str(st.get("value1", "")).encode(), logic,
                        1 if st.get("inv0") else 0, 1 if st.get("inv1") else 0,
                        int(st.get("count0", st.get("count", 1)) or 0), 0), "设置触发级")
                return
            if mode == "serial":
                ser = spec.get("serial") or {}

                def pat(d):
                    chars = ["X"] * nch
                    for k, v in (d or {}).items():
                        if 0 <= int(k) < nch:
                            chars[int(k)] = str(v).upper()[0]
                    return "".join(chars)
                bits = max(1, min(int(ser.get("bits", 8)), 16))
                data_ch = int(ser.get("data_channel", 0))
                mask = ["X"] * nch
                if 0 <= data_ch < nch:
                    mask[data_ch] = "0"
                value_pat = serial_value_pattern(ser, bits)
                lib.dslc_trigger_setup(2, pos, 1, 1)
                self._check(lib.dslc_trigger_stage(0, pat(ser.get("start")).encode(), pat(ser.get("stop")).encode(),
                                                   -1, 0, 0, 0, 0), "设置串行触发")
                self._check(lib.dslc_trigger_stage(1, pat(ser.get("clock")).encode(), b"", -1, 0, 0, 1, 0),
                            "设置串行触发")
                self._check(lib.dslc_trigger_stage(2, "".join(mask).encode(), b"", -1, 0, 0, 0, 0), "设置串行触发")
                self._check(lib.dslc_trigger_stage(3, value_pat.encode(), b"", -1, 0, 0, bits - 1, 0),
                            "设置串行触发")
                return
            raise InstrumentError(f"未知触发方式：{mode}", "bad_request")

    def trigger_dump(self) -> dict:
        lib = self._load()
        return self._json(lib.dslc_trigger_dump)

    # -- 采集 -------------------------------------------------------------
    def start_capture(self, max_edges: int = 50_000_000):
        lib = self._load()
        if not self.opened:
            raise InstrumentError("DSLogic 未打开", "offline")
        with _LOCK:
            self._cap_info = self.info()
            lib.dslc_set_max_edges(int(max_edges))
            self._check(lib.dslc_start(), "启动采集")

    def wait(self, timeout_ms: int = 200) -> bool:
        """等待采集结束（不加锁，便于另一个线程调用 stop）。"""
        lib = self._load()
        return bool(lib.dslc_wait(int(timeout_ms)))

    def collect(self, timed_out: bool = False) -> dict:
        lib = self._load()
        info = getattr(self, "_cap_info", None) or self.info()
        with _LOCK:
            res = self._json(lib.dslc_result)
            msg = res.get("message") or ""
            if res.get("end_reason") in (2, 3) and res.get("samples", 0) == 0:
                raise InstrumentError(f"采集失败：{msg or self._err() or '设备错误'}", "device_error")
            chans = {}
            for ch in res.get("channels", []):
                idx = ch["index"]
                n = int(lib.dslc_edge_count(idx))
                arr = (ctypes.c_uint64 * max(n, 1))()
                got = int(lib.dslc_copy_edges(idx, arr, n)) if n else 0
                chans[idx] = {"init": int(ch["init"]), "edges": list(arr[:got])}
        trig = res.get("trigger_pos", -1)
        return {
            "samplerate": info.get("samplerate"),
            "samples": int(res.get("samples", 0)),
            "trigger_pos": trig if trig is not None and trig >= 0 else None,
            "channels": chans,
            "overflow": bool(res.get("overflow")),
            "hw_overflow": bool(res.get("hw_overflow")),
            "data_error": int(res.get("data_error", 0)),
            "timed_out": timed_out,
            "message": msg,
            "device": info.get("name", self.device_name),
            "demo": self.is_demo,
        }

    def capture(self, timeout_s: float = 30.0, max_edges: int = 50_000_000, cancel=None) -> dict:
        """同步采集；cancel 为 threading.Event 时可被另一线程中止（中止后保留已采数据）。"""
        self.start_capture(max_edges)
        t0 = time.monotonic()
        done = False
        while time.monotonic() - t0 < timeout_s:
            done = self.wait(200)
            if done or (cancel is not None and cancel.is_set()):
                break
        if not done:
            self.stop()
            self.wait(2000)
            res = self.collect(timed_out=not (cancel is not None and cancel.is_set()))
            if res["samples"] == 0 and not (cancel is not None and cancel.is_set()):
                raise InstrumentError(f"采集超时（{timeout_s:g} s 内没有数据；触发条件未满足？）", "timeout")
            return res
        return self.collect()

    def stop(self):
        """中止采集（不加锁：采集线程持锁时也能立即生效）。"""
        if _LIB is not None:
            _LIB.dslc_stop()

    # -- 测试 -------------------------------------------------------------
    def test_convert(self, channels: list, limit: int, data: bytes) -> dict:
        """把一段 LA_CROSS_DATA 交给 C 代码转换（不需要设备），用于单元测试。"""
        lib = self._load()
        with _LOCK:
            arr = (ctypes.c_int * len(channels))(*channels)
            self._check(lib.dslc_test_feed(arr, len(channels), int(limit), data, len(data)), "转换")
            res = self._json(lib.dslc_result)
            out = {}
            for ch in res["channels"]:
                idx = ch["index"]
                n = int(lib.dslc_edge_count(idx))
                buf = (ctypes.c_uint64 * max(n, 1))()
                got = int(lib.dslc_copy_edges(idx, buf, n)) if n else 0
                out[idx] = {"init": ch["init"], "edges": list(buf[:got])}
            return {"samples": res["samples"], "channels": out}


_DEFAULT: DSLogicNative | None = None


def default() -> DSLogicNative:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = DSLogicNative()
    return _DEFAULT
