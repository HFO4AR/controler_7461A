"""libiio 网络协议（iiod，TCP 30431，ASCII 命令）的纯 Python 客户端。

不依赖 libiio / pylibiio。已在 NanoSDR（Pluto 兼容固件 v0.39，iiod 0.26）上实测：
    VERSION                                   → 一行版本
    PRINT                                     → 长度行 + XML + "\\n"
    READ <dev> [INPUT|OUTPUT <chn>] <attr>    → 长度行（负数为 -errno）+ 值 + "\\n"
    WRITE <dev> [INPUT|OUTPUT <chn>] <attr> <len>\\r\\n<值>  → 结果行
    TIMEOUT <ms>                              → 结果行
    OPEN <dev> <采样数> <掩码 %08x…>           → 结果行
    READBUF <dev> <字节数>                    → 循环：长度行 [首块后跟掩码行] 数据 … 直到读满
    WRITEBUF <dev> <字节数>                   → 先回 "0"（或 -errno），再收数据，最后回写入字节数
    SET <dev> BUFFERS_COUNT <n>               → 结果行（须在 OPEN 之前）
    CLOSE <dev>                               → 结果行

一条连接同一时间只能执行一条命令，所以控制（读写属性）与数据流各用一条连接。
"""

from __future__ import annotations

import errno
import os
import re
import socket
import threading
import xml.etree.ElementTree as ET

from .base import InstrumentError

DEFAULT_PORT = 30431


class IIODError(InstrumentError):
    pass


def _errtext(code: int) -> str:
    try:
        return f"{os.strerror(-code)}（errno {-code}）"
    except (ValueError, OverflowError):
        return f"错误 {code}"


class IIODClient:
    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, int(port), timeout
        self.sock: socket.socket | None = None
        self.rf = None
        self.lock = threading.RLock()

    # -- 连接 -------------------------------------------------------------
    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise IIODError(f"无法连接 {self.host}:{self.port}（{exc}）", "connect_failed") from exc
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        except OSError:
            pass
        self.rf = self.sock.makefile("rb", buffering=1 << 20)
        return self

    def close(self):
        s, self.sock = self.sock, None
        rf, self.rf = self.rf, None
        for x in (rf, s):
            if x is not None:
                try:
                    x.close()
                except OSError:
                    pass

    @property
    def connected(self) -> bool:
        return self.sock is not None

    # -- 基础读写 ---------------------------------------------------------
    def _send(self, data: bytes):
        if self.sock is None:
            raise IIODError("IIO 连接已关闭", "offline")
        try:
            self.sock.sendall(data)
        except OSError as exc:
            self.close()
            raise IIODError(f"发送失败：{exc}", "io_error") from exc

    def _line(self) -> str:
        try:
            ln = self.rf.readline(4096)
        except (OSError, AttributeError) as exc:
            self.close()
            raise IIODError(f"读取失败：{exc}", "timeout" if isinstance(exc, socket.timeout) else "io_error") from exc
        if not ln:
            self.close()
            raise IIODError("设备关闭了连接", "io_error")
        return ln.decode(errors="replace").strip()

    def _int(self) -> int:
        while True:
            ln = self._line()
            if ln:
                try:
                    return int(ln.split()[0])
                except ValueError as exc:
                    raise IIODError(f"无法识别的应答：{ln[:60]}", "bad_reply") from exc

    def _read(self, n: int) -> bytes:
        try:
            data = self.rf.read(n)
        except (OSError, AttributeError) as exc:
            self.close()
            raise IIODError(f"读取失败：{exc}", "timeout" if isinstance(exc, socket.timeout) else "io_error") from exc
        if data is None or len(data) != n:
            self.close()
            raise IIODError("数据不完整（连接中断）", "io_error")
        return data

    def command(self, cmd: str) -> int:
        with self.lock:
            self._send((cmd + "\r\n").encode())
            return self._int()

    # -- 上下文 -----------------------------------------------------------
    def version(self) -> str:
        with self.lock:
            self._send(b"VERSION\r\n")
            return self._line()

    def xml(self) -> str:
        with self.lock:
            self._send(b"PRINT\r\n")
            n = self._int()
            if n < 0:
                raise IIODError(f"读取设备描述失败：{_errtext(n)}", "io_error")
            return self._read(n + 1)[:-1].decode(errors="replace")

    @staticmethod
    def _target(dev: str, chan: str | None, output: bool, kind: str | None) -> str:
        if chan:
            return f"{dev} {'OUTPUT' if output else 'INPUT'} {chan}"
        if kind:
            return f"{dev} {kind}"
        return dev

    def read_attr(self, dev: str, attr: str, chan: str | None = None, output: bool = False,
                  kind: str | None = None) -> str:
        with self.lock:
            self._send(f"READ {self._target(dev, chan, output, kind)} {attr}\r\n".encode())
            n = self._int()
            if n < 0:
                raise IIODError(f"读取 {dev}{'/' + chan if chan else ''}/{attr} 失败：{_errtext(n)}", "io_error")
            return self._read(n + 1)[:-1].decode(errors="replace").rstrip("\x00").strip()

    def write_attr(self, dev: str, attr: str, value, chan: str | None = None, output: bool = False,
                   kind: str | None = None) -> int:
        data = str(value).encode()
        with self.lock:
            self._send(f"WRITE {self._target(dev, chan, output, kind)} {attr} {len(data)}\r\n".encode() + data)
            r = self._int()
        if r < 0:
            raise IIODError(f"写入 {dev}{'/' + chan if chan else ''}/{attr} = {value} 失败：{_errtext(r)}",
                            "bad_request" if r == -errno.EINVAL else "io_error")
        return r

    # -- 缓冲区 -----------------------------------------------------------
    def set_timeout(self, ms: int):
        return self.command(f"TIMEOUT {int(ms)}")

    def open_buffer(self, dev: str, samples: int, mask: int, words: int = 1, cyclic: bool = False):
        m = "".join(f"{(mask >> (32 * i)) & 0xFFFFFFFF:08x}" for i in range(words - 1, -1, -1))
        r = self.command(f"OPEN {dev} {int(samples)} {m}{' CYCLIC' if cyclic else ''}")
        if r < 0:
            raise IIODError(f"打开 {dev} 缓冲区失败：{_errtext(r)}", "io_error")

    def read_buffer(self, dev: str, nbytes: int) -> bytes:
        out = bytearray()
        with self.lock:
            self._send(f"READBUF {dev} {int(nbytes)}\r\n".encode())
            mask_read = False
            while len(out) < nbytes:
                k = self._int()
                if k < 0:
                    raise IIODError(f"读取采样失败：{_errtext(k)}", "io_error")
                if k == 0:
                    break
                if not mask_read:
                    self._line()
                    mask_read = True
                out += self._read(k)
        return bytes(out)

    def write_buffer(self, dev: str, data: bytes) -> int:
        """发送一块发射数据（libiio 0.2x iiod：命令 → "0" → 数据 → 实际写入字节数）。"""
        with self.lock:
            self._send(f"WRITEBUF {dev} {len(data)}\r\n".encode())
            r = self._int()
            if r < 0:
                raise IIODError(f"写入发射数据失败：{_errtext(r)}", "io_error")
            self._send(bytes(data))
            n = self._int()
        if n < 0:
            raise IIODError(f"写入发射数据失败：{_errtext(n)}", "io_error")
        return n

    def set_buffers_count(self, dev: str, n: int) -> int:
        return self.command(f"SET {dev} BUFFERS_COUNT {int(n)}")

    def close_buffer(self, dev: str):
        try:
            return self.command(f"CLOSE {dev}")
        except IIODError:
            return -1


# ---------------------------------------------------------------------------
# XML 解析
# ---------------------------------------------------------------------------
def parse_context(xml_text: str) -> dict:
    """→ {"attrs": {…}, "devices": {name: {"id", "name", "attrs": [...], "channels": [{id, name, output, attrs, format}]}}}"""
    xml_text = re.sub(r"<!DOCTYPE.*?\]>", "", xml_text, flags=re.S)
    root = ET.fromstring(xml_text)
    ctx = {"name": root.get("name", ""), "description": root.get("description", ""),
           "attrs": {a.get("name"): a.get("value", "") for a in root.findall("context-attribute")},
           "devices": {}}
    for d in root.findall("device"):
        name = d.get("name") or d.get("id")
        chans = []
        for c in d.findall("channel"):
            se = c.find("scan-element")
            chans.append({"id": c.get("id"), "name": c.get("name", ""), "output": c.get("type") == "output",
                          "attrs": [a.get("name") for a in c.findall("attribute")],
                          "format": se.get("format") if se is not None else None,
                          "index": int(se.get("index")) if se is not None and se.get("index") else None})
        ctx["devices"][name] = {"id": d.get("id"), "name": name,
                                "attrs": [a.get("name") for a in d.findall("attribute")], "channels": chans}
    return ctx
