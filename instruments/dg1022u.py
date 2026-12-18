"""普源 RIGOL DG1022U 双通道函数/任意波形发生器驱动。

DG1022U 只有 USB Device（USBTMC）接口，没有 LAN。命令依据 DG1000 系列编程手册：
CH1 用基本命令（FREQ / VOLT / FUNC …），CH2 在命令后加 ":CH2"（FREQ:CH2 …）。
扫频与脉冲串只有 CH1 支持。

已知注意事项（DG1000 系列社区经验）：
- 连续命令之间需要约 50~100 ms 间隔，否则仪器会丢命令，这里默认 100 ms；
- 部分固件的查询应答带 "CH2:" 前缀，解析时统一去掉；
- 远程控制时面板被锁定，按面板上的 "Local"（Burst 键）可以恢复面板操作。

⚠ 本驱动按手册编写，尚未连接实机验证；首次接入后请用调试中心的 SCPI 终端核对应答格式。
"""

from __future__ import annotations

import math
import time

from .base import Instrument, InstrumentError, parse_number
from .bench import BENCH
from .simscpi import SimScpiTransport

FUNCS = {"SIN": "正弦", "SQU": "方波", "RAMP": "锯齿/三角", "PULS": "脉冲",
         "NOIS": "噪声", "DC": "直流", "USER": "任意波"}
FUNC_LONG = {"SIN": "SINusoid", "SQU": "SQUare", "RAMP": "RAMP", "PULS": "PULSe",
             "NOIS": "NOISe", "DC": "DC", "USER": "USER"}
LIMITS = {
    1: {"freq_max": {"SIN": 25e6, "SQU": 5e6, "RAMP": 1e6, "PULS": 5e6, "USER": 5e6},
        "amp_max_hiz": 20.0},
    2: {"freq_max": {"SIN": 10e6, "SQU": 5e6, "RAMP": 1e6, "PULS": 5e6, "USER": 5e6},
        "amp_max_hiz": 6.0},
}
FREQ_MIN = 1e-6
AMP_MIN = 0.002

# 任意波（依据 DG1022 实测开源项目 baldengineer/rigol-awg-python-importer：
#   DATA:DAC VOLATILE,<0~16383 的十进制整数，逗号分隔>  → FUNC USER → FUNC:USER VOLATILE；
#   DATA:COPY <名称> 存入 10 个用户存储槽（A–J）；CH1 最多 4096 点，CH2 最多 1024 点。
#   旧版固件 CH2 能否使用任意波未经证实。）
ARB_MAX_POINTS = {1: 4096, 2: 1024}
ARB_MIN_POINTS = 8
DAC_MAX = 16383
ARB_SLOTS = list("ABCDEFGHIJ")


def _sfx(ch: int) -> str:
    return "" if ch == 1 else ":CH2"


def _strip(reply: str) -> str:
    """去掉 "CH2:" / "CH1:" 前缀与引号。"""
    r = (reply or "").strip().strip('"')
    if r.upper().startswith(("CH1:", "CH2:")):
        r = r[4:]
    return r.strip()


def _func_code(reply: str) -> str:
    r = _strip(reply).upper()
    for code in FUNCS:
        if r.startswith(code):
            return code
    return r[:4]


class DG1022U(Instrument):
    kind = "awg"
    vendor = "RIGOL 普源"
    model = "DG1022U"
    title = "信号源"
    vids = ("1ab1", "0400")
    conn_types = ("usb", "sim")
    write_delay = 0.1
    read_delay = 0.1       # 写完立即读会超时（实测 0 ms 失败、≥50 ms 正常），留一倍余量
    idn_hint = "DG1022"
    timeout = 2.0

    def __init__(self, dev_id="awg", conn=None, on_event=None):
        super().__init__(dev_id, conn, on_event)
        self.settings: dict = {}
        self.arb: dict = {1: None, 2: None}     # 最近一次下载的任意波（预览用）

    def default_conn(self) -> dict:
        return {"type": "usb", "host": "", "port": 0, "usb_path": "", "autoconnect": True}

    def _make_sim(self):
        return SimDG()

    def release_commands(self) -> list:
        return ["SYST:LOC"]     # 返回面板控制

    def _open_transport(self):
        t = super()._open_transport()
        if self.conn.get("type") == "sim":
            BENCH.awg_present = True
        return t

    def _close_locked(self):
        if self.conn.get("type") == "sim":
            BENCH.awg_present = False
        super()._close_locked()

    def _after_connect(self):
        self._read_locked()

    # -- 读取 -------------------------------------------------------------
    def _qnum(self, cmd: str, default=None):
        v = parse_number(_strip(self._query_locked(cmd)))
        return default if v is None else v

    def _read_channel_locked(self, ch: int) -> dict:
        s = _sfx(ch)
        func = _func_code(self._query_locked(f"FUNC{s}?"))
        d = {
            "func": func,
            "freq": self._qnum(f"FREQ{s}?", 1000.0),
            "amp": self._qnum(f"VOLT{s}?", 1.0),
            "offset": self._qnum(f"VOLT:OFFS{s}?", 0.0),
            "unit": _strip(self._query_locked(f"VOLT:UNIT{s}?")).upper() or "VPP",
            "phase": self._qnum(f"PHAS{s}?", 0.0),
            "output": _strip(self._query_locked(f"OUTP{s}?")).upper() in ("ON", "1"),
            "load": "50" if _strip(self._query_locked(f"OUTP:LOAD{s}?")).upper().startswith("50") else "INF",
            "duty": None,
            "symmetry": None,
        }
        if func == "SQU":
            d["duty"] = self._qnum(f"FUNC:SQU:DCYC{s}?", 50.0)
        elif func == "PULS":
            d["duty"] = self._qnum(f"PULS:DCYC{s}?", 50.0)
        elif func == "RAMP":
            d["symmetry"] = self._qnum(f"FUNC:RAMP:SYMM{s}?", 50.0)
        return d

    def _read_locked(self) -> dict:
        s = {"channels": {1: self._read_channel_locked(1), 2: self._read_channel_locked(2)}}
        sweep_on = _strip(self._query_locked("SWE:STAT?")).upper() in ("ON", "1")
        s["sweep"] = {
            "on": sweep_on,
            "start": self._qnum("FREQ:STAR?", 100.0),
            "stop": self._qnum("FREQ:STOP?", 1e3),
            "time": self._qnum("SWE:TIME?", 1.0),
            "spacing": "LOG" if _strip(self._query_locked("SWE:SPAC?")).upper().startswith("LOG") else "LIN",
        }
        s["burst"] = {
            "on": _strip(self._query_locked("BURS:STAT?")).upper() in ("ON", "1"),
            "ncycles": int(self._qnum("BURS:NCYC?", 1)),
            "period": self._qnum("BURS:INT:PER?", 0.01),
        }
        self.settings = s
        return s

    def read_settings(self) -> dict:
        with self.lock:
            self._require()
            s = self._read_locked()
        self.emit("awg_settings", s)
        return s

    # -- 设置 -------------------------------------------------------------
    def _check(self, ch: int, d: dict, cur: dict):
        func = d.get("func", cur.get("func", "SIN"))
        if func not in FUNCS:
            raise InstrumentError(f"不支持的波形：{func}", "bad_request")
        lim = LIMITS[ch]
        if "freq" in d:
            f = float(d["freq"])
            fmax = lim["freq_max"].get(func)
            if not (FREQ_MIN <= f) or (fmax and f > fmax):
                raise InstrumentError(f"CH{ch} {FUNCS[func]}频率范围 1 µHz ~ {fmax / 1e6:g} MHz", "bad_request")
        if "amp" in d:
            a = float(d["amp"])
            load50 = (d.get("load") or cur.get("load")) == "50"
            amax = lim["amp_max_hiz"] / (2 if load50 else 1)
            if not (AMP_MIN <= a <= amax):
                raise InstrumentError(f"CH{ch} 幅度范围 {AMP_MIN * 1000:g} mVpp ~ {amax:g} Vpp"
                                      f"（{'50 Ω' if load50 else '高阻'}负载）", "bad_request")
        for key, lo, hi, name in (("duty", 20, 80, "占空比"), ("symmetry", 0, 100, "对称度"),
                                  ("phase", -360, 360, "相位"), ("offset", -10, 10, "偏移")):
            if key in d and d[key] is not None:
                v = float(d[key])
                if not math.isfinite(v) or not lo <= v <= hi:
                    raise InstrumentError(f"{name}范围 {lo} ~ {hi}", "bad_request")

    def set_channel(self, ch: int, d: dict) -> dict:
        if ch not in (1, 2):
            raise InstrumentError("通道只能是 1 或 2", "bad_request")
        cur = (self.settings.get("channels") or {}).get(ch, {})
        try:
            self._check(ch, d, cur)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("参数必须是数字", "bad_request") from exc
        s = _sfx(ch)
        cmds = []
        if "func" in d:
            cmds.append(f"FUNC{s} {FUNC_LONG[d['func']].upper()}")
        if "load" in d:
            cmds.append(f"OUTP:LOAD{s} {'50' if str(d['load']) == '50' else 'INF'}")
        if "freq" in d:
            cmds.append(f"FREQ{s} {float(d['freq']):.6f}")
        if "amp" in d:
            cmds.append(f"VOLT{s} {float(d['amp']):.4f}")
        if "offset" in d:
            cmds.append(f"VOLT:OFFS{s} {float(d['offset']):.4f}")
        if "phase" in d:
            cmds.append(f"PHAS{s} {float(d['phase']):.2f}")
        func = d.get("func", cur.get("func"))
        if d.get("duty") is not None:
            cmds.append(f"{'PULS:DCYC' if func == 'PULS' else 'FUNC:SQU:DCYC'}{s} {float(d['duty']):.2f}")
        if d.get("symmetry") is not None:
            cmds.append(f"FUNC:RAMP:SYMM{s} {float(d['symmetry']):.2f}")
        if "output" in d:
            cmds.append(f"OUTP{s} {'ON' if d['output'] else 'OFF'}")
        if not cmds:
            raise InstrumentError("没有要修改的参数", "bad_request")
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)
            self.settings.setdefault("channels", {})[ch] = self._read_channel_locked(ch)
            st = self.settings
        self.emit("awg_settings", st)
        return st

    def set_freq_fast(self, ch: int, freq: float):
        """联合测量用：只改频率、不回读整页设置。"""
        with self.lock:
            self._require()
            self._write_locked(f"FREQ{_sfx(ch)} {float(freq):.6f}", log=True)
            if self.settings.get("channels", {}).get(ch):
                self.settings["channels"][ch]["freq"] = float(freq)

    def set_param_fast(self, ch: int, key: str, value: float):
        cmd = {"freq": "FREQ", "amp": "VOLT", "offset": "VOLT:OFFS", "phase": "PHAS",
               "duty": "FUNC:SQU:DCYC"}.get(key)
        if not cmd:
            raise InstrumentError(f"不能扫描参数 {key}", "bad_request")
        cur = (self.settings.get("channels") or {}).get(ch, {})
        self._check(ch, {key: value}, cur)
        with self.lock:
            self._require()
            self._write_locked(f"{cmd}{_sfx(ch)} {float(value):.6f}", log=True)
            if cur:
                cur[key] = float(value)

    def set_sweep(self, d: dict) -> dict:
        cmds = []
        try:
            if "spacing" in d:
                cmds.append(f"SWE:SPAC {'LOG' if d['spacing'] == 'LOG' else 'LIN'}")
            if "start" in d:
                cmds.append(f"FREQ:STAR {float(d['start']):.6f}")
            if "stop" in d:
                cmds.append(f"FREQ:STOP {float(d['stop']):.6f}")
            if "time" in d:
                t = float(d["time"])
                if not 0.001 <= t <= 500:
                    raise InstrumentError("扫频时间范围 1 ms ~ 500 s", "bad_request")
                cmds.append(f"SWE:TIME {t:.4f}")
            if "on" in d:
                cmds.append(f"SWE:STAT {'ON' if d['on'] else 'OFF'}")
        except (TypeError, ValueError) as exc:
            raise InstrumentError("参数必须是数字", "bad_request") from exc
        return self._run_and_read(cmds)

    def set_burst(self, d: dict) -> dict:
        cmds = []
        try:
            if "ncycles" in d:
                n = int(d["ncycles"])
                if not 1 <= n <= 50000:
                    raise InstrumentError("周期数范围 1 ~ 50000", "bad_request")
                cmds.append(f"BURS:NCYC {n}")
            if "period" in d:
                cmds.append(f"BURS:INT:PER {float(d['period']):.6f}")
            if "on" in d:
                if d["on"]:
                    cmds += ["BURS:MODE TRIG", "TRIG:SOUR IMM"]
                cmds.append(f"BURS:STAT {'ON' if d['on'] else 'OFF'}")
        except (TypeError, ValueError) as exc:
            raise InstrumentError("参数必须是数字", "bad_request") from exc
        return self._run_and_read(cmds)

    # -- 任意波 -----------------------------------------------------------
    def _settle(self, seconds: float):
        """DG1022 收到大量数据后需要时间处理；模拟器不等。"""
        if self.conn.get("type") != "sim":
            time.sleep(seconds)

    def upload_arb(self, ch: int, samples: list, points: int | None = None, freq=None, amp=None,
                   offset=None, slot: str | None = None, output: bool | None = None) -> dict:
        from . import arbwave
        if ch not in (1, 2):
            raise InstrumentError("通道只能是 1 或 2", "bad_request")
        try:
            samples = [float(v) for v in samples]
        except (TypeError, ValueError) as exc:
            raise InstrumentError("波形数据必须是数字", "bad_request") from exc
        if len(samples) < 2:
            raise InstrumentError("波形至少需要 2 个点", "bad_request")
        if any(v != v or v in (float("inf"), float("-inf")) for v in samples):
            raise InstrumentError("波形数据里有无效数值", "bad_request")
        max_pts = ARB_MAX_POINTS[ch]
        n = int(points) if points else min(len(samples), max_pts)
        if not ARB_MIN_POINTS <= n <= max_pts:
            raise InstrumentError(f"CH{ch} 任意波点数范围 {ARB_MIN_POINTS} ~ {max_pts}", "bad_request")
        if slot not in (None, "", *ARB_SLOTS):
            raise InstrumentError("存储槽只能是 A ~ J", "bad_request")
        cur = (self.settings.get("channels") or {}).get(ch, {})
        chk = {"func": "USER"}
        if freq is not None:
            chk["freq"] = freq
        if amp is not None:
            chk["amp"] = amp
        if offset is not None:
            chk["offset"] = offset
        try:
            self._check(ch, chk, cur)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("频率 / 幅度 / 偏置必须是数字", "bad_request") from exc
        data = arbwave.resample(samples, n)
        codes = arbwave.to_dac(data, DAC_MAX)
        s = _sfx(ch)
        was_on = bool(cur.get("output"))
        cmds = [f"OUTP{s} OFF", f"FUNC{s} USER"]
        if freq is not None:
            cmds.append(f"FREQ{s} {float(freq):.6f}")
        if amp is not None:
            cmds.append(f"VOLT{s} {float(amp):.4f}")
        if offset is not None:
            cmds.append(f"VOLT:OFFS{s} {float(offset):.4f}")
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)
            self._write_locked("DATA:DAC VOLATILE," + ",".join(str(c) for c in codes), log=True)
            self._settle(2.0)
            name = "VOLATILE"
            if slot:
                if slot in self._catalog_locked()[0]:
                    self._write_locked(f"DATA:DEL {slot}", log=True)
                    self._settle(0.5)
                self._write_locked(f"DATA:COPY {slot}", log=True)
                self._settle(2.0)
                name = slot
            self._write_locked(f"FUNC:USER{s} {name}", log=True)
            self._settle(0.5)
            if output or (output is None and was_on):
                self._write_locked(f"OUTP{s} ON", log=True)
            self.settings.setdefault("channels", {})[ch] = self._read_channel_locked(ch)
            st = self.settings
        self.arb[ch] = {"name": name, "points": n, "preview": arbwave.preview(data), "uploaded_at": time.time()}
        self.emit("awg_settings", st)
        return {"settings": st, "arb": self.arb[ch]}

    def _catalog_locked(self) -> tuple[list, int | None]:
        raw = self._query_locked("DATA:NVOL:CAT?", log=True)
        names = [x.strip().strip('"') for x in (raw or "").split(",") if x.strip().strip('"')]
        free = parse_number(self._query_locked("DATA:NVOL:FREE?", log=True))
        return names, (int(free) if free is not None else None)

    def arb_catalog(self) -> dict:
        with self.lock:
            self._require()
            names, free = self._catalog_locked()
        return {"names": names, "free": free, "slots": ARB_SLOTS}

    def select_arb(self, ch: int, name: str) -> dict:
        if name not in ("VOLATILE", *ARB_SLOTS):
            raise InstrumentError("任意波名称只能是 VOLATILE 或 A ~ J", "bad_request")
        return self._run_and_read([f"FUNC{_sfx(ch)} USER", f"FUNC:USER{_sfx(ch)} {name}"])

    def delete_arb(self, name: str) -> dict:
        if name not in ARB_SLOTS:
            raise InstrumentError("只能删除存储槽 A ~ J", "bad_request")
        with self.lock:
            self._require()
            self._write_locked(f"DATA:DEL {name}", log=True)
            self._settle(0.5)
        return self.arb_catalog()

    def action(self, name: str) -> dict:
        cmds = {"align": ["PHAS:ALIGN"], "trigger": ["*TRG"],
                "all_off": ["OUTP OFF", "OUTP:CH2 OFF"], "local": ["SYST:LOC"]}.get(name)
        if not cmds:
            raise InstrumentError(f"未知操作：{name}", "bad_request")
        return self._run_and_read(cmds)

    def _run_and_read(self, cmds: list) -> dict:
        if not cmds:
            raise InstrumentError("没有要修改的参数", "bad_request")
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)
            time.sleep(0.05)
            st = self._read_locked()
        self.emit("awg_settings", st)
        return st


# ---------------------------------------------------------------------------
# 模拟器
# ---------------------------------------------------------------------------
class SimDG(SimScpiTransport):
    idn = "RIGOL TECHNOLOGIES,DG1022U,SIM0000000001,00.03.00.09.00.02.08"

    def reset(self):
        s = self.store
        s.clear()
        for sfx in ("", ":CH2"):
            s[f"FUNC{sfx}"] = "SIN"
            s[f"FREQ{sfx}"] = "1.000000e+03"
            s[f"VOLT{sfx}"] = "5.000000e+00" if not sfx else "1.000000e+00"
            s[f"VOLT:OFFS{sfx}"] = "0.000000e+00"
            s[f"VOLT:UNIT{sfx}"] = "VPP"
            s[f"PHAS{sfx}"] = "0.000000e+00"
            s[f"OUTP{sfx}"] = "OFF"
            s[f"OUTP:LOAD{sfx}"] = "INFINITY"
            s[f"FUNC:SQU:DCYC{sfx}"] = "5.000000e+01"
            s[f"PULS:DCYC{sfx}"] = "5.000000e+01"
            s[f"FUNC:RAMP:SYMM{sfx}"] = "5.000000e+01"
        s["SWE:STAT"] = "OFF"
        s["FREQ:STAR"] = "1.000000e+02"
        s["FREQ:STOP"] = "1.000000e+03"
        s["SWE:TIME"] = "1.000000e+00"
        s["SWE:SPAC"] = "LIN"
        s["BURS:STAT"] = "OFF"
        s["BURS:NCYC"] = "1"
        s["BURS:INT:PER"] = "1.000000e-02"
        s["BURS:MODE"] = "TRIG"
        s["TRIG:SOUR"] = "IMM"
        self.volatile, self.slots = [], {}
        self._sync_bench()

    def normalize_value(self, key, value):
        v = value.strip()
        if key.startswith("FUNC") and ":" not in key.replace(":CH2", ""):
            u = v.upper()
            for code in FUNCS:
                if u.startswith(code):
                    return code
            return u
        if key.startswith(("OUTP", "SWE:STAT", "BURS:STAT")) and "LOAD" not in key:
            return "ON" if v.upper() in ("ON", "1") else "OFF"
        if "LOAD" in key:
            return "50" if v.startswith("50") else "INFINITY"
        n = parse_number(v)
        return f"{n:.6e}" if n is not None and not key.startswith(("SWE:SPAC", "BURS:MODE", "TRIG:SOUR", "VOLT:UNIT")) else v.upper()

    def handle(self, key, arg, is_query):
        if key in ("PHAS:ALIG", "SYST:LOC") or key == "*TRG":
            return None
        # 任意波：易失存储 + 10 个用户存储槽
        if key == "DATA:DAC" and not is_query:
            parts = (arg or "").split(",")
            if not parts or parts[0].strip().upper() != "VOLATILE":
                return None
            try:
                codes = [int(p) for p in parts[1:]]
            except ValueError:
                return None
            if 2 <= len(codes) <= 4096 and all(0 <= c <= 16383 for c in codes):
                self.volatile = codes
                self._sync_bench()
            return None
        if key == "DATA:COPY" and not is_query and arg:
            if len(self.slots) < 10 or arg.strip() in self.slots:
                self.slots[arg.strip()] = list(self.volatile)
            return None
        if key == "DATA:DEL" and not is_query and arg:
            self.slots.pop(arg.strip(), None)
            return None
        if key == "DATA:NVOL:CAT" and is_query:
            return ",".join(f'"{k}"' for k in sorted(self.slots))
        if key == "DATA:NVOL:FREE" and is_query:
            return str(10 - len(self.slots))
        if key == "DATA:ATTR:POIN" and is_query:
            name = (arg or "VOLATILE").strip()
            return str(len(self.volatile if name.upper() == "VOLATILE" else self.slots.get(name, [])))
        if key in ("FUNC:USER", "FUNC:USER:CH2") and not is_query and arg:
            self.store[key] = arg.strip().upper()
            self._sync_bench()
            return None
        if key in ("FUNC:USER", "FUNC:USER:CH2") and is_query:
            return self.store.get(key, "VOLATILE")
        if is_query and key.startswith("FUNC:CH2"):
            return "CH2:" + self.store["FUNC:CH2"]
        if not is_query and arg is not None:
            self.store[key] = self.normalize_value(key, arg)
            self._sync_bench()
            return None
        return NotImplemented

    def _arb_for(self, sfx: str):
        name = self.store.get(f"FUNC:USER{sfx}", "VOLATILE")
        codes = self.volatile if name == "VOLATILE" else self.slots.get(name)
        if not codes:
            return None
        return [c / 16383 * 2 - 1 for c in codes]

    def _sync_bench(self):
        s = self.store
        if not hasattr(self, "volatile"):
            self.volatile, self.slots = [], {}
        for ch, sfx in ((1, ""), (2, ":CH2")):
            func = s[f"FUNC{sfx}"]
            BENCH.set_awg(ch,
                          func=func,
                          freq=parse_number(s[f"FREQ{sfx}"]) or 1000.0,
                          amp=parse_number(s[f"VOLT{sfx}"]) or 0.0,
                          offset=parse_number(s[f"VOLT:OFFS{sfx}"]) or 0.0,
                          phase=parse_number(s[f"PHAS{sfx}"]) or 0.0,
                          duty=parse_number(s[f"{'PULS:DCYC' if func == 'PULS' else 'FUNC:SQU:DCYC'}{sfx}"]) or 50.0,
                          symmetry=parse_number(s[f"FUNC:RAMP:SYMM{sfx}"]) or 50.0,
                          output=s[f"OUTP{sfx}"] == "ON",
                          arb=self._arb_for(sfx) if func == "USER" else None)
