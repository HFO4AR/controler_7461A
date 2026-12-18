"""Modbus RTU 主站（串口）。

功能码：0x03 读保持寄存器、0x06 写单个寄存器、0x10 写多个寄存器。
帧：从机地址 + 功能码 + 数据 + CRC16（多项式 0xA001，初值 0xFFFF，低字节在前）。
帧间静默 ≥ 3.5 个字符时间（波特率高于 19200 时固定 1.75 ms）。

端口对象只需提供：write(bytes)、read(n, deadline) -> bytes（读到 n 字节或超时抛 TransportTimeout）、
flush_input()。SerialPort 包装 transport.SerialTransport，模拟器提供同样接口的回环端口。
"""

from __future__ import annotations

import struct
import termios
import time

from .base import InstrumentError
from .transport import SerialTransport, TransportError, TransportTimeout

EXCEPTIONS = {
    1: "非法功能码", 2: "非法寄存器地址", 3: "非法数据值", 4: "从机设备故障",
    5: "确认（处理中）", 6: "从机忙", 8: "存储奇偶校验错误",
}


class ModbusError(InstrumentError):
    def __init__(self, message: str, code: str = "io_error"):
        super().__init__(message, code)


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def with_crc(frame: bytes) -> bytes:
    return frame + struct.pack("<H", crc16(frame))


def check_crc(frame: bytes) -> bool:
    return len(frame) >= 4 and crc16(frame[:-2]) == struct.unpack("<H", frame[-2:])[0]


def frame_length(buf: bytes, request: bool = False) -> int | None:
    """根据已收到的字节推算整帧长度（不足以判断时返回 None）。request=True 按请求帧解析。"""
    if len(buf) < 2:
        return None
    func = buf[1]
    if func & 0x80:
        return 5
    if request:
        if func in (0x03, 0x06):
            return 8
        if func == 0x10:
            return 9 + buf[6] if len(buf) >= 7 else None
        return 8
    if func == 0x03:
        return 5 + buf[2] if len(buf) >= 3 else None
    if func in (0x06, 0x10):
        return 8
    return None


class SerialPort:
    """把 SerialTransport 当作原始字节端口用。"""

    def __init__(self, path: str, baud: int = 115200, timeout: float = 0.5):
        self.t = SerialTransport(path, baud, timeout=timeout)
        self.baud = baud

    def describe(self) -> str:
        return self.t.describe()

    def write(self, data: bytes):
        self.t._send(data)

    def read(self, n: int, deadline: float) -> bytes:
        buf = b""
        while len(buf) < n:
            buf += self.t._recv(n - len(buf), deadline)
        return buf

    def flush_input(self):
        try:
            termios.tcflush(self.t.fd, termios.TCIFLUSH)
        except termios.error:
            pass

    def close(self):
        self.t.close()


class ModbusRTU:
    def __init__(self, port, slave: int = 1, timeout: float = 0.5, retries: int = 2, baud: int = 115200,
                 on_log=None):
        self.port = port
        self.slave = int(slave)
        self.timeout = timeout
        self.retries = retries
        self.gap = max(0.00175, 3.5 * 11 / baud)
        self._last = 0.0
        self.on_log = on_log

    def _log(self, direction: str, text: str):
        if self.on_log:
            self.on_log(direction, text)

    def _transact(self, pdu: bytes) -> bytes:
        req = with_crc(bytes([self.slave]) + pdu)
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            wait = self._last + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                self.port.flush_input()
                self.port.write(req)
                deadline = time.monotonic() + self.timeout
                buf = self.port.read(3, deadline)
                total = frame_length(buf)
                if total is None:
                    raise ModbusError("应答格式无法识别")
                buf += self.port.read(total - len(buf), deadline)
                self._last = time.monotonic()
                if not check_crc(buf):
                    raise ModbusError("应答 CRC 校验失败")
                if buf[0] != self.slave:
                    raise ModbusError(f"应答来自地址 {buf[0]}，不是 {self.slave}")
                if buf[1] & 0x80:
                    code = buf[2]
                    raise ModbusError(f"从机返回异常 {code}：{EXCEPTIONS.get(code, '未知')}", "bad_request")
                if buf[1] != pdu[0]:
                    raise ModbusError("应答功能码不符")
                return buf
            except ModbusError as exc:
                if exc.code == "bad_request":
                    raise
                last_exc = exc
            except TransportTimeout as exc:
                last_exc = ModbusError("从机无应答（检查串口、波特率和从机地址）", "timeout")
                last_exc.__cause__ = exc
            except TransportError as exc:
                raise ModbusError(f"串口错误：{exc}") from exc
            self._last = time.monotonic()
        raise last_exc  # type: ignore[misc]

    def read_holding(self, addr: int, count: int) -> list:
        if not 1 <= count <= 125:
            raise ModbusError("一次最多读 125 个寄存器", "bad_request")
        buf = self._transact(struct.pack(">BHH", 0x03, addr, count))
        n = buf[2] // 2
        if n != count:
            raise ModbusError(f"应答寄存器数量不符（{n}/{count}）")
        return list(struct.unpack(f">{n}H", buf[3:3 + 2 * n]))

    def write_single(self, addr: int, value: int):
        value = int(value) & 0xFFFF
        self._log("tx", f"写 0x{addr:04X} = {value}")
        self._transact(struct.pack(">BHH", 0x06, addr, value))

    def write_multiple(self, addr: int, values: list):
        vals = [int(v) & 0xFFFF for v in values]
        if not 1 <= len(vals) <= 123:
            raise ModbusError("一次最多写 123 个寄存器", "bad_request")
        self._log("tx", f"写 0x{addr:04X}… = {vals}")
        self._transact(struct.pack(f">BHHB{len(vals)}H", 0x10, addr, len(vals), 2 * len(vals), *vals))


def handle_request(frame: bytes, slave: int, regs, on_write=None, max_addr: int = 0xFF) -> bytes | None:
    """从机侧：处理一帧请求并返回应答帧（地址不符返回 None）。供模拟器使用。"""
    if not check_crc(frame) or frame[0] != slave:
        return None
    func = frame[1]

    def exc(code):
        return with_crc(bytes([slave, func | 0x80, code]))
    if func == 0x03:
        addr, count = struct.unpack(">HH", frame[2:6])
        if count < 1 or count > 125 or addr + count - 1 > max_addr:
            return exc(2)
        vals = [regs[a] & 0xFFFF for a in range(addr, addr + count)]
        return with_crc(bytes([slave, 0x03, 2 * count]) + struct.pack(f">{count}H", *vals))
    if func == 0x06:
        addr, value = struct.unpack(">HH", frame[2:6])
        if addr > max_addr:
            return exc(2)
        if on_write:
            err = on_write(addr, [value])
            if err:
                return exc(err)
        return with_crc(frame[:6])
    if func == 0x10:
        addr, count, nbytes = struct.unpack(">HHB", frame[2:7])
        if nbytes != 2 * count or addr + count - 1 > max_addr:
            return exc(3 if nbytes != 2 * count else 2)
        vals = list(struct.unpack(f">{count}H", frame[7:7 + nbytes]))
        if on_write:
            err = on_write(addr, vals)
            if err:
                return exc(err)
        return with_crc(frame[:6])
    return exc(1)
