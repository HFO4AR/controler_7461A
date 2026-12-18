"""SCPI 传输层。

- SocketTransport：LAN 原始 SCPI 套接字（鼎阳示波器默认 5025 端口）
- UsbtmcTransport：Linux 内核 usbtmc 驱动（/dev/usbtmcN）
- SerialTransport：串口（RS-232 / USB 转串口 /dev/ttyUSB*、/dev/ttyACM*），termios 实现，无额外依赖
- scan_usbtmc()：通过 sysfs 列出 USBTMC 设备及其 VID/PID/型号/序列号
- parse_host()：接受 "192.168.6.167"、"http://192.168.6.167/welcome.php"、"host:5025" 等写法

两种传输都提供同样的接口：write(cmd) / query(cmd) / query_block(cmd) / close()。
query_block 用于读取 IEEE 488.2 定长二进制块（"#9000001000<data>"），
也兼容没有块头的原始数据（例如部分固件的截图应答）。
"""

from __future__ import annotations

import errno
import fcntl
import glob
import os
import re
import select
import socket
import struct
import termios
import time
from urllib.parse import urlparse


class TransportError(Exception):
    """连接/读写失败。"""


class TransportTimeout(TransportError):
    """读取超时。"""


# ---------------------------------------------------------------------------
# 地址解析
# ---------------------------------------------------------------------------
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]+$")


def parse_host(text: str, default_port: int = 5025) -> tuple[str, int]:
    """从用户输入里取出主机名和端口。

    >>> parse_host("http://192.168.6.167/welcome.php")
    ('192.168.6.167', 5025)
    >>> parse_host("192.168.6.167:5555")
    ('192.168.6.167', 5555)
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("请填写 IP 地址")
    if "://" in text:
        # 网页地址只用来取主机名；SCPI 端口仍用默认值（网页端口是 80）
        parsed = urlparse(text)
        host = parsed.hostname or ""
        port = default_port
    else:
        host, port = text, default_port
        m = re.match(r"^(.*?):(\d+)$", text)
        if m and text.count(":") == 1:
            host, port = m.group(1), int(m.group(2))
        host = host.split("/")[0]
    host = host.strip("[]")
    if not host or not _HOST_RE.match(host):
        raise ValueError(f"无效的地址：{text}")
    if not (1 <= int(port) <= 65535):
        raise ValueError(f"无效的端口：{port}")
    return host, int(port)


def parse_block(buf: bytes) -> tuple[bytes, int] | None:
    """解析 IEEE 488.2 定长块。返回 (数据, 块结束位置)；数据不完整时返回 None。"""
    i = buf.find(b"#")
    if i < 0 or len(buf) < i + 2:
        return None
    ndig = buf[i + 1] - 0x30
    if not (0 <= ndig <= 9):
        raise TransportError("二进制块头无效")
    if ndig == 0:  # 不定长块：数据到结束符为止
        end = buf.rfind(b"\n")
        if end < 0:
            return None
        return buf[i + 2:end], end + 1
    if len(buf) < i + 2 + ndig:
        return None
    try:
        length = int(buf[i + 2:i + 2 + ndig])
    except ValueError as exc:
        raise TransportError("二进制块长度无效") from exc
    start = i + 2 + ndig
    if len(buf) < start + length:
        return None
    return buf[start:start + length], start + length


# ---------------------------------------------------------------------------
# 公共基类
# ---------------------------------------------------------------------------
class _BaseTransport:
    kind = "base"

    def __init__(self, timeout: float = 3.0, write_delay: float = 0.0, read_delay: float = 0.0):
        self.timeout = timeout
        self.write_delay = write_delay  # 部分仪器（如 DG1022）连续命令之间需要间隔
        # 查询写入后到发起读取之间的等待。DG1022U 在命令处理完之前收到 USBTMC 读请求会
        # 一直不应答（读取超时），实测需 ≥50 ms
        self.read_delay = read_delay
        self._last_io = 0.0

    # 子类实现 -----------------------------------------------------------
    def _send(self, data: bytes):
        raise NotImplementedError

    def _recv(self, size: int, deadline: float) -> bytes:
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def describe(self) -> str:
        return self.kind

    # 公共接口 -----------------------------------------------------------
    def _pace(self):
        if self.write_delay:
            wait = self._last_io + self.write_delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)

    def write(self, cmd: str):
        self._pace()
        if not cmd.endswith("\n"):
            cmd += "\n"
        self._send(cmd.encode("ascii", "replace"))
        self._last_io = time.monotonic()

    def read_line(self, timeout: float | None = None) -> str:
        deadline = time.monotonic() + (timeout or self.timeout)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = self._recv(65536, deadline)
            if not chunk:
                continue
            buf += chunk
            if self.kind == "usbtmc":   # USBTMC 一次读取就是一条完整消息
                break
        self._last_io = time.monotonic()
        return buf.decode("ascii", "replace").strip("\r\n\x00 \t")

    def _wait_reply(self):
        if self.read_delay:
            time.sleep(self.read_delay)

    def query(self, cmd: str, timeout: float | None = None) -> str:
        self.write(cmd)
        self._wait_reply()
        return self.read_line(timeout)

    def query_block(self, cmd: str, timeout: float | None = None) -> bytes:
        """发送查询并读取二进制块；返回块内数据（不含块头/结束符）。"""
        self.write(cmd)
        self._wait_reply()
        deadline = time.monotonic() + (timeout or max(self.timeout, 10.0))
        buf = b""
        while True:
            chunk = self._recv(1 << 20, deadline)
            if chunk:
                buf += chunk
            head = buf[:16]
            if buf and b"#" not in head[:12]:
                # 无块头：原始二进制（例如 PNG/BMP），读到超时空闲或文件结束标记为止
                return self._read_raw_tail(buf, deadline)
            got = parse_block(buf)
            if got is not None:
                data, end = got
                self._drain_terminator(buf[end:])
                self._last_io = time.monotonic()
                return data

    def _read_raw_tail(self, buf: bytes, deadline: float) -> bytes:
        idle_deadline = min(deadline, time.monotonic() + 0.6)
        while True:
            if buf.startswith(b"\x89PNG") and buf.rstrip(b"\n").endswith(b"IEND\xaeB`\x82"):
                return buf.rstrip(b"\n")
            if buf.startswith(b"BM") and len(buf) >= 6:
                size = struct.unpack("<I", buf[2:6])[0]
                if len(buf) >= size:
                    return buf[:size]
            try:
                chunk = self._recv(1 << 20, idle_deadline)
            except TransportTimeout:
                return buf.rstrip(b"\n")
            if chunk:
                buf += chunk
                idle_deadline = min(deadline, time.monotonic() + 0.6)

    def _drain_terminator(self, rest: bytes):
        """块后面通常跟 1~2 个换行；套接字上把它们读掉，避免污染下一条应答。"""
        if self.kind != "socket":
            return
        want = 2 if rest == b"" else (1 if rest == b"\n" else 0)
        deadline = time.monotonic() + 0.05
        while want > 0:
            try:
                chunk = self._recv(want, deadline)
            except TransportTimeout:
                return
            if not chunk or chunk.strip(b"\n"):
                return
            want -= len(chunk)


# ---------------------------------------------------------------------------
# LAN 套接字
# ---------------------------------------------------------------------------
class SocketTransport(_BaseTransport):
    kind = "socket"

    def __init__(self, host: str, port: int = 5025, timeout: float = 3.0,
                 connect_timeout: float = 3.0, write_delay: float = 0.0):
        super().__init__(timeout=timeout, write_delay=write_delay)
        self.host, self.port = host, int(port)
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=connect_timeout)
        except socket.timeout as exc:
            raise TransportTimeout(f"连接 {host}:{port} 超时（检查 IP、网线和示波器的 LAN 设置）") from exc
        except OSError as exc:
            raise TransportError(f"无法连接 {host}:{port}：{exc.strerror or exc}") from exc
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def describe(self) -> str:
        return f"LAN {self.host}:{self.port}"

    def _send(self, data: bytes):
        try:
            self.sock.sendall(data)
        except OSError as exc:
            raise TransportError(f"发送失败：{exc}") from exc

    def _recv(self, size: int, deadline: float) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportTimeout("读取超时")
        self.sock.settimeout(remaining)
        try:
            data = self.sock.recv(size)
        except socket.timeout as exc:
            raise TransportTimeout("读取超时") from exc
        except OSError as exc:
            raise TransportError(f"读取失败：{exc}") from exc
        if not data:
            raise TransportError("仪器关闭了连接")
        return data

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Linux USBTMC
# ---------------------------------------------------------------------------
def _ioc(direction: int, nr_type: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (nr_type << 8) | nr


USBTMC_IOCTL_CLEAR = _ioc(0, 91, 2, 0)
USBTMC_IOCTL_SET_TIMEOUT = _ioc(1, 91, 10, 4)


class UsbtmcTransport(_BaseTransport):
    kind = "usbtmc"

    def __init__(self, path: str, timeout: float = 3.0, write_delay: float = 0.0,
                 clear: bool = True, read_delay: float = 0.0):
        super().__init__(timeout=timeout, write_delay=write_delay, read_delay=read_delay)
        self.path = path
        try:
            self.fd = os.open(path, os.O_RDWR)
        except FileNotFoundError as exc:
            raise TransportError(f"找不到 {path}（USB 线是否接好？）") from exc
        except PermissionError as exc:
            raise TransportError(f"无权限访问 {path}（用户需在 dialout 组，见 README 的 udev 规则）") from exc
        except OSError as exc:
            raise TransportError(f"打开 {path} 失败：{exc}") from exc
        self._io_timeout_ms = None
        if clear:
            try:
                fcntl.ioctl(self.fd, USBTMC_IOCTL_CLEAR)
            except OSError:
                pass

    def describe(self) -> str:
        return f"USB {self.path}"

    def _set_io_timeout(self, seconds: float):
        ms = max(50, min(int(seconds * 1000), 60000))
        if ms != self._io_timeout_ms:
            try:
                fcntl.ioctl(self.fd, USBTMC_IOCTL_SET_TIMEOUT, struct.pack("I", ms))
                self._io_timeout_ms = ms
            except OSError:
                pass

    def _send(self, data: bytes):
        self._set_io_timeout(self.timeout)
        try:
            total = 0
            while total < len(data):
                total += os.write(self.fd, data[total:])
        except OSError as exc:
            if exc.errno in (errno.ETIMEDOUT,):
                raise TransportTimeout("写入超时") from exc
            raise TransportError(f"USB 写入失败：{exc}") from exc

    def _recv(self, size: int, deadline: float) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportTimeout("读取超时")
        self._set_io_timeout(remaining)
        try:
            return os.read(self.fd, size)
        except OSError as exc:
            if exc.errno in (errno.ETIMEDOUT, errno.EAGAIN):
                raise TransportTimeout("读取超时") from exc
            raise TransportError(f"USB 读取失败：{exc}") from exc

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 串口
# ---------------------------------------------------------------------------
BAUD_RATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)


class SerialTransport(_BaseTransport):
    kind = "serial"

    def __init__(self, path: str, baud: int = 115200, timeout: float = 3.0,
                 write_delay: float = 0.0, rtscts: bool = False):
        super().__init__(timeout=timeout, write_delay=write_delay)
        self.path, self.baud = path, int(baud)
        speed = getattr(termios, f"B{self.baud}", None)
        if speed is None:
            raise TransportError(f"不支持的波特率：{baud}")
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except FileNotFoundError as exc:
            raise TransportError(f"找不到串口 {path}") from exc
        except PermissionError as exc:
            raise TransportError(f"无权限访问 {path}（用户需在 dialout 组）") from exc
        except OSError as exc:
            raise TransportError(f"打开 {path} 失败：{exc}") from exc
        try:
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = 0                                    # iflag：原始输入
            attrs[1] = 0                                    # oflag：原始输出
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            if rtscts and hasattr(termios, "CRTSCTS"):
                attrs[2] |= termios.CRTSCTS
            attrs[3] = 0                                    # lflag：非规范模式、无回显
            attrs[4] = attrs[5] = speed
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except termios.error as exc:
            os.close(self.fd)
            raise TransportError(f"{path} 不是串口或无法设置：{exc}") from exc

    def describe(self) -> str:
        return f"串口 {self.path} @ {self.baud}"

    def _send(self, data: bytes):
        deadline = time.monotonic() + max(self.timeout, len(data) * 10 / self.baud + 1)
        view = memoryview(data)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportTimeout("串口写入超时")
            _, w, _ = select.select([], [self.fd], [], remaining)
            if not w:
                continue
            try:
                n = os.write(self.fd, view)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise TransportError(f"串口写入失败：{exc}") from exc
            view = view[n:]

    def _recv(self, size: int, deadline: float) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportTimeout("读取超时")
        r, _, _ = select.select([self.fd], [], [], remaining)
        if not r:
            raise TransportTimeout("读取超时")
        try:
            data = os.read(self.fd, size)
        except BlockingIOError:
            return b""
        except OSError as exc:
            raise TransportError(f"串口读取失败：{exc}") from exc
        if not data:
            raise TransportError("串口已断开")
        return data

    def query_block(self, cmd: str, timeout: float | None = None) -> bytes:
        # 串口速率低：按数据量放宽超时（WORD 波形 4000 点约 8 KB）
        return super().query_block(cmd, timeout or max(self.timeout, 30.0))

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


def scan_serial(dev_root: str = "/dev") -> list[dict]:
    """列出串口：/dev/serial/by-id 下的设备（带厂商/型号名）以及 ttyUSB*/ttyACM*/ttyS0-3。"""
    out, seen = [], set()
    for link in sorted(glob.glob(os.path.join(dev_root, "serial", "by-id", "*"))):
        real = os.path.realpath(link)
        seen.add(real)
        out.append({"path": real, "name": os.path.basename(link), "by_id": link,
                    "accessible": os.access(real, os.R_OK | os.W_OK)})
    patterns = ("ttyUSB*", "ttyACM*", "ttyS[0-3]")
    for pat in patterns:
        for dev in sorted(glob.glob(os.path.join(dev_root, pat))):
            if dev in seen:
                continue
            out.append({"path": dev, "name": os.path.basename(dev), "by_id": "",
                        "accessible": os.access(dev, os.R_OK | os.W_OK)})
    return out


# ---------------------------------------------------------------------------
# USB 设备发现
# ---------------------------------------------------------------------------
# 已知厂商 VID（小写十六进制）
ADCMT_VIDS = ("1334",)

VENDORS = {
    "1334": "ADCMT",
    "f4ec": "SIGLENT",
    "f4ed": "SIGLENT",
    "1ab1": "RIGOL",
    "0400": "RIGOL（旧款 DG1000 系列）",
}


def _read_sysfs(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def scan_usbtmc(sys_root: str = "/sys/class/usbmisc", dev_root: str = "/dev") -> list[dict]:
    """列出所有 usbtmc 节点及其 USB 信息。没有 sysfs 时只返回节点路径。"""
    found = []
    nodes = sorted(glob.glob(os.path.join(sys_root, "usbtmc*")),
                   key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0))
    for node in nodes:
        name = os.path.basename(node)
        usb_dir = os.path.realpath(os.path.join(node, "device", ".."))
        vid = _read_sysfs(os.path.join(usb_dir, "idVendor")).lower()
        pid = _read_sysfs(os.path.join(usb_dir, "idProduct")).lower()
        dev = os.path.join(dev_root, name)
        found.append({
            "path": dev,
            "vid": vid,
            "pid": pid,
            "vendor": VENDORS.get(vid, _read_sysfs(os.path.join(usb_dir, "manufacturer")) or "未知"),
            "product": _read_sysfs(os.path.join(usb_dir, "product")),
            "serial": _read_sysfs(os.path.join(usb_dir, "serial")),
            "accessible": os.access(dev, os.R_OK | os.W_OK),
            "exists": os.path.exists(dev),
        })
    if not found:
        for dev in sorted(glob.glob(os.path.join(dev_root, "usbtmc*"))):
            found.append({"path": dev, "vid": "", "pid": "", "vendor": "未知", "product": "",
                          "serial": "", "accessible": os.access(dev, os.R_OK | os.W_OK),
                          "exists": True})
    return found


def find_usbtmc(vids: tuple[str, ...], exclude: tuple[str, ...] = ADCMT_VIDS) -> str | None:
    """按 VID 自动选择 usbtmc 节点；vids 为空时选第一个不在 exclude 里的节点。"""
    for item in scan_usbtmc():
        if vids and item["vid"] in vids:
            return item["path"]
        if not vids and item["vid"] not in exclude:
            return item["path"]
    return None


def resolve_usbtmc(path: str = "", vids: tuple[str, ...] = (),
                   exclude: tuple[str, ...] = ADCMT_VIDS,
                   vendor_name: str = "") -> str | None:
    """解析 SCPI 仪器的 USBTMC 节点，避免在插拔顺序变化导致节点号漂移时误连万用表或其它仪器。"""
    items = scan_usbtmc()
    if path:
        real = os.path.realpath(path)
        matched = next((it for it in items
                        if it["path"] == path or os.path.realpath(it["path"]) == real), None)
        if matched and matched["vid"]:
            bad_vid = (vids and matched["vid"] not in vids) or (not vids and matched["vid"] in exclude)
            if bad_vid:
                for it in items:
                    if vids and it["vid"] in vids:
                        return it["path"]
                found_desc = f"{matched['vendor']} {matched['product']}".strip()
                target_desc = vendor_name or ("/".join(vids) if vids else "目标 SCPI")
                raise TransportError(
                    f"{path} 当前是 {found_desc}（VID {matched['vid']}），不是 {target_desc}；"
                    "USB 插拔顺序变化会改变节点号，建议在连接设置中选「自动识别」"
                )
        return path
    for it in items:
        if vids and it["vid"] in vids:
            return it["path"]
        if not vids and it["vid"] not in exclude:
            return it["path"]
    return None
