"""固纬 GW Instek GPD-3303S 三路线性直流电源驱动（USB 虚拟串口，文本命令）。

规格（GPD-X303S 用户手册 第 28–30、43–52 页）：
  CH1 / CH2  0–32 V / 0–3.2 A，设定分辨率 1 mV / 1 mA，可设独立 / 串联跟踪 / 并联跟踪
  CH3        2.5 / 3.3 / 5 V 固定档、3 A，只能在面板上选档，远程既不能设定也不能回读

通信：后面板 USB 口（Linux 下一般是 /dev/ttyACM*），8N1、无流控，波特率 9600（出厂）/ 57600 / 115200。
命令以 LF（或 CR LF）结尾，不区分大小写，设备不回显；设定命令没有应答，出错只能用 ERR? 查。
每条命令响应时间至少 10 ms。接上 USB 后面板自动锁定（LOCK 灯亮），LOCAL 命令或面板 LOCK 键交还面板。

  ISET<X>:<NR2>  ISET<X>?   设定 / 读取限流（X = 1、2）
  VSET<X>:<NR2>  VSET<X>?   设定 / 读取电压
  IOUT<X>?  VOUT<X>?        实际输出电流 / 电压
  TRACK<0|1|2>              独立 / 串联 / 并联
  BEEP<0|1>  OUT<0|1>       蜂鸣器；输出开关（三路一起开关，不能单独开某一路）
  STATUS?                   8 位字符串，左起第 1 个字符是 bit0：
                              bit0 CH1、bit1 CH2：0=CC 1=CV
                              bit2,3 跟踪：01 独立 11 串联 10 并联
                              bit4 蜂鸣器  bit5 输出  bit6,7 波特率：00 115200 01 57600 10 9600
  *IDN?                     "GW INSTEK,GPD-3303S,SN:xxxxxxxx,Vx.xx"
  RCL<1-4>  SAV<1-4>        调用 / 保存面板设置（存储内容不能远程读出）
  ERR?  HELP?  BAUD<0|1|2>  LOCAL  REMOTE

STATUS? 字符顺序与 libsigrok gwinstek-gpd 驱动一致（sscanf 逐字符读 cc_cv_ch1、cc_cv_ch2、track1、track2、
beep、output、baud1、baud2）。旧固件（< 2.00）的 STATUS? 格式不同，这里只取其中的 0/1 字符尽量解析。

GPD-3303S 没有可远程设置的过压 / 过流保护，存储组只能整组保存 / 调用，所以这些接口与 SK120 不同。

单路软件开关：GPD-3303S 的 OUT 同时开关三路。这里把某一路的设定改成 0 V / 0 A 来模拟“关”这一路，
原设定记在 data/gpd3303s_soft_off.json，“开”时写回。注意：这只是输出 0 V，端子并没有断开；
线性电源不能吸收电流，关断后电压靠负载 / 机内泄放下降，轻载时会慢。跟踪模式下不能单独关某一路。
"""

from __future__ import annotations

import json
import math
import random
import re
import termios
import threading
import time
from collections import deque
from pathlib import Path

from .base import InstrumentError
from .transport import SerialTransport, TransportError, TransportTimeout

V_MAX, I_MAX = 32.0, 3.2
P_MAX = V_MAX * I_MAX
CHANNELS = (1, 2)
BAUDS = (9600, 57600, 115200)
STATUS_BAUD = {"00": 115200, "01": 57600, "10": 9600}
TRACK_BITS = {"01": "indep", "11": "series", "10": "parallel"}
TRACK_CODE = {"indep": 0, "series": 1, "parallel": 2}
TRACK_TEXT = {"indep": "独立", "series": "串联跟踪", "parallel": "并联跟踪"}
MEMORIES = (1, 2, 3, 4)
HISTORY_LEN = 1800
SOFT_OFF_FILE = "gpd3303s_soft_off.json"
LOCAL_MODE_FILE = "gpd3303s_local.json"
SEQ_MAX_DELAY = 5.0
CMD_GAP = 0.015                # 手册：每条命令响应时间至少 10 ms
LOCAL_SETTLE = 0.05            # 发完 LOCAL 后留出固件处理时间，确保面板 LOCK 熄灭再关串口
NUM_RE = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?")

MODEL_OPTIONS = [{"value": "sk120", "label": "XY-SK120（串口 Modbus）"},
                 {"value": "gpd3303s", "label": "固纬 GPD-3303S（USB 虚拟串口）"}]


def model_field() -> dict:
    return {"key": "model", "label": "电源型号", "for": "serial,sim", "options": MODEL_OPTIONS,
            "hint": "换型号后保存会按新型号重新连接"}


class GPDError(InstrumentError):
    def __init__(self, message: str, code: str = "io_error"):
        super().__init__(message, code)


# ---------------------------------------------------------------------------
# 行端口：真实串口 / 模拟器
# ---------------------------------------------------------------------------
class LinePort:
    """按行收发：应答以 CR 或 LF 结尾（libsigrok 也两者都认），空行跳过。"""

    def __init__(self, path: str, baud: int, timeout: float = 0.5):
        self.t = SerialTransport(path, baud, timeout=timeout, write_delay=CMD_GAP)
        self.baud = baud
        self.buf = b""

    def describe(self) -> str:
        return self.t.describe()

    def write_line(self, text: str):
        self.t.write(text)            # 自动补 \n，并按 CMD_GAP 控制命令间隔

    def read_line(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while True:
            self.buf = self.buf.lstrip(b"\r\n")
            m = re.search(rb"[\r\n]", self.buf)
            if m:
                line, self.buf = self.buf[:m.start()], self.buf[m.end():]
                self.t._last_io = time.monotonic()
                return line.decode("ascii", "replace").strip()
            self.buf += self.t._recv(4096, deadline)

    def flush_input(self):
        self.buf = b""
        try:
            termios.tcflush(self.t.fd, termios.TCIFLUSH)
        except termios.error:
            pass

    def drain(self):
        """等待内核串口发送缓冲全部刷出到硬件。"""
        try:
            termios.tcdrain(self.t.fd)
        except termios.error:
            pass

    def close(self):
        self.t.close()


class SimLinePort:
    def __init__(self, sim: "SimGPD3303S"):
        self.sim = sim
        self.lines: deque = deque()
        self.baud = 9600

    def describe(self) -> str:
        return "模拟器"

    def write_line(self, text: str):
        for part in re.split(r"[\r\n]+", text):
            if part.strip():
                self.lines.extend(self.sim.handle(part.strip()))

    def read_line(self, timeout: float) -> str:
        if not self.lines:
            raise TransportTimeout("模拟器无应答")
        return self.lines.popleft()

    def flush_input(self):
        self.lines.clear()

    def drain(self):
        pass

    def close(self):
        pass


# ---------------------------------------------------------------------------
# 驱动
# ---------------------------------------------------------------------------
class GPD3303S:
    kind = "psu"
    family = "gpd"
    vendor = "固纬 GW Instek"
    model = "GPD-3303S"
    title = "电源"
    conn_types = ("serial", "sim")
    v_max, i_max, p_max = V_MAX, I_MAX, P_MAX

    def __init__(self, dev_id="psu", conn=None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.conn = {"model": "gpd3303s", "type": "serial", "serial_path": "", "baud": 9600, "channel": 1,
                     "autoconnect": True}
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        self.conn["model"] = "gpd3303s"
        if self.conn["type"] not in self.conn_types:
            self.conn["type"] = "serial"
        if int(self.conn.get("channel") or 1) not in CHANNELS:
            self.conn["channel"] = 1
        self.state, self.message = "offline", "未连接"
        self.idn, self.warning = "", ""
        self.connected_at = None
        self.next_retry = 0.0
        self.fail_count = 0
        self.user_disconnected = False
        self.local_mode = False
        self.port = None
        self.last: dict | None = None
        self.history: deque = deque(maxlen=HISTORY_LEN)
        self.console: deque = deque(maxlen=300)
        self._console_seq = 0
        self.sim = None
        self.data_dir = None                # 由调试中心设置；软件关断与面板释放记录存在这里
        self.soft_off: dict[int, dict] = {}  # 通道 → 关断前的 {"vset", "iset"}

    # -- 通用接口 ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.state == "online" and self.port is not None

    @property
    def channel(self) -> int:
        return 2 if int(self.conn.get("channel") or 1) == 2 else 1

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
                raise InstrumentError("串口路径应形如 /dev/ttyACM0", "bad_request")
            new["serial_path"] = p
        try:
            if conn.get("baud") not in (None, ""):
                b = int(conn["baud"])
                if b not in BAUDS:
                    raise InstrumentError("GPD-3303S 只支持 9600 / 57600 / 115200 波特", "bad_request")
                new["baud"] = b
            if conn.get("channel") not in (None, ""):
                c = int(conn["channel"])
                if c not in CHANNELS:
                    raise InstrumentError("主通道只能是 CH1 或 CH2", "bad_request")
                new["channel"] = c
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
            self.local_mode = False
            self._save_local_mode(False)
            self._set_state("connecting", "正在连接…")
            try:
                if self.conn["type"] == "sim":
                    self.sim = self.sim or SimGPD3303S()
                    self.sim.fixture_ch = self.channel
                    self.port = SimLinePort(self.sim)
                    self.idn = self._identify()
                else:
                    if not self.conn.get("serial_path"):
                        raise InstrumentError("请在连接设置里选择 GPD-3303S 的 USB 串口（一般是 /dev/ttyACM0）",
                                              "connect_failed")
                    self.idn = self._open_any_baud()
                self._load_soft_off()
                self.read_status(emit=False)
            except (InstrumentError, TransportError, OSError) as exc:
                self._close()
                self.fail_count += 1
                self.next_retry = time.monotonic() + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self._set_state("error", str(exc))
                raise InstrumentError(str(exc), "connect_failed") from exc
            self.fail_count = 0
            self.connected_at = time.time()
            via = "模拟器" if self.conn["type"] == "sim" else f"串口 {self.conn['serial_path']} @ {self.port.baud}"
            self._set_state("online", f"已连接（{via}）")
            return self.status()

    def _open_any_baud(self) -> str:
        """先试设置里的波特率，不通再依次试 9600 / 57600 / 115200（与 libsigrok 一致）。"""
        first = int(self.conn.get("baud") or 9600)
        errors = []
        for baud in [first] + [b for b in BAUDS if b != first]:
            try:
                self.port = LinePort(self.conn["serial_path"], baud)
            except TransportError as exc:
                raise InstrumentError(str(exc), "connect_failed") from exc
            try:
                idn = self._identify()
            except InstrumentError as exc:
                errors.append(f"{baud}: {exc}")
                self._close()
                continue
            if baud != first:
                self.conn["baud"] = baud
                self.warning = f"设置里是 {first} 波特，实际以 {baud} 波特连上，已改用 {baud}"
            else:
                self.warning = ""
            return idn
        raise InstrumentError("GPD-3303S 无应答（已试 9600 / 57600 / 115200 波特）。请确认 USB 线接在后面板、"
                              "选对了 /dev/ttyACM*", "connect_failed")

    def _identify(self) -> str:
        port = self.port
        reply = ""
        # 第一条可能被残留半条命令吃掉（返回 Invalid Character）；
        # 若此前发过 LOCAL，实机需先发 REMOTE 唤醒远程串口（约需 0.5 s）才会响应 *IDN?
        for attempt in range(3):
            port.flush_input()
            if attempt == 1 and not reply:
                port.write_line("REMOTE")
                self._log("tx", "REMOTE")
                port.drain()
                if self.conn.get("type") != "sim":
                    time.sleep(0.5)
                port.flush_input()
            port.write_line("*IDN?")
            self._log("tx", "*IDN?")
            try:
                reply = port.read_line(0.5)
            except TransportTimeout:
                continue
            self._log("rx", reply)
            if reply.upper().startswith("GW INSTEK"):
                break
        else:
            raise InstrumentError("没有收到 *IDN? 应答" if not reply else f"不是固纬电源：{reply}", "connect_failed")
        parts = [p.strip() for p in reply.split(",")]
        model = parts[1] if len(parts) > 1 else "?"
        if "3303" not in model.replace(" ", ""):
            self.warning = f"识别到 {model}，按 GPD-3303S 的 CH1/CH2 命令控制，未针对该型号验证"
        port.flush_input()
        return reply

    def _close(self):
        p, self.port = self.port, None
        if p is not None:
            try:
                p.close()
            except Exception:  # noqa: BLE001
                pass

    def _send_local(self, port):
        """可靠发送 LOCAL：刷掉残留输入、等待发送缓冲排空，并留足固件解锁时间。"""
        port.flush_input()
        port.write_line("LOCAL")
        self._log("tx", "LOCAL")
        port.drain()
        if self.conn.get("type") != "sim":
            time.sleep(LOCAL_SETTLE)

    def _local_path(self) -> Path | None:
        return Path(self.data_dir) / LOCAL_MODE_FILE if self.data_dir else None

    def restore_state(self):
        """启动时按上次设置恢复面板释放状态，避免自动连接静默锁死面板。"""
        p = self._local_path()
        if p is None or self.conn.get("type") == "sim":
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return
        if isinstance(data, dict) and data.get("local_mode"):
            with self.lock:
                self.local_mode = True
                self.state = "local"
                self.message = "已交还面板控制（按上次设置保持释放）"

    def _save_local_mode(self, enabled: bool):
        p = self._local_path()
        if p is None or self.conn.get("type") == "sim":
            return
        try:
            if enabled:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                tmp.write_text(json.dumps({"local_mode": True}), encoding="utf-8")
                tmp.replace(p)
            else:
                p.unlink(missing_ok=True)
        except OSError:
            pass

    def release_to_local(self) -> dict | None:
        """发送 LOCAL 解除面板锁定、关闭串口彻底释放占用，并暂停后台轮询。"""
        with self.lock:
            if self.port is not None:
                try:
                    self._send_local(self.port)
                except (TransportError, OSError):
                    pass
                self._close()
            elif not self.local_mode and not self.online:
                raise InstrumentError("电源未连接", "offline")
            self.local_mode = True
            self.user_disconnected = False
            self._save_local_mode(True)
            if self.last is not None:
                self.last = dict(self.last, local_mode=True)
            self._set_state("local", "已交还面板控制（串口已释放，暂停轮询）")
            if self.last is not None:
                self.emit("psu_status", self.last)
            return self.last

    def resume_remote(self) -> dict:
        """重新打开串口并恢复上位机控制与状态轮询。"""
        with self.lock:
            self.local_mode = False
            self._save_local_mode(False)
            if not self.online:
                self.connect()
                if self.last is not None:
                    self.emit("psu_status", self.last)
                return self.last
            return self.read_status()

    def disconnect(self, user=True):
        with self.lock:
            if self.port is not None:
                try:
                    self._send_local(self.port)          # 交还面板并等待发送完成
                except (TransportError, OSError):
                    pass
            self._close()
            self.user_disconnected = user
            if user:
                self.local_mode = False
                self._save_local_mode(False)
            self._set_state("offline", "已断开" if user else "未连接")

    def status(self) -> dict:
        last = self.last or {}
        reading = None
        if last and self.online:
            reading = "  ".join(f"CH{c['ch']} {c['vout']:.3f} V {c['iout']:.3f} A" for c in last.get("channels", []))
        return {
            "id": self.id, "kind": self.kind, "family": self.family, "vendor": self.vendor, "model": self.model,
            "title": self.title, "state": self.state, "message": self.message, "idn": self.idn,
            "warning": self.warning, "conn": dict(self.conn), "conn_types": list(self.conn_types),
            "connected_at": self.connected_at, "sim": self.conn.get("type") == "sim",
            "limits": {"voltage": self.v_max, "current": self.i_max, "power": self.p_max},
            "conn_fields": [
                model_field(),
                {"key": "channel", "label": "主通道", "for": "serial,sim",
                 "options": [{"value": "1", "label": "CH1"}, {"value": "2", "label": "CH2"}],
                 "hint": "可编程输出、联合测量、晶体管测试用这一路；串联 / 并联跟踪时总是写 CH1"},
                {"note": "GPD-3303S 出厂 9600 波特；连不上时会自动再试 57600 / 115200。", "for": "serial"},
            ],
            "extra": {"reading": reading, "output": last.get("output"), "mode": last.get("mode"),
                      "local_mode": self.local_mode},
        }

    # -- 收发 -------------------------------------------------------------
    def _port(self):
        if self.local_mode or self.state == "local":
            raise InstrumentError("电源已交还面板操作，请先点击「恢复控制」", "local_mode")
        if not self.online and self.state != "connecting":
            raise InstrumentError("电源未连接", "offline")
        return self.port

    def _io(self, fn):
        with self.lock:
            port = self._port()
            try:
                return fn(port)
            except (TransportError, OSError) as exc:
                self.fail_count += 1
                if self.fail_count >= 3 or not isinstance(exc, TransportTimeout):
                    self._close()
                    self.next_retry = time.monotonic() + 3.0
                    self._set_state("error", f"通信中断：{exc}")
                code = "timeout" if isinstance(exc, TransportTimeout) else "io_error"
                raise GPDError(f"电源无应答：{exc}" if code == "timeout" else f"串口错误：{exc}", code) from exc

    def _send(self, *cmds: str):
        def run(p):
            for c in cmds:
                p.write_line(c)
        self._io(run)

    def _query(self, cmd: str) -> str:
        def run(p):
            p.write_line(cmd)
            return p.read_line(0.5)
        return self._io(run)

    def _num(self, cmd: str) -> float:
        reply = self._query(cmd)
        m = NUM_RE.search(reply)
        if not m:
            raise GPDError(f"{cmd} 应答无法解析：{reply!r}", "bad_reply")
        return float(m.group(0))

    # -- 状态 -------------------------------------------------------------
    def _track_ch(self, track: str) -> int:
        """跟踪模式下 CH2 跟随 CH1，写 CH2 会报 Command not allowed，所以统一写 CH1。"""
        return 1 if track in ("series", "parallel") else self.channel

    def read_status(self, emit: bool = True) -> dict:
        with self.lock:
            sbits = parse_status(self._query("STATUS?"))
            chans = []
            for ch in CHANNELS:
                vset, iset = self._num(f"VSET{ch}?"), self._num(f"ISET{ch}?")
                vout, iout = self._num(f"VOUT{ch}?"), self._num(f"IOUT{ch}?")
                saved = self.soft_off.get(ch)
                if saved and (vset > 0.0005 or iset > 0.0005):
                    # 面板上改过设定（或调用了存储组）：这一路已不再是软件关断
                    self.soft_off.pop(ch, None)
                    self._save_soft_off()
                    self.warning = f"CH{ch} 的设定在电源上被改动，已退出软件关断"
                    saved = None
                chans.append({"ch": ch, "vset": vset, "iset": iset, "vout": vout, "iout": iout,
                              "power": round(vout * iout, 4), "mode": sbits["modes"][ch - 1],
                              "enabled": saved is None, "saved": dict(saved) if saved else None})
            self.fail_count = 0
        main = chans[self._track_ch(sbits["track"]) - 1]
        track = sbits["track"]
        if track == "series":
            combined = {"vout": chans[0]["vout"] + chans[1]["vout"], "iout": chans[0]["iout"],
                        "vset": chans[0]["vset"] * 2, "iset": chans[0]["iset"]}
        elif track == "parallel":
            combined = {"vout": chans[0]["vout"], "iout": chans[0]["iout"] + chans[1]["iout"],
                        "vset": chans[0]["vset"], "iset": chans[0]["iset"] * 2}
        else:
            combined = None
        if combined:
            combined["power"] = round(combined["vout"] * combined["iout"], 4)
        st = {
            "t": time.time(), "family": self.family, "channel": main["ch"],
            "vset": main["vset"], "iset": main["iset"], "vout": main["vout"], "iout": main["iout"],
            "power": main["power"], "mode": main["mode"], "output": sbits["output"],
            "protect": 0, "protect_text": "正常", "channels": chans, "track": track,
            "track_text": TRACK_TEXT.get(track, track), "combined": combined, "beep": sbits["beep"],
            "buzzer": sbits["beep"], "baud": sbits["baud"], "status_bits": sbits["raw"],
            "main_enabled": main["enabled"], "local_mode": False,
        }
        self.last = st
        self.history.append((st["t"], chans[0]["vout"], chans[0]["iout"], chans[0]["power"],
                             chans[1]["vout"], chans[1]["iout"], chans[1]["power"]))
        if emit:
            self.emit("psu_status", st)
        return st

    def poll(self):
        if self.online and not self.local_mode:
            try:
                self.read_status()
            except InstrumentError:
                pass

    def history_since(self, seconds: float = 300) -> list:
        cut = time.time() - seconds
        with self.lock:
            return [h for h in self.history if h[0] >= cut]

    # -- 设定 -------------------------------------------------------------
    def _ch(self, ch) -> int:
        if ch in (None, ""):
            track = (self.last or {}).get("track", "indep")
            return self._track_ch(track)
        try:
            c = int(ch)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("通道只能是 1 或 2", "bad_request") from exc
        if c not in CHANNELS:
            raise InstrumentError("GPD-3303S 只有 CH1、CH2 能远程设定（CH3 只能在面板选 2.5/3.3/5 V）", "bad_request")
        if c == 2 and (self.last or {}).get("track") in ("series", "parallel"):
            raise InstrumentError("串联 / 并联跟踪模式下 CH2 跟随 CH1，请设定 CH1", "bad_request")
        return c

    def _guard(self, c: int):
        """自动化（联合测量 / 可编程输出）写设定前检查：软件关断的通道不允许被悄悄打开。"""
        if c in self.soft_off:
            raise InstrumentError(f"CH{c} 处于软件关断（0 V），请先在电源页打开这一路", "soft_off")

    def check_automation(self):
        """可编程输出、联合测量启动前调用。"""
        if self.local_mode or self.state == "local":
            raise InstrumentError("电源已交还面板操作，请先点击「恢复控制」", "local_mode")
        track = (self.last or {}).get("track", "indep")
        self._guard(self._track_ch(track))

    def set_voltage(self, v: float, ch=None):
        c = self._ch(ch)
        self._guard(c)
        v = _num(v, "电压", 0.0, V_MAX)
        self._send(f"VSET{c}:{v:.3f}")
        return self.read_status()

    def set_current(self, a: float, ch=None):
        c = self._ch(ch)
        self._guard(c)
        a = _num(a, "电流", 0.0, I_MAX)
        self._send(f"ISET{c}:{a:.3f}")
        return self.read_status()

    def set_channel(self, ch, voltage=None, current=None):
        """页面手动设定。软件关断中的通道只更新记下的设定值，打开时再写入。"""
        c = self._ch(ch)
        if voltage is None and current is None:
            raise InstrumentError("请给出 voltage 或 current", "bad_request")
        with self.lock:
            if c in self.soft_off:
                saved = self.soft_off[c]
                if voltage is not None:
                    saved["vset"] = round(_num(voltage, "电压", 0.0, V_MAX), 3)
                if current is not None:
                    saved["iset"] = round(_num(current, "电流", 0.0, I_MAX), 3)
                self._save_soft_off()
                return self.read_status()
        cmds = []
        if current is not None:
            cmds.append(f"ISET{c}:{_num(current, '电流', 0.0, I_MAX):.3f}")
        if voltage is not None:
            cmds.append(f"VSET{c}:{_num(voltage, '电压', 0.0, V_MAX):.3f}")
        if not cmds:
            raise InstrumentError("请给出 voltage 或 current", "bad_request")
        self._send(*cmds)
        return self.read_status()

    def write_setpoints(self, v: float | None = None, a: float | None = None):
        """可编程输出用：只写主通道设定，不回读。"""
        c = self._ch(None)
        self._guard(c)
        cmds = []
        if a is not None:
            cmds.append(f"ISET{c}:{_num(a, '电流', 0.0, I_MAX):.3f}")
        if v is not None:
            cmds.append(f"VSET{c}:{_num(v, '电压', 0.0, V_MAX):.3f}")
        if cmds:
            self._send(*cmds)

    def set_output(self, on: bool):
        self._send("OUT1" if on else "OUT0")
        return self.read_status()

    def clear_protect(self):
        return self.read_status()          # 没有可清除的保护状态

    def set_track(self, mode) -> dict:
        m = str(mode).lower()
        code = TRACK_CODE.get(m, None)
        if code is None and m in ("0", "1", "2"):
            code = int(m)
        if code is None:
            raise InstrumentError("跟踪模式只能是 indep / series / parallel", "bad_request")
        if code and self.soft_off:
            chs = "、".join(f"CH{c}" for c in sorted(self.soft_off))
            raise InstrumentError(f"{chs} 处于软件关断，请先打开再切换到跟踪模式", "bad_request")
        self._send(f"TRACK{code}")
        time.sleep(0.05)
        return self.read_status()

    def set_misc(self, d: dict):
        if d.get("remote"):
            st = self.resume_remote()
            rest = {k: v for k, v in d.items() if k != "remote"}
            return self.set_misc(rest) if rest else st
        cmds = []
        beep = d.get("beep", d.get("buzzer"))
        if beep is not None:
            cmds.append("BEEP1" if beep else "BEEP0")
        if "track" in d:
            st = self._then(cmds, lambda: self.set_track(d["track"]))
            return self.release_to_local() if d.get("local") else st
        if d.get("local"):
            if cmds:
                self._send(*cmds)
            return self.release_to_local()
        if not cmds:
            raise InstrumentError("没有要修改的设置", "bad_request")
        self._send(*cmds)
        return self.read_status()

    def _then(self, cmds, fn):
        if cmds:
            self._send(*cmds)
        return fn()

    # 保护 / 存储组：GPD-3303S 不支持远程保护参数，存储组只能整组保存 / 调用 -------------
    def protection(self) -> dict:
        return {"supported": False, "note": "GPD-3303S 没有可远程设置的过压 / 过流保护，限流即为电流保护"}

    def set_protection(self, d: dict) -> dict:
        raise InstrumentError("GPD-3303S 不支持远程设置保护参数", "unsupported")

    def read_groups(self) -> list:
        return [{"group": n, "readable": False} for n in MEMORIES]

    def write_group(self, n: int, g: dict | None = None) -> dict:
        """SAV n：把当前面板设置（两路电压 / 限流、跟踪模式等）存入存储 n。"""
        n = _mem(n)
        self._send(f"SAV{n}")
        return {"group": n, "readable": False}

    def recall_group(self, n: int) -> dict:
        n = _mem(n)
        self._send(f"RCL{n}")
        if self.soft_off:                    # 调用存储会覆盖两路设定，软件关断随之失效
            self.soft_off.clear()
            self._save_soft_off()
        time.sleep(0.1)
        return self.read_status()

    # 单路软件开关 / 上下电时序 ------------------------------------------------
    def _soft_path(self) -> Path | None:
        return Path(self.data_dir) / SOFT_OFF_FILE if self.data_dir else None

    def _load_soft_off(self):
        p = self._soft_path()
        self.soft_off = {}
        if p is None or self.conn.get("type") == "sim":
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            for k, v in (data or {}).items():
                if int(k) in CHANNELS and isinstance(v, dict):
                    self.soft_off[int(k)] = {"vset": float(v["vset"]), "iset": float(v["iset"])}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            self.soft_off = {}

    def _save_soft_off(self):
        p = self._soft_path()
        if p is None or self.conn.get("type") == "sim":
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({str(k): v for k, v in self.soft_off.items()}), encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def _enable_cmds(self, c: int, on: bool) -> list:
        """返回要发的命令并更新记录（调用方持锁）。"""
        if on:
            saved = self.soft_off.get(c)       # 写入成功后由调用方删除记录
            if not saved:
                return []
            return [f"ISET{c}:{saved['iset']:.3f}", f"VSET{c}:{saved['vset']:.3f}"]
        if c in self.soft_off:
            return []
        vset, iset = self._num(f"VSET{c}?"), self._num(f"ISET{c}?")
        self.soft_off[c] = {"vset": round(vset, 3), "iset": round(iset, 3)}
        return [f"VSET{c}:0.000", f"ISET{c}:0.000"]

    def _check_indep(self):
        st = self.last or self.read_status(emit=False)
        if st.get("track") in ("series", "parallel"):
            raise InstrumentError("串联 / 并联跟踪模式下两路联动，不能单独开关某一路", "bad_request")

    def set_channel_enable(self, ch, on: bool, emit: bool = True) -> dict:
        """软件开关某一路：关 = 记下设定并写 0 V / 0 A；开 = 写回记下的设定（先限流后电压）。"""
        try:
            c = int(ch)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("通道只能是 1 或 2", "bad_request") from exc
        if c not in CHANNELS:
            raise InstrumentError("只有 CH1、CH2 能软件开关（CH3 不能远程控制）", "bad_request")
        with self.lock:
            self._check_indep()
            cmds = self._enable_cmds(c, bool(on))
            try:
                if cmds:
                    self._send(*cmds)
                if on:
                    self.soft_off.pop(c, None)
            finally:
                self._save_soft_off()
            return self.read_status(emit=emit)

    def run_sequence(self, on: bool, order, delay: float, master: bool = True) -> dict:
        """上电：先把所列通道软件关断 → （可选）打开总输出 → 按顺序逐路打开，每路间隔 delay 秒。
        下电：按顺序逐路软件关断，每路间隔 delay 秒 → （可选）关闭总输出。"""
        try:
            order = [int(x) for x in (order or [])]
        except (TypeError, ValueError) as exc:
            raise InstrumentError("通道顺序只能包含 1、2", "bad_request") from exc
        if not order or len(set(order)) != len(order) or any(c not in CHANNELS for c in order):
            raise InstrumentError("通道顺序只能包含 1、2，且不重复", "bad_request")
        delay = _num(delay, "间隔", 0.0, SEQ_MAX_DELAY)
        self._check_indep()
        if on:
            with self.lock:
                cmds = [x for c in order for x in self._enable_cmds(c, False)]
                if master:
                    cmds.append("OUT1")
                self._save_soft_off()
                self._send(*cmds)
            for k, c in enumerate(order):
                if k:
                    time.sleep(delay)
                self.set_channel_enable(c, True, emit=False)
        else:
            for k, c in enumerate(order):
                if k:
                    time.sleep(delay)
                self.set_channel_enable(c, False, emit=False)
            if master:
                time.sleep(delay)
                self._send("OUT0")
        return self.read_status()

    def read_error(self) -> str:
        return self._query("ERR?")

    # 文本终端 ------------------------------------------------------------
    def scpi(self, text: str) -> dict:
        t = (text or "").strip()
        if not t:
            raise InstrumentError("请输入命令，例如 *IDN?、STATUS?、VOUT1?、HELP?", "bad_request")
        if len(t) > 15:
            raise InstrumentError("GPD-3303S 单条命令不能超过 15 个字符", "bad_request")
        self._log("tx", t)

        def run(p):
            p.write_line(t)
            if "?" not in t:
                return "OK（设定命令无应答，出错可发 ERR? 查看）"
            lines = [p.read_line(1.0)]
            while True:                      # HELP? 等多行应答：读到空闲为止
                try:
                    lines.append(p.read_line(0.15))
                except TransportTimeout:
                    break
            return "\n".join(lines)
        reply = self._io(run)
        self._log("rx", reply)
        return {"command": t, "reply": reply}


def parse_status(reply: str) -> dict:
    bits = re.sub(r"[^01]", "", reply or "")
    if len(bits) < 6:
        raise GPDError(f"STATUS? 应答无法解析：{reply!r}", "bad_reply")
    bits = bits.ljust(8, "0")
    return {"raw": bits[:8],
            "modes": ["CV" if bits[0] == "1" else "CC", "CV" if bits[1] == "1" else "CC"],
            "track": TRACK_BITS.get(bits[2:4], "indep"), "beep": bits[4] == "1", "output": bits[5] == "1",
            "baud": STATUS_BAUD.get(bits[6:8])}


def _mem(n) -> int:
    try:
        n = int(n)
    except (TypeError, ValueError) as exc:
        raise InstrumentError("存储编号必须是 1–4", "bad_request") from exc
    if n not in MEMORIES:
        raise InstrumentError("GPD-3303S 存储编号 1–4", "bad_request")
    return n


def _num(v, name, lo, hi) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name}必须是数字", "bad_request") from exc
    if not math.isfinite(x) or x < lo or x > hi:
        raise InstrumentError(f"{name}范围 {lo:g} ~ {hi:g}", "bad_request")
    return x


# ---------------------------------------------------------------------------
# 模拟器：命令级模拟 + 每路电阻负载（CV/CC 自动切换）、跟踪模式
# ---------------------------------------------------------------------------
class SimGPD3303S:
    def __init__(self, load_ohm=(10.0, 20.0)):
        self.load = list(load_ohm)
        self.vset = [5.0, 12.0]
        self.iset = [1.0, 0.5]
        self.track = 0
        self.beep = True
        self.output = False
        self.baud = 9600
        self.mem = {n: None for n in MEMORIES}
        self.err = "No Error."
        self.fixture_ch = 1
        self.remote = False

    def _solve(self):
        """返回每路 (vout, iout, cv)。主通道接晶体管测试虚拟夹具时由夹具给出读数。"""
        from .bench import BENCH
        out = []
        for k in range(2):
            vs, il = self.vset[k], self.iset[k]
            if self.track and k == 1:
                vs, il = self.vset[0], self.iset[0]
            fx = None
            if BENCH.fixture is not None and k + 1 == self.fixture_ch:
                fx = BENCH.fixture_psu(self.output, vs, il)
            if not self.output:
                out.append((0.0, 0.0, True))
            elif fx is not None:
                out.append((max(0.0, fx[0] + random.gauss(0, 0.001)), max(0.0, fx[1] + random.gauss(0, 0.0002)),
                            not fx[2]))
            else:
                r = self.load[k]
                i_cv = vs / r
                v, i, cv = (vs, i_cv, True) if i_cv <= il else (il * r, il, False)
                out.append((max(0.0, v + random.gauss(0, 0.001)), max(0.0, i + random.gauss(0, 0.0003)), cv))
        return out

    def status(self) -> str:
        sol = self._solve()
        track = {0: "01", 1: "11", 2: "10"}[self.track]
        baud = {115200: "00", 57600: "01", 9600: "10"}[self.baud]
        return (("1" if sol[0][2] else "0") + ("1" if sol[1][2] else "0") + track + ("1" if self.beep else "0")
                + ("1" if self.output else "0") + baud)

    def handle(self, cmd: str) -> list:
        c = cmd.upper().replace(" ", "")
        if c == "LOCAL":
            self.remote = False
            return []
        self.remote = True
        if c == "REMOTE":
            return []
        if len(c) > 15:
            self.err = "Program mnemonic too long"
            return []
        m = re.fullmatch(r"([VI])SET([12])(?::(.*)|(\?))", c)
        if m:
            k = int(m.group(2)) - 1
            arr = self.vset if m.group(1) == "V" else self.iset
            if m.group(4):
                return [f"{arr[k]:.3f}"]
            if self.track and k == 1:
                self.err = "Command not allowed"
                return []
            try:
                x = float(m.group(3))
            except (TypeError, ValueError):
                self.err = "Missing parameter" if not m.group(3) else "Invalid character"
                return []
            if not 0 <= x <= (V_MAX if m.group(1) == "V" else I_MAX):
                self.err = "Data out of range"
                return []
            arr[k] = round(x, 3)
            return []
        m = re.fullmatch(r"([VI])OUT([12])\?", c)
        if m:
            v, i, _ = self._solve()[int(m.group(2)) - 1]
            return [f"{v:.3f}" if m.group(1) == "V" else f"{i:.3f}"]
        if c == "STATUS?":
            return [self.status()]
        if c == "*IDN?":
            return ["GW INSTEK,GPD-3303S,SN:SIM00001,V2.12"]
        if c == "ERR?":
            e, self.err = self.err, "No Error."
            return [e]
        if c == "HELP?":
            return ["ISET<X>:<NR2> Sets the value of current.", "VSET<X>:<NR2> Sets the value of voltage."]
        m = re.fullmatch(r"(TRACK|BEEP|OUT|RCL|SAV|BAUD)(\d)", c)
        if m:
            cmd_, n = m.group(1), int(m.group(2))
            if cmd_ == "TRACK" and n in (0, 1, 2):
                self.track = n
            elif cmd_ == "BEEP" and n in (0, 1):
                self.beep = bool(n)
            elif cmd_ == "OUT" and n in (0, 1):
                self.output = bool(n)
            elif cmd_ == "SAV" and n in MEMORIES:
                self.mem[n] = (list(self.vset), list(self.iset), self.track)
            elif cmd_ == "RCL" and n in MEMORIES:
                if self.mem[n]:
                    self.vset, self.iset, self.track = list(self.mem[n][0]), list(self.mem[n][1]), self.mem[n][2]
                self.output = False
            elif cmd_ == "BAUD" and n in (0, 1, 2):
                self.baud = {0: 115200, 1: 57600, 2: 9600}[n]
            else:
                self.err = "Data out of range"
            return []
        self.err = "Undefined header"
        return []


__all__ = ["GPD3303S", "SimGPD3303S", "parse_status", "model_field", "MODEL_OPTIONS"]
