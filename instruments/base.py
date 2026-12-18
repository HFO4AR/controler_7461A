"""仪器基类：连接管理、命令串行化、SCPI 终端日志、状态事件。"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque

from .transport import (BAUD_RATES, SerialTransport, SocketTransport, TransportError,
                        TransportTimeout, UsbtmcTransport, find_usbtmc, parse_host, resolve_usbtmc)

LOG = logging.getLogger("instruments")

CONN_TYPES = ("lan", "usb", "sim")      # 子类可加 "serial"


class InstrumentError(Exception):
    """仪器操作失败（给界面看的中文信息）。"""

    def __init__(self, message: str, code: str = "device_error"):
        super().__init__(message)
        self.code = code


class Offline(InstrumentError):
    def __init__(self, message: str = "设备未连接"):
        super().__init__(message, "offline")


class Instrument:
    """所有 SCPI 仪器的公共部分。

    子类需要定义：kind、vendor、model、vids（USB VID）、default_port、
    _make_sim()（返回模拟传输）以及 _after_connect()（连接后读取初始状态）。
    """

    kind = "generic"
    vendor = ""
    model = ""
    title = ""
    vids: tuple[str, ...] = ()
    default_port = 5025
    write_delay = 0.0
    read_delay = 0.0       # USB 查询写入后到读取之间的等待（见 transport._BaseTransport）
    conn_types = CONN_TYPES
    idn_hint = ""          # *IDN? 中应出现的关键字（大小写不敏感），不符时给出警告
    timeout = 3.0

    def __init__(self, dev_id: str, conn: dict | None = None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.transport = None
        self.conn = self.default_conn()
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        self.state = "offline"
        self.message = "未连接"
        self.idn = ""
        self.warning = ""
        self.connected_at = None
        self.last_error = ""
        self.console = deque(maxlen=300)
        self._console_seq = 0
        self.fail_count = 0
        self.next_retry = 0.0
        self.user_disconnected = False

    # -- 配置 -------------------------------------------------------------
    def default_conn(self) -> dict:
        return {"type": "usb", "host": "", "port": self.default_port, "usb_path": "",
                "serial_path": "", "baud": 115200, "autoconnect": True}

    def configure(self, conn: dict) -> dict:
        new = dict(self.conn)
        if "type" in conn:
            if conn["type"] not in self.conn_types:
                raise InstrumentError(f"不支持的连接方式：{conn['type']}", "bad_request")
            new["type"] = conn["type"]
        if "host" in conn:
            host = str(conn.get("host") or "").strip()
            if host:
                try:
                    h, p = parse_host(host, int(conn.get("port") or new.get("port") or self.default_port))
                except ValueError as exc:
                    raise InstrumentError(str(exc), "bad_request") from exc
                new["host"] = h
                if "://" not in host and ":" in host:
                    new["port"] = p
            else:
                new["host"] = ""
        if "port" in conn and conn["port"] not in (None, ""):
            try:
                port = int(conn["port"])
            except (TypeError, ValueError) as exc:
                raise InstrumentError("端口必须是整数", "bad_request") from exc
            if not 1 <= port <= 65535:
                raise InstrumentError("端口超出范围", "bad_request")
            new["port"] = port
        if "usb_path" in conn:
            path = str(conn.get("usb_path") or "").strip()
            if path and not path.startswith("/dev/"):
                raise InstrumentError("USB 设备路径应形如 /dev/usbtmc1，留空为自动识别", "bad_request")
            new["usb_path"] = path
        if "serial_path" in conn:
            path = str(conn.get("serial_path") or "").strip()
            if path and not path.startswith("/dev/"):
                raise InstrumentError("串口路径应形如 /dev/ttyUSB0", "bad_request")
            new["serial_path"] = path
        if "baud" in conn and conn["baud"] not in (None, ""):
            try:
                baud = int(conn["baud"])
            except (TypeError, ValueError) as exc:
                raise InstrumentError("波特率必须是整数", "bad_request") from exc
            if baud not in BAUD_RATES:
                raise InstrumentError(f"不支持的波特率：{baud}", "bad_request")
            new["baud"] = baud
        if "autoconnect" in conn:
            new["autoconnect"] = bool(conn["autoconnect"])
        for key in self.extra_conn_keys():
            if key in conn:
                new[key] = conn[key]
        if new["type"] == "lan" and not new.get("host"):
            raise InstrumentError("LAN 连接需要填写 IP 地址", "bad_request")
        if new["type"] == "serial" and not new.get("serial_path"):
            raise InstrumentError("串口连接需要选择串口设备", "bad_request")
        self.conn = new
        return dict(new)

    def extra_conn_keys(self) -> tuple[str, ...]:
        return ()

    # -- 连接 -------------------------------------------------------------
    def _open_transport(self):
        kind = self.conn.get("type")
        if kind == "sim":
            return self._make_sim()
        if kind == "lan":
            return SocketTransport(self.conn["host"], int(self.conn.get("port") or self.default_port),
                                   timeout=self.timeout, write_delay=self.write_delay)
        if kind == "serial":
            return SerialTransport(self.conn["serial_path"], int(self.conn.get("baud") or 115200),
                                   timeout=self.timeout, write_delay=self.write_delay)
        target_name = f"{self.vendor} {self.model}".strip()
        path = resolve_usbtmc(self.conn.get("usb_path") or "", self.vids, vendor_name=target_name)
        if not path:
            raise TransportError(f"未发现 {self.vendor} USB 设备（VID {'/'.join(self.vids) or '?'}）；"
                                 "检查 USB 线，或在连接设置里手动指定 /dev/usbtmcN")
        return UsbtmcTransport(path, timeout=self.timeout, write_delay=self.write_delay,
                               read_delay=self.read_delay)

    def _make_sim(self):
        raise NotImplementedError

    def connect(self) -> dict:
        with self.lock:
            self._close_locked()
            self.user_disconnected = False
            self._set_state("connecting", "正在连接…")
            try:
                self.transport = self._open_transport()
                self.idn = self._query_locked("*IDN?", log=True)
                if not self.idn:
                    raise TransportError("仪器没有应答 *IDN?")
                if "," not in self.idn or "7461" in self.idn or "adc corp" in self.idn.lower():
                    raise TransportError(f"目标设备不是预期的 SCPI 仪器（应答：{self.idn}）")
                self.warning = ""
                if self.idn_hint and self.idn_hint.lower() not in self.idn.lower():
                    self.warning = f"识别到的型号与预期不符：{self.idn}"
                self._after_connect()
            except (TransportError, InstrumentError, OSError) as exc:
                self._close_locked()
                self.fail_count += 1
                self.next_retry = time.monotonic() + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self.last_error = str(exc)
                self._set_state("error", str(exc))
                raise InstrumentError(str(exc), "connect_failed") from exc
            self.fail_count = 0
            self.connected_at = time.time()
            via = self.transport.describe() if self.transport else ""
            self._set_state("online", f"已连接（{'模拟器' if self.conn['type'] == 'sim' else via}）")
            return self.status()

    def release_commands(self) -> list:
        """断开前发送的命令（把仪器交还面板）。子类覆盖。"""
        return []

    def disconnect(self, user: bool = True):
        with self.lock:
            if self.transport is not None:
                for cmd in self.release_commands():
                    try:
                        self.transport.write(cmd)
                        self._log("tx", cmd)
                    except Exception:  # noqa: BLE001  断开时尽力而为
                        break
                if self.release_commands():
                    time.sleep(0.1)
            self._close_locked()
            self.user_disconnected = user
            self._set_state("offline", "已断开" if user else "未连接")

    def _close_locked(self):
        t, self.transport = self.transport, None
        if t is not None:
            try:
                t.close()
            except Exception:  # noqa: BLE001
                pass

    def _after_connect(self):
        """子类：连接后读取初始设置。"""

    @property
    def online(self) -> bool:
        return self.state == "online" and self.transport is not None

    # -- 命令 -------------------------------------------------------------
    def _log(self, direction: str, text: str):
        self._console_seq += 1
        self.console.append({"seq": self._console_seq, "t": time.time(), "dir": direction,
                             "text": text if len(text) <= 400 else text[:400] + f"…（共 {len(text)} 字符）"})

    def _require(self):
        if self.transport is None or self.state not in ("online", "connecting"):
            raise Offline(f"{self.title or self.model} 未连接")

    def _fail(self, exc: Exception):
        """通信异常：标记离线，交给后台自动重连。"""
        self._close_locked()
        self.last_error = str(exc)
        self.next_retry = time.monotonic() + 3.0
        self._set_state("error", f"通信中断：{exc}")
        return InstrumentError(f"通信失败：{exc}", "io_error")

    def _write_locked(self, cmd: str, log: bool = False):
        self._require()
        if log:
            self._log("tx", cmd)
        try:
            self.transport.write(cmd)
        except TransportError as exc:
            raise self._fail(exc) from exc

    def _query_locked(self, cmd: str, log: bool = False, timeout: float | None = None) -> str:
        if self.transport is None:
            raise Offline()
        if log:
            self._log("tx", cmd)
        try:
            reply = self.transport.query(cmd, timeout)
        except TransportTimeout as exc:
            if log:
                self._log("err", "应答超时")
            raise InstrumentError(f"{cmd} 应答超时", "timeout") from exc
        except TransportError as exc:
            raise self._fail(exc) from exc
        if log:
            self._log("rx", reply)
        return reply

    def _block_locked(self, cmd: str, log: bool = False, timeout: float | None = None) -> bytes:
        self._require()
        if log:
            self._log("tx", cmd)
        try:
            data = self.transport.query_block(cmd, timeout)
        except TransportTimeout as exc:
            raise InstrumentError(f"{cmd} 应答超时", "timeout") from exc
        except TransportError as exc:
            raise self._fail(exc) from exc
        if log:
            self._log("rx", f"<二进制 {len(data)} 字节>")
        return data

    def write(self, cmd: str):
        with self.lock:
            self._write_locked(cmd, log=True)

    def query(self, cmd: str, timeout: float | None = None) -> str:
        with self.lock:
            self._require()
            return self._query_locked(cmd, log=True, timeout=timeout)

    def query_float(self, cmd: str) -> float | None:
        reply = self.query(cmd)
        return parse_number(reply)

    def scpi(self, text: str) -> dict:
        """SCPI 终端：以 ? 结尾（或含 ? 的单条）当作查询。"""
        text = (text or "").strip()
        if not text:
            raise InstrumentError("命令为空", "bad_request")
        if len(text) > 512 or any(ord(c) < 32 for c in text):
            raise InstrumentError("命令过长或包含控制字符", "bad_request")
        with self.lock:
            self._require()
            if "?" in text:
                reply = self._query_locked(text, log=True, timeout=max(self.timeout, 5.0))
                return {"command": text, "reply": reply}
            self._write_locked(text, log=True)
            return {"command": text, "reply": None}

    def console_since(self, seq: int = 0) -> list:
        with self.lock:
            return [e for e in self.console if e["seq"] > seq]

    # -- 状态 -------------------------------------------------------------
    def _set_state(self, state: str, message: str):
        changed = (state, message) != (self.state, self.message)
        self.state, self.message = state, message
        if changed and self.on_event:
            try:
                self.on_event("device", self.status())
            except Exception:  # noqa: BLE001
                LOG.exception("推送设备状态失败")

    def status(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "vendor": self.vendor,
            "model": self.model,
            "title": self.title,
            "state": self.state,
            "message": self.message,
            "idn": self.idn,
            "warning": self.warning,
            "conn": dict(self.conn),
            "conn_types": list(self.conn_types),
            "connected_at": self.connected_at,
            "sim": self.conn.get("type") == "sim",
            "extra": self.status_extra(),
        }

    def status_extra(self) -> dict:
        return {}

    def poll(self):
        """后台周期调用（在线时）：子类可读取运行状态。"""

    def emit(self, event: str, data):
        if self.on_event:
            self.on_event(event, data)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def parse_number(text) -> float | None:
    """从 "1.00E+02"、"C1:VDIV 1.00E+00V"、"CH1:1.000000e+03" 等应答里取第一个数。"""
    import re
    if text is None:
        return None
    # 去掉 "CH2:" / "C1:" 这类通道前缀，避免把通道号当成数值
    text = re.sub(r"^\s*[A-Za-z_]+\d*:", "", str(text))
    m = re.search(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", str(text))
    if not m:
        return None
    try:
        v = float(m.group(0))
    except ValueError:
        return None
    if abs(v) >= 9.9e36:  # 无效测量值
        return None
    return v


def scpi_short(node: str) -> str:
    """SCPI 助记符的短格式（用于模拟器把长/短写法归一）。"""
    import re
    m = re.match(r"^([A-Za-z*]+)(\d*)$", node)
    if not m:
        return node.upper()
    word, suffix = m.group(1).upper(), m.group(2)
    if word.startswith("*") or len(word) <= 4:
        short = word
    else:
        short = word[:3] if word[3] in "AEIOU" else word[:4]
    return short + suffix


def scpi_key(header: str) -> str:
    return ":".join(scpi_short(n) for n in header.strip().lstrip(":").split(":") if n)
