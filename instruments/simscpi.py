"""模拟 SCPI 仪器的传输层。

驱动对模拟器发送的是与实物完全相同的 SCPI 字符串，模拟器按命令头（长/短格式归一）
维护设置表，并由子类处理波形、截图等特殊查询。因此驱动的命令拼写与应答解析在
没有实物时也能被测试到。
"""

from __future__ import annotations

import threading
import time

from .base import scpi_key
from .transport import TransportError, TransportTimeout


class SimScpiTransport:
    kind = "sim"
    idn = "SIM,INSTRUMENT,0000,1.0"

    def __init__(self):
        self.lock = threading.Lock()
        self.store: dict[str, str] = {}
        self.out: list = []          # 待读取的应答（str 或 bytes）
        self.closed = False
        self.reset()

    # 子类覆盖 -----------------------------------------------------------
    def reset(self):
        """恢复出厂设置。"""

    def handle(self, key: str, arg: str | None, is_query: bool):
        """返回 NotImplemented 表示按通用设置表处理；返回 None 表示命令无应答。"""
        return NotImplemented

    def normalize_value(self, key: str, value: str) -> str:
        return value

    # 传输接口 -----------------------------------------------------------
    def describe(self) -> str:
        return "模拟器"

    def close(self):
        self.closed = True

    def write(self, cmd: str):
        if self.closed:
            raise TransportError("模拟器已关闭")
        with self.lock:
            for part in cmd.strip().split(";"):
                part = part.strip()
                if part:
                    self._exec(part)

    def _exec(self, part: str):
        head, _, arg = part.partition(" ")
        is_query = head.endswith("?")
        key = scpi_key(head.rstrip("?"))
        arg = arg.strip() if arg else None
        if key == "*IDN" and is_query:
            self.out.append(self.idn)
            return
        if key == "*RST":
            self.reset()
            return
        if key in ("*CLS", "*WAI"):
            return
        if key == "*OPC" and is_query:
            self.out.append("1")
            return
        res = self.handle(key, arg, is_query)
        if res is not NotImplemented:
            if res is not None:
                self.out.append(res)
            return
        if is_query:
            if key not in self.store:
                self.out.append(None)   # 未知查询：不应答 → 超时
                return
            self.out.append(self.store[key])
        elif arg is not None:
            self.store[key] = self.normalize_value(key, arg)

    def _pop(self, deadline: float):
        while True:
            with self.lock:
                if self.out:
                    item = self.out.pop(0)
                    if item is None:
                        raise TransportTimeout("模拟器：未知查询无应答")
                    return item
            if time.monotonic() >= deadline:
                raise TransportTimeout("读取超时")
            time.sleep(0.005)

    def read_line(self, timeout: float | None = None) -> str:
        item = self._pop(time.monotonic() + (timeout or 1.0))
        if isinstance(item, bytes):
            return item.decode("ascii", "replace").strip()
        return str(item)

    def query(self, cmd: str, timeout: float | None = None) -> str:
        self.write(cmd)
        return self.read_line(timeout)

    def query_block(self, cmd: str, timeout: float | None = None) -> bytes:
        self.write(cmd)
        item = self._pop(time.monotonic() + (timeout or 3.0))
        if isinstance(item, str):
            item = item.encode()
        if item.startswith(b"#"):
            from .transport import parse_block
            got = parse_block(item)
            if got:
                return got[0]
        return item


def block(data: bytes, digits: int = 9) -> bytes:
    """打包成 IEEE 488.2 定长块，末尾带 0A 0A（与鼎阳一致）。"""
    return b"#" + str(digits).encode() + str(len(data)).zfill(digits).encode() + data + b"\n\n"


def fmt_nr3(v: float) -> str:
    return f"{v:.6E}"
