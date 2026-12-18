"""鼎阳 SIGLENT SDS800X HD 系列示波器（SDS824X HD：4 通道 200 MHz 12-bit）驱动。

命令依据《SDS Series Programming Guide》EN11F（该版本新增 SDS800X HD 支持，固件 1.1.3.1 起）。
- LAN：原始 SCPI 套接字，端口 5025（示波器 Utility → I/O → LAN 设置 IP）
- USB：USBTMC（后面板 USB Device 口，VID 0xF4EC）
- 串口：RS-232 / USB 转串口，SCPI 以 "\n" 结尾（低速，实时波形建议用 1k 点）
- 仪器自带网页：http://<IP>/welcome.php（网页控制与截屏）

波形换算（手册 :WAVeform:DATA 一节）：
    电压 = code × (vdiv / code_per_div) − voffset        （vdiv/voffset 已乘探头衰减）
    时间 = delay − tdiv × 10 / 2 + index × interval
12-bit 机型须先 :WAVeform:WIDTh WORD，数据为小端 16 位有符号数（左对齐）。

⚠ 实机验证（SDS824X HD，固件 4.8.12.1.1.6.5）：示波器运行中读取 :WAVeform:DATA? 会让固件卡死——
屏幕出现“Remote”，触发状态永远停在 Arm，*CLS、:SYSTem:REMote OFF、STOP/RUN 都无法恢复，只能断电重启。
先 :TRIGger:STOP 再读、读完 :TRIGger:RUN 则完全正常。因此本驱动所有读取波形数据（以及截图）的操作
都通过 _stopped_locked() 先停止采集。
"""

from __future__ import annotations

import contextlib
import math
import random
import struct
import time

from . import waveform as wf
from .base import Instrument, InstrumentError, parse_number
from .bench import BENCH
from .simscpi import SimScpiTransport, block, fmt_nr3

N_CH = 4
GRID_X = 10
GRID_Y = 8

COUPLINGS = ["DC", "AC", "GND"]
BWLIMITS = ["FULL", "20M"]
TRIG_MODES = ["AUTO", "NORMal", "SINGle"]
TRIG_SLOPES = ["RISing", "FALLing", "ALTernate"]
TRIG_COUPLINGS = ["DC", "AC", "LFREJect", "HFREJect"]
TRIG_SOURCES = ["C1", "C2", "C3", "C4", "EX", "EX5", "LINE"]
MDEPTHS = ["10k", "100k", "1M", "10M", "25M", "50M", "100M"]
ACQ_TYPES = ["NORMal", "PEAK", "AVERage", "ERES"]
AVG_TIMES = [4, 16, 32, 64, 128, 256, 512, 1024]

# 1-2-5 档位
TDIV_STEPS = [m * 10.0 ** e for e in range(-9, 3) for m in (1, 2, 5)]
VDIV_STEPS = [m * 10.0 ** e for e in range(-4, 2) for m in (1, 2, 5)]
TDIV_ENUM = [200e-12, 500e-12, 1e-9, 2e-9, 5e-9, 10e-9, 20e-9, 50e-9, 100e-9, 200e-9, 500e-9,
             1e-6, 2e-6, 5e-6, 10e-6, 20e-6, 50e-6, 100e-6, 200e-6, 500e-6,
             1e-3, 2e-3, 5e-3, 10e-3, 20e-3, 50e-3, 100e-3, 200e-3, 500e-3,
             1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]

CH_COLORS = {1: "#f2c522", 2: "#e85aa8", 3: "#36b6e8", 4: "#3fbf60"}   # 与面板通道颜色一致
SIM_MAXPOINT = 5_000_000      # 模拟器的 :WAVeform:MAXPoint?（与实机 SDS824X HD 相同）


def _onoff(reply: str) -> bool:
    return str(reply).strip().upper() in ("ON", "1")


def _match(value: str, options: list) -> str:
    v = str(value).strip().upper()
    for o in options:
        if o.upper() == v or o.upper().startswith(v[:3]) and v.startswith(o.upper()[:3]):
            return o
    return value.strip()


def nearest_step(value: float, steps: list) -> float:
    return min(steps, key=lambda s: abs(math.log(s / value))) if value > 0 else steps[0]


# ---------------------------------------------------------------------------
# 波形描述块
# ---------------------------------------------------------------------------
def parse_preamble(buf: bytes) -> dict:
    if len(buf) < 346:
        raise InstrumentError(f"波形描述块长度不足（{len(buf)} 字节）", "bad_reply")
    if not buf.startswith(b"WAVEDESC"):
        raise InstrumentError("波形描述块格式无效（缺少 WAVEDESC）", "bad_reply")

    def i32(o): return struct.unpack_from("<i", buf, o)[0]
    def i16(o): return struct.unpack_from("<h", buf, o)[0]
    def f32(o): return struct.unpack_from("<f", buf, o)[0]
    def f64(o): return struct.unpack_from("<d", buf, o)[0]

    probe = f32(0x148) or 1.0
    tdiv_index = i16(0x144)
    return {
        "comm_type": i16(0x20),            # 0 BYTE, 1 WORD
        "data_bytes": i32(0x3C),
        "points": i32(0x74),
        "first_point": i32(0x84),
        "sparsing": max(1, i32(0x88)),
        "vdiv": f32(0x9C) * probe,
        "voffset": f32(0xA0) * probe,
        "code_per_div": f32(0xA4),
        "adc_bit": i16(0xAC),
        "interval": f32(0xB0),
        "delay": f64(0xB4),
        "tdiv_index": tdiv_index,
        "tdiv": TDIV_ENUM[tdiv_index] if 0 <= tdiv_index < len(TDIV_ENUM) else None,
        "coupling": {0: "DC", 1: "AC", 2: "GND"}.get(i16(0x146), "?"),
        "probe": probe,
        "bwlimit": {0: "FULL", 1: "20M", 2: "200M"}.get(i16(0x14E), "?"),
        "source": i16(0x158) + 1,
    }


def build_preamble(*, word: bool, points: int, first: int, sparsing: int, vdiv: float,
                   voffset: float, code_per_div: float, interval: float, delay: float,
                   tdiv: float, probe: float, coupling: int, bw: int, source: int) -> bytes:
    """按手册表 1 构造 346 字节描述块（模拟器用）。"""
    b = bytearray(346)
    b[0:8] = b"WAVEDESC"
    b[16:23] = b"WAVEACE"
    struct.pack_into("<h", b, 0x20, 1 if word else 0)
    struct.pack_into("<i", b, 0x24, 346)
    struct.pack_into("<i", b, 0x3C, points * (2 if word else 1))
    b[76:87] = b"Siglent SDS"
    struct.pack_into("<i", b, 0x74, points)
    struct.pack_into("<i", b, 0x84, first)
    struct.pack_into("<i", b, 0x88, sparsing)
    struct.pack_into("<f", b, 0x9C, vdiv / probe)
    struct.pack_into("<f", b, 0xA0, voffset / probe)
    struct.pack_into("<f", b, 0xA4, code_per_div)
    struct.pack_into("<h", b, 0xAC, 12)
    struct.pack_into("<h", b, 0xAE, 1)
    struct.pack_into("<f", b, 0xB0, interval)
    struct.pack_into("<d", b, 0xB4, delay)
    idx = min(range(len(TDIV_ENUM)), key=lambda i: abs(math.log(TDIV_ENUM[i] / tdiv)))
    struct.pack_into("<h", b, 0x144, idx)
    struct.pack_into("<h", b, 0x146, coupling)
    struct.pack_into("<f", b, 0x148, probe)
    struct.pack_into("<h", b, 0x14E, bw)
    struct.pack_into("<h", b, 0x158, source - 1)
    return bytes(b)


def decode_samples(pre: dict, data: bytes) -> list:
    word = pre["comm_type"] == 1 or (pre["adc_bit"] > 8 and len(data) >= 2 * pre["points"] > 0)
    if word:
        n = len(data) // 2
        codes = struct.unpack(f"<{n}h", data[:n * 2])
    else:
        codes = struct.unpack(f"{len(data)}b", data)
    k = pre["vdiv"] / pre["code_per_div"] if pre["code_per_div"] else 0.0
    off = pre["voffset"]
    return [c * k - off for c in codes]


# ---------------------------------------------------------------------------
# 驱动
# ---------------------------------------------------------------------------
class SDS800XHD(Instrument):
    kind = "scope"
    vendor = "SIGLENT 鼎阳"
    model = "SDS824X HD"
    title = "示波器"
    vids = ("f4ec", "f4ed")
    default_port = 5025
    idn_hint = "SDS"
    timeout = 4.0
    conn_types = ("lan", "usb", "serial", "sim")

    def __init__(self, dev_id="scope", conn=None, on_event=None):
        super().__init__(dev_id, conn, on_event)
        self.settings: dict = {}
        self.trigger_status = ""
        self._last_full_poll = 0.0
        self._point_span_mode = False   # :WAVeform:POINt 解释为跨度（回退用）
        self._wav_cfg = None            # 上次发送的 :WAVeform 传输参数
        self._hw_items_on: set = set()

    def default_conn(self) -> dict:
        return {"type": "lan", "host": "192.168.6.167", "port": 5025, "usb_path": "",
                "serial_path": "", "baud": 115200, "autoconnect": True}

    def _make_sim(self):
        return SimSDS()

    def release_commands(self) -> list:
        # 解除远程锁定，屏幕上的 Remote 提示消失，面板与触摸屏恢复可用
        return [":SYSTem:REMote OFF"]

    def web_url(self) -> str | None:
        if self.conn.get("type") == "lan" and self.conn.get("host"):
            return f"http://{self.conn['host']}/welcome.php"
        return None

    def status_extra(self) -> dict:
        return {"trigger_status": self.trigger_status, "web_url": self.web_url(),
                "channels": N_CH}

    def _after_connect(self):
        self._hw_items_on.clear()
        self._wav_cfg = None
        self._read_settings_locked()

    # -- 设置 -------------------------------------------------------------
    def _q(self, cmd: str) -> str:
        return self._query_locked(cmd)

    def _qf(self, cmd: str, default=None):
        v = parse_number(self._q(cmd))
        return default if v is None else v

    def _read_settings_locked(self) -> dict:
        chans = {}
        for n in range(1, N_CH + 1):
            p = f":CHANnel{n}"
            chans[n] = {
                "on": _onoff(self._q(f"{p}:SWITch?")),
                "scale": self._qf(f"{p}:SCALe?", 1.0),
                "offset": self._qf(f"{p}:OFFSet?", 0.0),
                "coupling": _match(self._q(f"{p}:COUPling?"), COUPLINGS),
                "probe": self._qf(f"{p}:PROBe?", 1.0),
                "bwlimit": _match(self._q(f"{p}:BWLimit?"), BWLIMITS + ["200M"]),
                "invert": _onoff(self._q(f"{p}:INVert?")),
                "color": CH_COLORS[n],
            }
        acq_type = self._q(":ACQuire:TYPE?")
        s = {
            "channels": chans,
            "timebase": {"scale": self._qf(":TIMebase:SCALe?", 1e-3),
                         "delay": self._qf(":TIMebase:DELay?", 0.0)},
            "trigger": {
                "mode": _match(self._q(":TRIGger:MODE?"), TRIG_MODES + ["FTRIG"]),
                "type": self._q(":TRIGger:TYPE?").strip(),
                "source": self._q(":TRIGger:EDGE:SOURce?").strip().upper(),
                "level": self._qf(":TRIGger:EDGE:LEVel?", 0.0),
                "slope": _match(self._q(":TRIGger:EDGE:SLOPe?"), TRIG_SLOPES),
                "coupling": _match(self._q(":TRIGger:EDGE:COUPling?"), TRIG_COUPLINGS),
            },
            "acquire": {
                "mdepth": self._q(":ACQuire:MDEPth?").strip(),
                "type": _match(acq_type.split(",")[0], ACQ_TYPES),
                "type_arg": acq_type.split(",")[1].strip() if "," in acq_type else None,
                "srate": self._qf(":ACQuire:SRATe?", None),
                "points": self._qf(":ACQuire:POINts?", None),
            },
        }
        self.trigger_status = self._q(":TRIGger:STATus?").strip()
        s["trigger"]["status"] = self.trigger_status
        self.settings = s
        self._last_full_poll = time.monotonic()
        return s

    def read_settings(self) -> dict:
        with self.lock:
            self._require()
            s = self._read_settings_locked()
        self.emit("scope_settings", s)
        return s

    def apply(self, changes: dict) -> dict:
        """按界面字段修改设置，返回仪器回读后的完整设置。"""
        cmds = []
        for n_str, ch in (changes.get("channels") or {}).items():
            n = int(n_str)
            if not 1 <= n <= N_CH:
                raise InstrumentError(f"通道号无效：{n}", "bad_request")
            p = f":CHANnel{n}"
            if "on" in ch:
                cmds.append(f"{p}:SWITch {'ON' if ch['on'] else 'OFF'}")
            if "scale" in ch:
                cmds.append(f"{p}:SCALe {fmt_nr3(_pos(ch['scale'], '垂直档位'))}")
            if "offset" in ch:
                cmds.append(f"{p}:OFFSet {fmt_nr3(_num(ch['offset'], '偏移'))}")
            if "coupling" in ch:
                cmds.append(f"{p}:COUPling {_enum(ch['coupling'], COUPLINGS, '耦合')}")
            if "probe" in ch:
                cmds.append(f"{p}:PROBe VALue,{fmt_nr3(_pos(ch['probe'], '探头衰减'))}")
            if "bwlimit" in ch:
                cmds.append(f"{p}:BWLimit {_enum(ch['bwlimit'], BWLIMITS, '带宽限制')}")
            if "invert" in ch:
                cmds.append(f"{p}:INVert {'ON' if ch['invert'] else 'OFF'}")
        tb = changes.get("timebase") or {}
        if "scale" in tb:
            cmds.append(f":TIMebase:SCALe {fmt_nr3(_pos(tb['scale'], '时基'))}")
        if "delay" in tb:
            cmds.append(f":TIMebase:DELay {fmt_nr3(_num(tb['delay'], '水平延迟'))}")
        tr = changes.get("trigger") or {}
        if any(k in tr for k in ("source", "level", "slope", "coupling")):
            cmds.append(":TRIGger:TYPE EDGE")
        if "source" in tr:
            cmds.append(f":TRIGger:EDGE:SOURce {_enum(tr['source'], TRIG_SOURCES, '触发源')}")
        if "level" in tr:
            cmds.append(f":TRIGger:EDGE:LEVel {fmt_nr3(_num(tr['level'], '触发电平'))}")
        if "slope" in tr:
            cmds.append(f":TRIGger:EDGE:SLOPe {_enum(tr['slope'], TRIG_SLOPES, '触发边沿')}")
        if "coupling" in tr:
            cmds.append(f":TRIGger:EDGE:COUPling {_enum(tr['coupling'], TRIG_COUPLINGS, '触发耦合')}")
        if "mode" in tr:
            cmds.append(f":TRIGger:MODE {_enum(tr['mode'], TRIG_MODES, '触发方式')}")
        acq = changes.get("acquire") or {}
        if "mdepth" in acq:
            cmds.append(f":ACQuire:MDEPth {_enum(acq['mdepth'], MDEPTHS, '存储深度')}")
        if "type" in acq:
            t = _enum(acq["type"], ACQ_TYPES, '采集方式')
            if t == "AVERage":
                times = int(acq.get("type_arg") or 16)
                if times not in AVG_TIMES:
                    raise InstrumentError("平均次数无效", "bad_request")
                cmds.append(f":ACQuire:TYPE AVERage,{times}")
            elif t == "ERES":
                bits = float(acq.get("type_arg") or 1.0)
                cmds.append(f":ACQuire:TYPE ERES,{bits:.1f}")
            else:
                cmds.append(f":ACQuire:TYPE {t}")
        if not cmds:
            raise InstrumentError("没有要修改的设置", "bad_request")
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)
            time.sleep(0.05)
            s = self._read_settings_locked()
        self.emit("scope_settings", s)
        return s

    ACTIONS = {
        "run": [":TRIGger:RUN"],
        "stop": [":TRIGger:STOP"],
        "single": [":TRIGger:MODE SINGle"],
        "auto": [":TRIGger:MODE AUTO", ":TRIGger:RUN"],
        "normal": [":TRIGger:MODE NORMal", ":TRIGger:RUN"],
        "force": [":TRIGger:MODE FTRIG"],
        "autoset": [":AUToset"],
    }

    def action(self, name: str) -> dict:
        cmds = self.ACTIONS.get(name)
        if not cmds:
            raise InstrumentError(f"未知操作：{name}", "bad_request")
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)
            if name == "autoset":
                time.sleep(2.5 if self.conn["type"] != "sim" else 0.05)
            else:
                time.sleep(0.05)
            s = self._read_settings_locked()
        self.emit("scope_settings", s)
        return s

    def poll(self):
        if not self.online:
            return
        with self.lock:
            if not self.online:
                return
            st = self._q(":TRIGger:STATus?").strip()
            full = time.monotonic() - self._last_full_poll > 30.0
            if full:
                self._read_settings_locked()
        if full:
            self.emit("scope_settings", self.settings)
        if st != self.trigger_status:
            self.trigger_status = st
            if self.settings:
                self.settings["trigger"]["status"] = st
            self.emit("device", self.status())

    # -- 波形 -------------------------------------------------------------
    def fetch_waveforms(self, channels=None, max_points: int = 2000, with_measure: bool = True,
                        raw: bool = False, live: bool = False, fft: dict | None = None) -> dict:
        """读取多个通道的波形（抽点到 max_points），并附软件测量。

        live=True（网页实时刷新）时，若示波器处于 Arm/Ready（本次采集尚未完成）则直接返回
        waiting，不读数据也不发任何设置命令。
        """
        max_points = int(max(100, min(max_points, 200000)))
        with self.lock:
            self._require()
            status = self._q(":TRIGger:STATus?").strip()
            self.trigger_status = status
            result = {"t": time.time(), "status": status, "channels": {}}
            if live and status.lower() in ("arm", "ready"):
                # 采集还没完成：不读数据、不发命令，避免打扰示波器（界面保留上一帧）
                result["waiting"] = True
                return result
            on = {n: _onoff(self._q(f":CHANnel{n}:SWITch?")) for n in range(1, N_CH + 1)}
            chs = [int(c) for c in (channels or range(1, N_CH + 1)) if on.get(int(c))]
            total = int(self._qf(":ACQuire:POINts?", 0) or 0)
            tdiv = self._qf(":TIMebase:SCALe?", None)
            srate = self._qf(":ACQuire:SRATe?", None)
            result.update(total_points=total, tdiv=tdiv, srate=srate)
            if not chs or total <= 0:
                return result
            sparse = max(1, math.ceil(total / max_points))
            count = math.ceil(total / sparse)
            with self._stopped_locked():
                self._fetch_channels_locked(chs, total, sparse, count, tdiv, result, with_measure, raw)
                if fft:
                    self._fft_locked(fft, chs, total, sparse, result)
            result["status"] = self.trigger_status
        return result

    def _fetch_channels_locked(self, chs, total, sparse, count, tdiv, result, with_measure, raw):
        # 实机：每次 DATA? 覆盖的原始点数不超过 :WAVeform:MAXPoint?（SDS824X HD 为 500 万），
        # 超出部分会被截掉，所以按 STARt 分段读到 count 个点为止
        if True:
            for n in chs:
                self._set_transfer_locked(0, sparse, count)
                pre, volts = self._read_channel_locked(n)
                if not volts:
                    # 示波器还没有这一通道的数据（例如采集一直未完成）
                    result["channels"][str(n)] = {"pending": True, "n": 0, "values": [],
                                                  "color": CH_COLORS[n], "probe": pre.get("probe")}
                    continue
                while len(volts) < count:
                    got = len(volts)
                    self._set_transfer_locked(got * sparse, sparse, count - got)
                    chunk = decode_samples(pre, self._block_locked(":WAVeform:DATA?", timeout=20.0))
                    if not chunk:
                        break
                    volts.extend(chunk)
                tdiv_n = tdiv or pre["tdiv"] or 1e-3
                dt = pre["interval"] * pre["sparsing"]
                t0 = pre["delay"] - tdiv_n * GRID_X / 2 + pre["first_point"] * pre["interval"]
                entry = {
                    "t0": t0, "dt": dt, "n": len(volts),
                    "vdiv": pre["vdiv"], "voffset": pre["voffset"], "probe": pre["probe"],
                    "color": CH_COLORS[n],
                    "values": [round(v, 6) for v in volts] if not raw else volts,
                }
                if with_measure:
                    entry["measure"] = wf.measure(volts, dt, min_swing=0.4 * pre["vdiv"])
                result["channels"][str(n)] = entry

    def _fft_locked(self, opt: dict, chs, total, sparse, result):
        """在同一次停止里读连续原始采样（不抽点）做 FFT；显示用的波形本来就没抽点时直接复用。"""
        from . import scopefft
        want = [int(c) for c in opt.get("channels") or [] if int(c) in chs]
        req = int(opt.get("points") or 0)                    # 0 = 整屏：整个存储（最多 1M 点）
        npts = int(min(max(req, 1024) if req else scopefft.FFT_MAX, scopefft.FFT_MAX, total))
        start = max(0, (total - npts) // 2)                  # 取存储中间一段（触发点附近）
        out = {"points": npts, "start": start, "total": total, "channels": {}}
        for n in want:
            entry = result["channels"].get(str(n)) or {}
            vals = entry.get("values") or []
            if sparse == 1 and len(vals) >= total and total == npts:
                volts, dt = vals, entry["dt"]
            else:
                self._set_transfer_locked(start, 1, npts)
                pre, volts = self._read_channel_locked(n)
                if not volts:
                    continue
                dt = pre["interval"]
            try:
                sp = scopefft.spectrum(volts, dt, opt.get("window") or "hann", opt.get("unit") or "dbv",
                                       int(opt.get("bins") or 4096))
            except ValueError as exc:
                out["error"] = str(exc)
                continue
            sp["color"] = CH_COLORS[n]
            out["channels"][str(n)] = sp
        result["fft"] = out

    @contextlib.contextmanager
    def _stopped_locked(self, resume: bool = True):
        """读波形数据前先停止采集，读完恢复（见模块说明：运行中读数据会让这台示波器卡死）。"""
        st = self._q(":TRIGger:STATus?").strip()
        was_running = not st.lower().startswith("stop")
        if was_running:
            self._write_locked(":TRIGger:STOP")
            deadline = time.monotonic() + 2.0
            while True:
                st = self._q(":TRIGger:STATus?").strip()
                if st.lower().startswith("stop"):
                    break
                if time.monotonic() > deadline:
                    raise InstrumentError("示波器没有进入停止状态，已放弃读取（运行中读取会让它卡住）", "timeout")
                time.sleep(0.03)
        try:
            yield was_running
        finally:
            if was_running and resume and self.transport is not None:
                try:
                    self._write_locked(":TRIGger:RUN")
                except InstrumentError:
                    pass
                self.trigger_status = "Trig'd"
            else:
                self.trigger_status = st

    def fetch_for_decode(self, channels, max_points: int = 500_000, freeze: bool = True,
                         resume: bool = True) -> dict:
        # 这台示波器运行中不能读数据：无论 freeze 取何值都先停止
        freeze = True
        """为协议解码读取高分辨率波形（按 :WAVeform:MAXPoint 分段读取）。

        freeze=True 时先 STOP，保证各通道来自同一次采集；resume=True 时读完恢复运行，
        False 则保持停止，让屏幕上的波形与解码结果对应同一帧。
        返回 {t0, dt, n, total_points, channels: {n: {values, vdiv, voffset}}}。
        """
        max_points = int(max(1000, min(max_points, 10_000_000)))
        with self.lock:
            self._require()
            was_running = not self._q(":TRIGger:STATus?").strip().lower().startswith("stop")
            if freeze and was_running:
                self._write_locked(":TRIGger:STOP", log=True)
                time.sleep(0.05)
            try:
                on = {n: _onoff(self._q(f":CHANnel{n}:SWITch?")) for n in range(1, N_CH + 1)}
                chs = [int(c) for c in channels]
                off = [c for c in chs if not on.get(c)]
                if off:
                    raise InstrumentError(f"通道 C{off[0]} 未打开，无法解码", "bad_request")
                total = int(self._qf(":ACQuire:POINts?", 0) or 0)
                if total <= 0:
                    raise InstrumentError("示波器没有采集数据", "bad_reply")
                tdiv = self._qf(":TIMebase:SCALe?", None)
                sparse = max(1, math.ceil(total / max_points))
                count = math.ceil(total / sparse)
                piece = int(self._qf(":WAVeform:MAXPoint?", 1_000_000) or 1_000_000)
                piece = max(1000, min(piece, 2_000_000))
                self._wav_cfg = None
                self._write_locked(":WAVeform:WIDTh WORD")
                self._write_locked(f":WAVeform:INTerval {sparse}")
                out = {"total_points": total, "sparse": sparse, "channels": {}}
                for n in chs:
                    self._write_locked(f":WAVeform:SOURce C{n}")
                    self._write_locked(":WAVeform:STARt 0")
                    self._write_locked(f":WAVeform:POINt {min(piece, count)}")
                    pre = parse_preamble(self._block_locked(":WAVeform:PREamble?"))
                    values: list = []
                    got = 0
                    while got < count:
                        k = min(piece, count - got)
                        self._write_locked(f":WAVeform:STARt {got * sparse}")
                        self._write_locked(f":WAVeform:POINt {k * sparse if self._point_span_mode else k}")
                        if pre["points"] <= 0 or not pre["vdiv"]:
                            raise InstrumentError("示波器没有可用的采集数据（采集未完成？）", "bad_reply")
                        chunk = decode_samples(pre, self._block_locked(":WAVeform:DATA?", timeout=30.0))
                        if not chunk:
                            break
                        values.extend(chunk)
                        got += len(chunk)
                    tdiv_n = tdiv or pre["tdiv"] or 1e-3
                    out["t0"] = pre["delay"] - tdiv_n * GRID_X / 2
                    out["dt"] = pre["interval"] * sparse
                    out["channels"][n] = {"values": values, "vdiv": pre["vdiv"], "voffset": pre["voffset"]}
                out["n"] = min((len(c["values"]) for c in out["channels"].values()), default=0)
                return out
            finally:
                if freeze and was_running and resume:
                    self._write_locked(":TRIGger:RUN", log=True)

    def _set_transfer_locked(self, start: int, sparse: int, points: int):
        """设置 :WAVeform 传输参数；与上次相同则不重复发送。"""
        cfg = (start, sparse, points)
        if cfg == self._wav_cfg:
            return
        self._write_locked(f":WAVeform:STARt {start}")
        self._write_locked(f":WAVeform:INTerval {sparse}")
        self._write_locked(f":WAVeform:POINt {points}")
        self._write_locked(":WAVeform:WIDTh WORD")
        self._wav_cfg = cfg

    def _read_channel_locked(self, n: int):
        self._write_locked(f":WAVeform:SOURce C{n}")
        pre = parse_preamble(self._block_locked(":WAVeform:PREamble?"))
        if pre["points"] <= 0 or not pre["vdiv"] or not math.isfinite(pre["interval"]):
            return pre, []          # 没有可用数据：不再读 DATA?
        data = self._block_locked(":WAVeform:DATA?", timeout=20.0)
        return pre, decode_samples(pre, data)

    def measure_hw(self, ch: int, item: str) -> float | None:
        """读示波器自身的测量值（:MEASure:SIMPle:VALue?）。item 为软件测量项名或鼎阳参数名。"""
        param = wf.SIGLENT_ITEM.get(item, str(item).upper())
        with self.lock:
            self._require()
            if not self._hw_items_on:
                self._write_locked(":MEASure ON")
                self._write_locked(":MEASure:MODE SIMPle")
            self._write_locked(f":MEASure:SIMPle:SOURce C{int(ch)}")
            if param not in self._hw_items_on:
                self._write_locked(f":MEASure:SIMPle:ITEM {param},ON")
                self._hw_items_on.add(param)
                time.sleep(0.2)
            return parse_number(self._q(f":MEASure:SIMPle:VALue? {param}"))

    def send(self, cmds: list):
        """批量发送设置命令（不回读，联合测量用）。"""
        with self.lock:
            self._require()
            for c in cmds:
                self._write_locked(c, log=True)

    def single_fetch(self, channels, max_points: int = 4000, timeout: float | None = None) -> dict:
        """单次触发采集一帧并读取各通道（同一次采集，可直接比较相位）。

        刚发 SINGle 时状态可能还停留在上一次的 Stop，所以只有先看到非 Stop 状态，
        或者已经过了一个完整采集窗口之后，才把 Stop 当作本次采集完成。
        触发不到时强制触发一次。
        """
        with self.lock:
            self._require()
            tdiv = self._qf(":TIMebase:SCALe?", 1e-3) or 1e-3
            window = tdiv * GRID_X
            timeout = timeout or max(1.5, window * 3 + 0.5)
            self._write_locked(":TRIGger:MODE SINGle", log=True)
            t_start = time.monotonic()
            min_wait = 0.08 + window * 1.2
            armed = False
            forced = False
            while True:
                st = self._q(":TRIGger:STATus?").strip().lower()
                elapsed = time.monotonic() - t_start
                if not st.startswith("stop"):
                    armed = True
                elif armed or elapsed >= min_wait:
                    break
                if elapsed > timeout:
                    if forced:
                        raise InstrumentError("示波器单次采集超时", "timeout")
                    self._write_locked(":TRIGger:MODE FTRIG", log=True)
                    forced = True
                    t_start = time.monotonic()
                    armed = False
                time.sleep(0.02)
            wave = self.fetch_waveforms(channels, max_points, with_measure=False, raw=True)
            wave["forced"] = forced
            return wave

    def wait_trigger_stop(self, timeout: float = 5.0) -> bool:
        """单次触发后等待采集完成（状态变为 Stop）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                self._require()
                st = self._q(":TRIGger:STATus?").strip().lower()
            if st.startswith("stop"):
                return True
            time.sleep(0.03)
        return False

    def screenshot(self) -> bytes:
        with self.lock:
            self._require()
            with self._stopped_locked():
                data = self._block_locked(":PRINt? PNG", log=True, timeout=20.0)
        if not (data.startswith(b"\x89PNG") or data.startswith(b"BM")):
            raise InstrumentError("截图数据格式无法识别", "bad_reply")
        return data


def _num(v, name):
    try:
        x = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name}必须是数字", "bad_request") from exc
    if not math.isfinite(x):
        raise InstrumentError(f"{name}无效", "bad_request")
    return x


def _pos(v, name):
    x = _num(v, name)
    if x <= 0:
        raise InstrumentError(f"{name}必须大于 0", "bad_request")
    return x


def _enum(v, options, name):
    for o in options:
        if str(v).upper() == o.upper():
            return o
    raise InstrumentError(f"{name}取值无效：{v}", "bad_request")


# ---------------------------------------------------------------------------
# 模拟器
# ---------------------------------------------------------------------------
class SimSDS(SimScpiTransport):
    idn = "Siglent Technologies,SDS824X HD,SIM00000000001,3.8.12.1.1.3.8"

    def reset(self):
        s = self.store
        s.clear()
        for n in range(1, N_CH + 1):
            p = f"CHAN{n}"
            s[f"{p}:SWIT"] = "ON" if n <= 2 else "OFF"
            s[f"{p}:SCAL"] = fmt_nr3(1.0)
            s[f"{p}:OFFS"] = fmt_nr3(0.0)
            s[f"{p}:COUP"] = "DC"
            s[f"{p}:PROB"] = fmt_nr3(1.0)
            s[f"{p}:BWL"] = "FULL"
            s[f"{p}:INV"] = "OFF"
        s["TIM:SCAL"] = fmt_nr3(200e-6)
        s["TIM:DEL"] = fmt_nr3(0.0)
        s["TRIG:MODE"] = "AUTO"
        s["TRIG:TYPE"] = "EDGE"
        s["TRIG:EDGE:SOUR"] = "C1"
        s["TRIG:EDGE:LEV"] = fmt_nr3(0.0)
        s["TRIG:EDGE:SLOP"] = "RISing"
        s["TRIG:EDGE:COUP"] = "DC"
        s["ACQ:MDEP"] = "10M"
        s["ACQ:TYPE"] = "NORMal"
        s["MEAS"] = "OFF"
        s["MEAS:MODE"] = "SIMPle"
        s["MEAS:SIMP:SOUR"] = "C1"
        s["WAV:SOUR"] = "C1"
        s["WAV:STAR"] = "0"
        s["WAV:INT"] = "1"
        s["WAV:POIN"] = "0"
        s["WAV:WIDT"] = "BYTE"
        s["SYST:REM"] = "OFF"
        self.running = True
        self.single_until = 0.0
        self.wedged = False      # 复现实机固件问题：运行中读 DATA? 后采集卡死，只有“断电”（新建模拟器）能恢复
        self.wedge_on_running_read = True
        self.frozen = None         # 停止时冻结的采集起点
        self.capture_t = 0.0
        self.last_capture = 0.0

    def _f(self, key, default=0.0):
        v = parse_number(self.store.get(key))
        return default if v is None else v

    def _mdepth_points(self) -> int:
        text = self.store.get("ACQ:MDEP", "10M").upper()
        mul = 1e6 if text.endswith("M") else 1e3 if text.endswith("K") else 1
        return int(float(text.rstrip("MK")) * mul)

    def _srate(self) -> float:
        tdiv = self._f("TIM:SCAL", 1e-3)
        n_on = sum(1 for n in range(1, N_CH + 1) if self.store.get(f"CHAN{n}:SWIT") == "ON")
        max_rate = 2e9 if n_on <= 2 else 1e9
        rate = min(max_rate, self._mdepth_points() / (tdiv * GRID_X))
        # 取 1-2-5 档的采样率
        exp = math.floor(math.log10(rate))
        for m in (5, 2, 1):
            if m * 10 ** exp <= rate:
                return float(m * 10 ** exp)
        return float(10 ** exp)

    def _points(self) -> int:
        return int(round(self._srate() * self._f("TIM:SCAL", 1e-3) * GRID_X))

    def _trigger_time(self) -> float:
        """模拟边沿触发：找一个让触发源在 t=0 穿越触发电平的时间原点。"""
        # 用较小的时间原点，保证 ns 级时基下浮点精度足够
        now = time.monotonic() % 1000.0
        if not self.running and self.frozen is not None:
            return self.frozen
        src = self.store.get("TRIG:EDGE:SOUR", "C1")
        level = self._f("TRIG:EDGE:LEV", 0.0)
        rising = not self.store.get("TRIG:EDGE:SLOP", "RIS").upper().startswith("F")
        base = now + random.random() * 1e-3
        try:
            ch = int(src[1:])
        except (ValueError, IndexError):
            return base
        period = BENCH.channel_period(ch)
        if not period:
            return base
        steps = 400
        noise = BENCH.noise
        BENCH.noise = 0.0
        try:
            prev = BENCH.scope_signal(ch, base) - level
            for i in range(1, steps + 1):
                t = base + period * i / steps
                cur = BENCH.scope_signal(ch, t) - level
                if (rising and prev < 0 <= cur) or (not rising and prev > 0 >= cur):
                    frac = prev / (prev - cur) if prev != cur else 0
                    return t - period / steps * (1 - frac)
                prev = cur
        finally:
            BENCH.noise = noise
        return base

    def _status(self) -> str:
        if self.wedged:
            return "Stop" if not self.running else "Arm"
        if not self.running:
            return "Ready" if time.monotonic() < self.single_until else "Stop"
        if self.store.get("TRIG:MODE", "AUTO").upper().startswith("SING"):
            return "Ready"
        src = self.store.get("TRIG:EDGE:SOUR", "C1")
        ch = int(src[1:]) if src[1:].isdigit() else None
        return "Trig'd" if ch and BENCH.channel_period(ch) else "Auto"

    def handle(self, key, arg, is_query):
        s = self.store
        if key == "TRIG:RUN":
            self.running, self.frozen = True, None
            if s["TRIG:MODE"].upper().startswith("SING"):
                s["TRIG:MODE"] = "AUTO"
            return None
        if key == "TRIG:STOP":
            self.frozen = self._trigger_time()
            self.running = False
            return None
        if key == "TRIG:MODE" and not is_query and arg:
            mode = arg.upper()
            if mode.startswith("SING"):
                s["TRIG:MODE"] = "SINGle"
                # “采到”一帧并停止；采集窗口期间状态为 Ready
                self.running = True
                self.frozen = self._trigger_time()
                self.running = False
                self.single_until = time.monotonic() + min(self._f("TIM:SCAL", 1e-3) * GRID_X, 2.0)
                return None
            if mode.startswith("FTRIG"):
                self.frozen = time.monotonic() % 1000.0
                self.running = False
                return None
            s["TRIG:MODE"] = {"AUTO": "AUTO", "NORM": "NORMal", "NORMAL": "NORMal"}.get(mode, arg)
            self.running = True
            self.frozen = None
            return None
        if key == "TRIG:STAT" and is_query:
            return self._status()
        if key == "AUT":
            self._autoset()
            return None
        if key == "ACQ:SRAT" and is_query:
            return fmt_nr3(self._srate())
        if key == "ACQ:POIN" and is_query:
            return fmt_nr3(self._points())
        if key == "WAV:MAXP" and is_query:
            return str(SIM_MAXPOINT)
        if key.startswith("CHAN") and key.endswith(":PROB") and not is_query and arg:
            val = arg.split(",")[-1]
            s[key] = fmt_nr3(1.0 if arg.upper().startswith("DEF") else float(val))
            return None
        if key in ("WAV:DATA", "PRIN") and is_query and self.running and self.wedge_on_running_read:
            self.wedged = True
            self.store["SYST:REM"] = "ON"
        if key == "WAV:PRE" and is_query:
            if self.wedged:
                return block(build_preamble(word=True, points=0, first=0, sparsing=1, vdiv=0.0, voffset=0.0,
                                            code_per_div=0.0, interval=float("inf"), delay=0.0, tdiv=1e-3,
                                            probe=1.0, coupling=0, bw=0, source=1), 9)
            return block(self._preamble(), 9)
        if key == "WAV:DATA" and is_query:
            return block(b"" if self.wedged else self._data(), 9)
        if key == "PRIN" and is_query:
            return block(_tiny_png(), 9)
        if key == "MEAS:SIMP:VAL" and is_query:
            return self._measure((arg or "PKPK").upper())
        if key == "MEAS:SIMP:ITEM":
            return None
        if key in ("TIM:SCAL", "CHAN1:SCAL", "CHAN2:SCAL", "CHAN3:SCAL", "CHAN4:SCAL") and not is_query and arg:
            v = float(arg)
            steps = TDIV_STEPS if key == "TIM:SCAL" else VDIV_STEPS
            # 示波器会把任意值吸附到最接近的可用档位（这里简化为 1-2-5 档）
            s[key] = fmt_nr3(nearest_step(v, steps) if key == "TIM:SCAL" else v)
            return None
        return NotImplemented

    def _autoset(self):
        s = self.store
        for n in range(1, N_CH + 1):
            per = BENCH.channel_period(n)
            vals = [BENCH.scope_signal(n, i * 1e-6 + 0.37) for i in range(2000)] if per is None else \
                [BENCH.scope_signal(n, 0.37 + per * i / 500) for i in range(500)]
            pp = max(vals) - min(vals)
            active = pp > 0.05 or n == 1
            s[f"CHAN{n}:SWIT"] = "ON" if active else "OFF"
            if active:
                s[f"CHAN{n}:SCAL"] = fmt_nr3(nearest_step(max(pp, 0.01) / 6, VDIV_STEPS))
                s[f"CHAN{n}:OFFS"] = fmt_nr3(-(max(vals) + min(vals)) / 2)
        per = BENCH.channel_period(1) or 1e-3
        s["TIM:SCAL"] = fmt_nr3(nearest_step(per * 3 / GRID_X, TDIV_STEPS))
        s["TRIG:EDGE:SOUR"] = "C1"
        s["TRIG:MODE"] = "AUTO"
        self.running, self.frozen = True, None

    def _wave_params(self):
        s = self.store
        src = int(s.get("WAV:SOUR", "C1").upper().lstrip("C") or 1)
        total = self._points()
        start = int(self._f("WAV:STAR", 0))
        sparse = max(1, int(self._f("WAV:INT", 1)))
        want = int(self._f("WAV:POIN", 0)) or total
        count = max(0, min(want, math.ceil((total - start) / sparse)))
        # 与实机一致：一次传输覆盖的原始点数不超过 MAXPoint
        count = min(count, max(1, SIM_MAXPOINT // sparse))
        return src, total, start, sparse, count

    def _preamble(self) -> bytes:
        s = self.store
        src, total, start, sparse, count = self._wave_params()
        word = s.get("WAV:WIDT", "BYTE").upper() == "WORD"
        probe = self._f(f"CHAN{src}:PROB", 1.0)
        return build_preamble(
            word=word, points=count, first=start, sparsing=sparse,
            vdiv=self._f(f"CHAN{src}:SCAL", 1.0), voffset=self._f(f"CHAN{src}:OFFS", 0.0),
            code_per_div=7680.0 if word else 30.0, interval=1.0 / self._srate(),
            delay=self._f("TIM:DEL", 0.0), tdiv=self._f("TIM:SCAL", 1e-3), probe=probe,
            coupling=COUPLINGS.index(s.get(f"CHAN{src}:COUP", "DC")) if s.get(f"CHAN{src}:COUP") in COUPLINGS else 0,
            bw=1 if s.get(f"CHAN{src}:BWL") == "20M" else 0, source=src)

    def _samples(self, src, start, sparse, count):
        tdiv = self._f("TIM:SCAL", 1e-3)
        delay = self._f("TIM:DEL", 0.0)
        dt = 1.0 / self._srate()
        origin = self._trigger_time()
        t_first = delay - tdiv * GRID_X / 2 + start * dt
        coupling = self.store.get(f"CHAN{src}:COUP", "DC")
        inv = -1.0 if self.store.get(f"CHAN{src}:INV") == "ON" else 1.0
        vals = [BENCH.scope_signal(src, origin + t_first + i * sparse * dt) for i in range(count)]
        if coupling == "GND":
            vals = [random.gauss(0, BENCH.noise) for _ in vals]
        elif coupling == "AC" and vals:
            m = sum(vals) / len(vals)
            vals = [v - m for v in vals]
        return [v * inv for v in vals]

    def _data(self) -> bytes:
        s = self.store
        src, total, start, sparse, count = self._wave_params()
        if s.get(f"CHAN{src}:SWIT") != "ON":
            return b""
        word = s.get("WAV:WIDT", "BYTE").upper() == "WORD"
        vdiv = self._f(f"CHAN{src}:SCAL", 1.0)
        off = self._f(f"CHAN{src}:OFFS", 0.0)
        cpd = 7680.0 if word else 30.0
        lim = 32767 if word else 127
        codes = []
        for v in self._samples(src, start, sparse, count):
            c = int(round((v + off) / vdiv * cpd))
            if word:
                c = (c >> 4) << 4   # 12-bit 左对齐
            codes.append(max(-lim, min(lim, c)))
        return struct.pack(f"<{len(codes)}h" if word else f"{len(codes)}b", *codes)

    def _measure(self, param: str) -> str:
        src = int(self.store.get("MEAS:SIMP:SOUR", "C1").upper().lstrip("C") or 1)
        total = self._points()
        sparse = max(1, math.ceil(total / 5000))
        vals = self._samples(src, 0, sparse, math.ceil(total / sparse))
        m = wf.measure(vals, sparse / self._srate())
        rev = {v: k for k, v in wf.SIGLENT_ITEM.items()}
        val = m.get(rev.get(param, ""), None)
        return "****" if val is None else fmt_nr3(val)


def _tiny_png() -> bytes:
    """模拟截图：生成一张 1×1 的 PNG（界面上会提示这是模拟器）。"""
    import zlib
    raw = b"\x00\x10\x14\x18"
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
