"""XY-SK120 系列数控升降压电源（CC/CV，输出 0.5–36 V / 0–6 A / 120 W）驱动，串口 Modbus RTU。

通信：TTL 串口（常用 USB 转 TTL），8N1，默认 115200 波特、从机地址 1；功能码 03/06/10。

寄存器表（保持寄存器，16 位大端；物理值 = 原始值 / 比例）。来源：
  - SK120X Modbus RTU 协议参考：https://kbralten.github.io/device_protocols/sk120x.html
  - xy-modbus Rust 驱动（XY7025 实测，同系列寄存器布局）：https://docs.rs/crate/xy-modbus/0.1.1
  - XY-SK60 中英文协议表（mikrocontroller.net 附件）

  0x00 V-SET  V/100   读写     0x0D T_IN   ℃/10 只读     0x16 MODEL       只读
  0x01 I-SET  A/1000  读写 *   0x0E T_EX   ℃/10 只读     0x17 VERSION     只读
  0x02 VOUT   V/100   只读     0x0F LOCK   面板锁 读写    0x18 SLAVE-ADD   读写（重启生效）
  0x03 IOUT   A/1000  只读 *   0x10 PROTECT 保护状态 *    0x19 BAUDRATE    读写（重启生效）
  0x04 POWER  W/100   只读 *   0x11 CVCC   0=CV 1=CC     0x1A/0x1B 温度校准
  0x05 UIN    V/100   只读     0x12 ONOFF  输出开关      0x1C BUZZER      蜂鸣器
  0x06/07 AH  mAh 低/高字      0x13 F-C    0=℃ 1=℉       0x1D EXTRACT-M   写 0–9 调用存储组
  0x08/09 WH  mWh 低/高字      0x14 B-LED  背光 0–5
  0x0A/0B/0C 输出时间 时/分/秒  0x15 SLEEP  息屏 0–9 分钟
  存储组 Mn：基址 0x50 + n×0x10，共 14 个寄存器：V-SET、I-SET、S-LVP、S-OVP、S-OCP、S-OPP（W/10）、
  S-OHP 时、分、S-OAH 低/高（mAh）、S-OWH 低/高（10 mWh）、S-OTP（℃）、S-INI（上电输出）。M0 即当前工作参数。
  PROTECT：0 正常 1 过压 2 过流 3 过功率 4 输入欠压 5 超容量 6 超时 7 过温 8 外部过温 9 超能量 10 反接等。
  波特率代码：0=9600 1=14400 2=19200 3=38400 4=56000 5=57600 6=115200。

⚠ 未经实机验证（标 * 处来源之间有分歧）：电流比例 SK120 资料为 1000（0.001 A），xy-modbus 在 XY7025 上为 100；
功率比例资料为 100，XY7025 为 10。连接设置里可以选“电流/功率分辨率”。MODEL 寄存器 SK120 的具体编号未知。
保护状态码、波特率代码只有一份资料。首次接入请用「终端」读 0x00–0x05 与面板显示核对。
"""

from __future__ import annotations

import math
import random
import re
import threading
import time
from collections import deque

from .base import InstrumentError
from .gpd3303s import model_field
from .modbus import ModbusError, ModbusRTU, SerialPort, frame_length, handle_request
from .transport import BAUD_RATES, TransportTimeout

V_MAX, I_MAX, P_MAX = 36.0, 6.0, 120.0
PROTECT_TEXT = {0: "正常", 1: "过压保护（OVP）", 2: "过流保护（OCP）", 3: "过功率保护（OPP）",
                4: "输入欠压保护（LVP）", 5: "超出容量上限（OAH）", 6: "超出时间上限（OHP）",
                7: "过温保护（OTP）", 8: "外部过温保护（OEP）", 9: "超出能量上限（OWH）",
                10: "反接 / 回路保护（ICP）"}
BAUD_CODES = {0: 9600, 1: 14400, 2: 19200, 3: 38400, 4: 56000, 5: 57600, 6: 115200}
GROUP_BASE, GROUP_STRIDE, GROUP_LEN = 0x50, 0x10, 14
HISTORY_LEN = 1800          # 约 15 分钟（0.5 s 一点）


class SK120:
    kind = "psu"
    family = "sk120"
    vendor = "XY（信汇）"
    model = "SK120"
    title = "电源"
    conn_types = ("serial", "sim")
    v_max, i_max, p_max = V_MAX, I_MAX, P_MAX

    def __init__(self, dev_id="psu", conn=None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.conn = {"model": "sk120", "type": "serial", "serial_path": "", "baud": 115200, "slave": 1,
                     "current_scale": 1000, "autoconnect": True}
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        self.conn["model"] = "sk120"
        if self.conn["type"] not in self.conn_types:
            self.conn["type"] = "serial"
        self.state, self.message = "offline", "未连接"
        self.idn, self.warning = "", ""
        self.connected_at = None
        self.next_retry = 0.0
        self.fail_count = 0
        self.user_disconnected = False
        self.port = None
        self.bus: ModbusRTU | None = None
        self.last: dict | None = None
        self.history: deque = deque(maxlen=HISTORY_LEN)
        self.console: deque = deque(maxlen=300)
        self._console_seq = 0
        self.sim = None

    # -- 比例 -------------------------------------------------------------
    @property
    def i_scale(self) -> int:
        return 100 if int(self.conn.get("current_scale") or 1000) == 100 else 1000

    @property
    def p_scale(self) -> int:
        return 10 if self.i_scale == 100 else 100

    # -- 通用接口 ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.state == "online" and self.bus is not None

    def _log(self, direction, text):
        self._console_seq += 1
        self.console.append({"seq": self._console_seq, "t": time.time(), "dir": direction, "text": text})

    def console_since(self, seq=0):
        with self.lock:
            return [e for e in self.console if e["seq"] > seq]

    def _set_state(self, state, message):
        changed = (state, message) != (self.state, self.message)
        self.state, self.message = state, message
        if changed:
            self.emit("device", self.status())

    def emit(self, event, data):
        if self.on_event:
            try:
                self.on_event(event, data)
            except Exception:  # noqa: BLE001
                pass

    def configure(self, conn: dict) -> dict:
        new = dict(self.conn)
        if "type" in conn:
            if conn["type"] not in self.conn_types:
                raise InstrumentError(f"不支持的连接方式：{conn['type']}", "bad_request")
            new["type"] = conn["type"]
        if "serial_path" in conn:
            p = str(conn["serial_path"] or "").strip()
            if p and not p.startswith("/dev/"):
                raise InstrumentError("串口路径应形如 /dev/ttyUSB0", "bad_request")
            new["serial_path"] = p
        try:
            if conn.get("baud") not in (None, ""):
                b = int(conn["baud"])
                if b not in BAUD_RATES and b not in BAUD_CODES.values():
                    raise InstrumentError(f"不支持的波特率：{b}", "bad_request")
                new["baud"] = b
            if conn.get("slave") not in (None, ""):
                s = int(conn["slave"])
                if not 1 <= s <= 247:
                    raise InstrumentError("从机地址范围 1–247", "bad_request")
                new["slave"] = s
            if conn.get("current_scale") not in (None, ""):
                new["current_scale"] = 100 if int(conn["current_scale"]) == 100 else 1000
        except (TypeError, ValueError) as exc:
            raise InstrumentError("参数必须是整数", "bad_request") from exc
        if "autoconnect" in conn:
            new["autoconnect"] = bool(conn["autoconnect"])
        if new["type"] == "serial" and not new["serial_path"]:
            raise InstrumentError("请选择串口设备", "bad_request")
        self.conn = new
        return dict(new)

    def connect(self) -> dict:
        with self.lock:
            self._close()
            self.user_disconnected = False
            self._set_state("connecting", "正在连接…")
            try:
                if self.conn["type"] == "sim":
                    self.sim = self.sim or SimSK120(slave=int(self.conn["slave"]))
                    self.sim.slave = int(self.conn["slave"])
                    self.port = LoopbackPort(self.sim)
                    baud = 115200
                else:
                    if not self.conn.get("serial_path"):
                        raise InstrumentError("请在连接设置里选择串口（USB 转 TTL）", "connect_failed")
                    baud = int(self.conn.get("baud") or 115200)
                    self.port = SerialPort(self.conn["serial_path"], baud, timeout=0.5)
                self.bus = ModbusRTU(self.port, int(self.conn["slave"]), timeout=0.5, baud=baud, on_log=self._log)
                regs = self.bus.read_holding(0x00, 0x1E)
                model, ver = regs[0x16], regs[0x17]
                self.idn = f"XY-SK120（型号码 0x{model:04X}，固件 {ver}）"
                self._decode(regs)
            except (InstrumentError, OSError) as exc:
                self._close()
                self.fail_count += 1
                self.next_retry = time.monotonic() + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self._set_state("error", str(exc))
                if isinstance(exc, InstrumentError):
                    raise InstrumentError(str(exc), "connect_failed") from exc
                raise InstrumentError(f"打开串口失败：{exc}", "connect_failed") from exc
            self.fail_count = 0
            self.connected_at = time.time()
            via = "模拟器" if self.conn["type"] == "sim" else f"串口 {self.conn['serial_path']} @ {baud}，地址 {self.conn['slave']}"
            self._set_state("online", f"已连接（{via}）")
            return self.status()

    def _close(self):
        p, self.port, self.bus = self.port, None, None
        if p is not None:
            try:
                p.close()
            except Exception:  # noqa: BLE001
                pass

    def disconnect(self, user=True):
        with self.lock:
            if self.bus is not None:
                try:
                    self.bus.write_single(0x0F, 0)       # 解除面板锁，交还面板
                except InstrumentError:
                    pass
            self._close()
            self.user_disconnected = user
            self._set_state("offline", "已断开" if user else "未连接")

    def status(self) -> dict:
        last = self.last or {}
        return {
            "id": self.id, "kind": self.kind, "family": self.family, "vendor": self.vendor, "model": self.model,
            "title": self.title, "state": self.state, "message": self.message, "idn": self.idn,
            "warning": self.warning, "conn": dict(self.conn), "conn_types": list(self.conn_types),
            "connected_at": self.connected_at, "sim": self.conn.get("type") == "sim",
            "limits": {"voltage": self.v_max, "current": self.i_max, "power": self.p_max},
            "conn_fields": [
                model_field(),
                {"key": "slave", "label": "从机地址", "for": "serial", "placeholder": "1（1–247）"},
                {"key": "current_scale", "label": "电流分辨率", "for": "serial,sim",
                 "options": [{"value": "1000", "label": "0.001 A（SK120 资料）"},
                             {"value": "100", "label": "0.01 A（XY7025 等）"}],
                 "hint": "读数与面板差 10 倍时改这里"},
            ],
            "extra": {"reading": (f"{last['vout']:.2f} V  {last['iout']:.3f} A  {last['power']:.2f} W"
                                  if last and self.online else None),
                      "output": last.get("output"), "mode": last.get("mode")},
        }

    # -- 寄存器 ------------------------------------------------------------
    def _bus(self) -> ModbusRTU:
        if not self.online and self.state != "connecting":
            raise InstrumentError("电源未连接", "offline")
        return self.bus

    def _io(self, fn):
        with self.lock:
            bus = self._bus()
            try:
                return fn(bus)
            except ModbusError as exc:
                if exc.code in ("timeout", "io_error"):
                    self.fail_count += 1
                    if self.fail_count >= 3:
                        self._close()
                        self.next_retry = time.monotonic() + 3.0
                        self._set_state("error", f"通信中断：{exc}")
                raise

    def _decode(self, r: list) -> dict:
        i_s, p_s = self.i_scale, self.p_scale
        st = {
            "t": time.time(), "family": self.family,
            "vset": r[0x00] / 100, "iset": r[0x01] / i_s,
            "vout": r[0x02] / 100, "iout": r[0x03] / i_s, "power": r[0x04] / p_s, "vin": r[0x05] / 100,
            "ah": ((r[0x07] << 16) | r[0x06]) / 1000, "wh": ((r[0x09] << 16) | r[0x08]) / 1000,
            "time_s": r[0x0A] * 3600 + r[0x0B] * 60 + r[0x0C],
            "t_in": _s16(r[0x0D]) / 10, "t_ex": _s16(r[0x0E]) / 10,
            "lock": bool(r[0x0F]), "protect": r[0x10], "protect_text": PROTECT_TEXT.get(r[0x10], f"代码 {r[0x10]}"),
            "mode": "CC" if r[0x11] else "CV", "output": bool(r[0x12]),
        }
        if len(r) > 0x15:
            st.update(temp_unit="F" if r[0x13] else "C", backlight=r[0x14], sleep=r[0x15])
        if len(r) > 0x19:
            st.update(model=r[0x16], version=r[0x17], slave=r[0x18], baud=BAUD_CODES.get(r[0x19]))
        if len(r) > 0x1C:
            st["buzzer"] = bool(r[0x1C])
        self.last = st
        self.history.append((st["t"], st["vout"], st["iout"], st["power"]))
        return st

    def read_status(self) -> dict:
        r = self._io(lambda b: b.read_holding(0x00, 0x1D))
        self.fail_count = 0
        st = self._decode(r)
        self.emit("psu_status", st)
        return st

    def poll(self):
        if self.online:
            try:
                self.read_status()
            except InstrumentError:
                pass

    def history_since(self, seconds: float = 300) -> list:
        cut = time.time() - seconds
        with self.lock:
            return [h for h in self.history if h[0] >= cut]

    # -- 设置 -------------------------------------------------------------
    def set_voltage(self, v: float):
        v = _num(v, "电压", 0.0, V_MAX)
        self._io(lambda b: b.write_single(0x00, round(v * 100)))
        return self.read_status()

    def set_current(self, a: float):
        a = _num(a, "电流", 0.0, I_MAX)
        self._io(lambda b: b.write_single(0x01, round(a * self.i_scale)))
        return self.read_status()

    def write_setpoints(self, v: float | None = None, a: float | None = None):
        """可编程输出用：只写设定电压 / 限流，不回读（回读由后台轮询完成）。"""
        if v is not None:
            v = _num(v, "电压", 0.0, V_MAX)
        if a is not None:
            a = _num(a, "电流", 0.0, I_MAX)
        if v is not None and a is not None:
            self._io(lambda b: b.write_multiple(0x00, [round(v * 100), round(a * self.i_scale)]))
        elif v is not None:
            self._io(lambda b: b.write_single(0x00, round(v * 100)))
        elif a is not None:
            self._io(lambda b: b.write_single(0x01, round(a * self.i_scale)))

    def set_output(self, on: bool):
        self._io(lambda b: b.write_single(0x12, 1 if on else 0))
        return self.read_status()

    def clear_protect(self):
        self._io(lambda b: b.write_single(0x10, 0))
        return self.read_status()

    def set_misc(self, d: dict):
        writes = []
        if "lock" in d:
            writes.append((0x0F, 1 if d["lock"] else 0))
        if "temp_unit" in d:
            writes.append((0x13, 1 if str(d["temp_unit"]).upper().startswith("F") else 0))
        if "backlight" in d:
            writes.append((0x14, int(_num(d["backlight"], "背光", 0, 5))))
        if "sleep" in d:
            writes.append((0x15, int(_num(d["sleep"], "息屏时间", 0, 9))))
        if "buzzer" in d:
            writes.append((0x1C, 1 if d["buzzer"] else 0))
        if not writes:
            raise InstrumentError("没有要修改的设置", "bad_request")
        self._io(lambda b: [b.write_single(a, v) for a, v in writes])
        return self.read_status()

    # 保护参数与存储组 ------------------------------------------------------
    def _group_decode(self, r: list) -> dict:
        return {"vset": r[0] / 100, "iset": r[1] / self.i_scale, "lvp": r[2] / 100, "ovp": r[3] / 100,
                "ocp": r[4] / self.i_scale, "opp": r[5] / 10, "ohp_min": r[6] * 60 + r[7],
                "oah": ((r[9] << 16) | r[8]) / 1000, "owh": ((r[11] << 16) | r[10]) / 100,
                "otp": r[12], "ini": bool(r[13])}

    def _group_encode(self, g: dict, cur: dict) -> list:
        x = {**cur, **{k: v for k, v in g.items() if v is not None}}
        oah = round(_num(x["oah"], "容量上限", 0, 4e6) * 1000)
        owh = round(_num(x["owh"], "能量上限", 0, 4e6) * 100)
        ohp = int(_num(x["ohp_min"], "时间上限", 0, 99 * 60 + 59))
        return [round(_num(x["vset"], "电压", 0, V_MAX) * 100), round(_num(x["iset"], "电流", 0, I_MAX) * self.i_scale),
                round(_num(x["lvp"], "欠压保护", 0, 40) * 100), round(_num(x["ovp"], "过压保护", 0, 40) * 100),
                round(_num(x["ocp"], "过流保护", 0, 6.5) * self.i_scale), round(_num(x["opp"], "过功率保护", 0, 150) * 10),
                ohp // 60, ohp % 60, oah & 0xFFFF, oah >> 16, owh & 0xFFFF, owh >> 16,
                int(_num(x["otp"], "过温保护", 0, 120)), 1 if x["ini"] else 0]

    def read_group(self, n: int) -> dict:
        n = int(_num(n, "存储组", 0, 9))
        r = self._io(lambda b: b.read_holding(GROUP_BASE + n * GROUP_STRIDE, GROUP_LEN))
        return {"group": n, **self._group_decode(r)}

    def read_groups(self) -> list:
        return [self.read_group(n) for n in range(10)]

    def write_group(self, n: int, g: dict) -> dict:
        n = int(_num(n, "存储组", 0, 9))
        cur = self.read_group(n)
        vals = self._group_encode(g, cur)
        self._io(lambda b: b.write_multiple(GROUP_BASE + n * GROUP_STRIDE, vals))
        return self.read_group(n)

    def recall_group(self, n: int) -> dict:
        n = int(_num(n, "存储组", 0, 9))
        self._io(lambda b: b.write_single(0x1D, n))
        time.sleep(0.05)
        return self.read_status()

    def protection(self) -> dict:
        return self.read_group(0)

    def set_protection(self, d: dict) -> dict:
        """保护参数写在 M0（当前工作参数组）里。注意：先设保护再提高电压，避免立即触发过压保护。"""
        keys = ("lvp", "ovp", "ocp", "opp", "ohp_min", "oah", "owh", "otp", "ini")
        g = {k: d[k] for k in keys if k in d}
        if not g:
            raise InstrumentError("没有要修改的保护参数", "bad_request")
        return self.write_group(0, g)

    # 寄存器终端（复用调试中心的 SCPI 终端界面）-------------------------------
    def scpi(self, text: str) -> dict:
        """命令：R 地址 [数量]  读寄存器；W 地址 值 [值…]  写寄存器。地址可用 0x 十六进制。"""
        t = (text or "").strip()
        m = re.match(r"^([RrWw])\s+(\S+)(?:\s+(.+))?$", t)
        if not m:
            raise InstrumentError("寄存器终端命令：R 地址 [数量]，或 W 地址 值 [值…]，例如 R 0x00 6", "bad_request")
        try:
            addr = int(m.group(2), 0)
            rest = [int(x, 0) for x in (m.group(3) or "").split()]
        except ValueError as exc:
            raise InstrumentError("地址和数值必须是整数（可用 0x 前缀）", "bad_request") from exc
        self._log("tx", t)
        if m.group(1).upper() == "R":
            n = rest[0] if rest else 1
            vals = self._io(lambda b: b.read_holding(addr, n))
            reply = "  ".join(f"0x{addr + i:04X}={v}" for i, v in enumerate(vals))
        else:
            if not rest:
                raise InstrumentError("W 命令需要至少一个值", "bad_request")
            self._io(lambda b: b.write_single(addr, rest[0]) if len(rest) == 1 else b.write_multiple(addr, rest))
            reply = "OK"
        self._log("rx", reply)
        return {"command": t, "reply": reply}


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _num(v, name, lo, hi) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name}必须是数字", "bad_request") from exc
    if not math.isfinite(x) or x < lo or x > hi:
        raise InstrumentError(f"{name}范围 {lo:g} ~ {hi:g}", "bad_request")
    return x


# ---------------------------------------------------------------------------
# 模拟器：寄存器级模拟 + 负载模型（电阻负载 → CV/CC 自动切换、保护、计量、温升）
# ---------------------------------------------------------------------------
class SimSK120:
    def __init__(self, slave: int = 1, load_ohm: float = 10.0, vin: float = 24.0):
        self.slave = slave
        self.load_ohm = load_ohm
        self.vin = vin
        self.regs = [0] * 0x100
        r = self.regs
        r[0x00], r[0x01] = 500, 1000           # 5.00 V, 1.000 A
        r[0x14], r[0x15] = 4, 0
        r[0x16], r[0x17], r[0x18], r[0x19] = 0x7120, 71, slave, 6
        g = [500, 1000, 600, 3800, 6200, 1250, 0, 0, 0, 0, 0, 0, 95, 0]   # M0：LVP 6V OVP 38V OCP 6.2A OPP 125W
        for n in range(10):
            base = GROUP_BASE + n * GROUP_STRIDE
            r[base:base + GROUP_LEN] = list(g)
            r[base] = 330 + n * 150
        r[GROUP_BASE:GROUP_BASE + 2] = [500, 1000]
        self.temp = 25.0
        self.mah = 0.0
        self.mwh = 0.0
        self.on_since = None
        self.on_time = 0.0
        self.last_t = time.monotonic()
        self._update()

    def _update(self):
        r = self.regs
        now = time.monotonic()
        dt = min(1.0, now - self.last_t)
        self.last_t = now
        vin = self.vin + random.gauss(0, 0.01)
        on = bool(r[0x12]) and r[0x10] == 0
        vset, iset = r[0x00] / 100, r[0x01] / 1000
        from .bench import BENCH
        fx = BENCH.fixture_psu(on, vset, iset) if BENCH.fixture is not None else None
        if on and fx is not None:                 # 晶体管测试虚拟夹具
            vout, iout, cc = fx[0], fx[1], int(fx[2])
            vout = max(0.0, vout + random.gauss(0, 0.002))
            iout = max(0.0, iout + random.gauss(0, 0.0002))
        elif on:
            i_cv = vset / self.load_ohm
            if i_cv <= iset:
                vout, iout, cc = vset, i_cv, 0
            else:
                vout, iout, cc = iset * self.load_ohm, iset, 1
            vout = max(0.0, vout + random.gauss(0, 0.003))
            iout = max(0.0, iout + random.gauss(0, 0.0005))
        else:
            vout = iout = 0.0
            cc = 0
        p = vout * iout
        # 保护（M0 参数）
        lvp, ovp, ocp, opp = r[0x52] / 100, r[0x53] / 100, r[0x54] / 1000, r[0x55] / 10
        prot = 0
        if on:
            if vout > ovp:
                prot = 1
            elif iout > ocp:
                prot = 2
            elif p > opp:
                prot = 3
            elif vin < lvp:
                prot = 4
            elif self.temp > r[0x5C] > 0:
                prot = 7
        if prot:
            r[0x10], r[0x12] = prot, 0
            vout = iout = p = 0.0
        if on and not prot:
            self.mah += iout * 1000 * dt / 3600
            self.mwh += p * 1000 * dt / 3600
            self.on_time += dt
        self.temp += ((25 + p * 0.35) - self.temp) * min(1.0, dt / 20)
        mah, mwh, secs = int(self.mah), int(self.mwh), int(self.on_time)
        r[0x02], r[0x03], r[0x04], r[0x05] = round(vout * 100), round(iout * 1000), round(p * 100), round(vin * 100)
        r[0x06], r[0x07], r[0x08], r[0x09] = mah & 0xFFFF, mah >> 16, mwh & 0xFFFF, mwh >> 16
        r[0x0A], r[0x0B], r[0x0C] = secs // 3600, secs // 60 % 60, secs % 60
        r[0x0D] = round(self.temp * 10)
        r[0x0E] = round((self.temp - 2) * 10)
        r[0x11] = cc
        # M0 与当前参数同步
        r[GROUP_BASE], r[GROUP_BASE + 1] = r[0x00], r[0x01]

    def on_write(self, addr: int, vals: list):
        r = self.regs
        ro = {0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x11, 0x16, 0x17}
        for i, v in enumerate(vals):
            a = addr + i
            if a in ro:
                return 2
            if a == 0x00 and v > 3600:
                return 3
            if a == 0x01 and v > 6000:
                return 3
            r[a] = v
            if a == GROUP_BASE:
                r[0x00] = v
            elif a == GROUP_BASE + 1:
                r[0x01] = v
            elif a == 0x1D:
                if v > 9:
                    return 3
                base = GROUP_BASE + v * GROUP_STRIDE
                if v:
                    r[GROUP_BASE:GROUP_BASE + GROUP_LEN] = r[base:base + GROUP_LEN]
                r[0x00], r[0x01] = r[GROUP_BASE], r[GROUP_BASE + 1]
        self._update()
        return 0

    def handle(self, frame: bytes) -> bytes | None:
        self._update()
        return handle_request(frame, self.slave, self.regs, self.on_write)


class LoopbackPort:
    """模拟器端口：写入一帧请求，读出模拟器的应答（与真实串口相同的字节流）。"""

    def __init__(self, sim: SimSK120):
        self.sim = sim
        self.buf = b""

    def describe(self) -> str:
        return "模拟器"

    def write(self, data: bytes):
        resp = self.sim.handle(data)
        if resp:
            self.buf += resp

    def read(self, n: int, deadline: float) -> bytes:
        if len(self.buf) < n:
            raise TransportTimeout("模拟器无应答")
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def flush_input(self):
        self.buf = b""

    def close(self):
        pass


__all__ = ["SK120", "SimSK120", "LoopbackPort", "PROTECT_TEXT", "frame_length"]
