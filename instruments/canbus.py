"""CAN 总线分析仪：CANable 全系列（slcan / candleLight 固件）自动识别，另支持任意 SocketCAN 网卡与模拟器。

支持的硬件与识别方式（插上即可，「自动识别」按下面顺序挑第一个）：

  型号 / 固件                         USB ID       Linux 下的形态        后端
  CANable 2.0 / 2.5 slcan 固件（FD）   16d0:117e    /dev/ttyACMx          slcan 串口（支持 CAN FD，Y2/Y5）
  CANable 1.0 / Pro slcan 固件         ad50:60c4    /dev/ttyACMx          slcan 串口（经典 CAN）
  CANable 各型号 candleLight 固件      1d50:606f    can0…（内核 gs_usb）  SocketCAN（FD 取决于固件与内核）
  已由 slcand 挂成网卡的 slcan 设备    —            slcan0…               SocketCAN
  其它 SocketCAN 网卡 / vcan           —            canX / vcanX          SocketCAN（vcan 不参与自动识别）

slcan 协议要点（来源 normaldotcom/canable-fw、canable2-fw 的 src/slcan.c）：
  命令以 \\r 结尾；固件对命令既不回 ACK 也不回 NACK（Elmüsoft 2.5 固件旧模式会回 \\r / \\a，同样兼容）。
  O 打开、C 关闭、S0–S8 标称速率（10k 20k 50k 100k 125k 250k 500k 750k 1M，2.0 另有 S9 = 83.3k）、
  Y2 / Y5 数据段 2 / 5 Mbit/s（仅 2.0）、M0/M1 正常 / 只听、A0/A1 自动重发、V 版本（\\r 结尾）。
  帧：t/T 数据帧、r/R 远程帧、d/D FD 帧、b/B FD+BRS 帧；标准 ID 3 位、扩展 ID 8 位十六进制，
  其后 1 位 DLC（FD 下 9–F 表示 12/16/20/24/32/48/64 字节）、数据、\\r。收到的帧不带时间戳。

SocketCAN 改比特率需要 CAP_NET_ADMIN：程序先直接执行 ip，失败再试 sudo -n ip；
都不行且网卡已经 up 时沿用当前设置并给出提示，网卡未 up 时报错并给出需要手动执行的命令。
"""

from __future__ import annotations

import csv
import glob
import io
import json
import logging
import math
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .base import InstrumentError
from .transport import SerialTransport, TransportError, TransportTimeout

LOG = logging.getLogger("can")

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_EFF_MASK = 0x1FFFFFFF
CAN_SFF_MASK = 0x7FF
CANFD_BRS, CANFD_ESI = 0x01, 0x02

FD_DLC = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)
FD_LENGTHS = FD_DLC

# 帧标志位（发给网页的紧凑格式）
F_EXT, F_RTR, F_FD, F_BRS, F_ESI, F_ERR = 1, 2, 4, 8, 16, 32

SLCAN_BITRATES = {10000: "0", 20000: "1", 50000: "2", 100000: "3", 125000: "4", 250000: "5",
                  500000: "6", 750000: "7", 1000000: "8", 83333: "9"}
SLCAN_DBITRATES = {2000000: "2", 5000000: "5"}
ALL_BITRATES = (10000, 20000, 50000, 83333, 100000, 125000, 250000, 500000, 750000, 800000, 1000000)
SOCKETCAN_DBITRATES = (1000000, 2000000, 4000000, 5000000, 8000000)

MAX_FRAMES = 100_000          # 内存里保留的最近帧数
PUSH_INTERVAL = 0.15          # 网页推送间隔（秒）
PUSH_MAX = 400                # 每次推送最多的帧数（超出的只计数，网页可按 seq 拉取）


# ---------------------------------------------------------------------------
# 帧
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class Frame:
    id: int
    data: bytes = b""
    ext: bool = False
    rtr: bool = False
    fd: bool = False
    brs: bool = False
    esi: bool = False
    err: bool = False
    dlc: int = -1                 # 远程帧的请求长度；其它帧 = len(data)
    t: float = field(default_factory=time.time)
    note: str = ""

    @property
    def length(self) -> int:
        return self.dlc if self.rtr and self.dlc >= 0 else len(self.data)

    @property
    def flags(self) -> int:
        return ((F_EXT if self.ext else 0) | (F_RTR if self.rtr else 0) | (F_FD if self.fd else 0)
                | (F_BRS if self.brs else 0) | (F_ESI if self.esi else 0) | (F_ERR if self.err else 0))


def len_to_dlc(n: int) -> int:
    for code, ln in enumerate(FD_DLC):
        if ln >= n:
            return code
    raise ValueError("CAN FD 数据最多 64 字节")


def fd_pad(data: bytes) -> bytes:
    """CAN FD 只能发 0–8、12、16、20、24、32、48、64 字节，不足时补 0。"""
    return data + bytes(FD_DLC[len_to_dlc(len(data))] - len(data))


def make_frame(d: dict) -> Frame:
    """网页 / HTTP 接口给的字典 → Frame，并检查取值。"""
    try:
        fid = d.get("id")
        fid = int(fid, 16) if isinstance(fid, str) else int(fid)
    except (TypeError, ValueError) as exc:
        raise InstrumentError("ID 必须是十六进制数，例如 123 或 18FEF100", "bad_request") from exc
    ext = bool(d.get("ext")) or fid > CAN_SFF_MASK
    if fid < 0 or fid > (CAN_EFF_MASK if ext else CAN_SFF_MASK):
        raise InstrumentError("ID 超出范围（标准帧 0–7FF，扩展帧 0–1FFFFFFF）", "bad_request")
    fd, rtr = bool(d.get("fd")), bool(d.get("rtr"))
    if fd and rtr:
        raise InstrumentError("CAN FD 没有远程帧", "bad_request")
    raw = d.get("data", "")
    if isinstance(raw, (list, tuple)):
        try:
            data = bytes(int(x) & 0xFF for x in raw)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("数据字节无效", "bad_request") from exc
    else:
        text = re.sub(r"[\s,.:\-_]|0x", "", str(raw or ""), flags=re.I)
        if len(text) % 2 or not re.fullmatch(r"[0-9A-Fa-f]*", text):
            raise InstrumentError("数据应为十六进制字节，例如 11 22 33 或 112233", "bad_request")
        data = bytes.fromhex(text)
    if rtr:
        try:
            dlc = int(d.get("dlc", len(data)) or 0)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("DLC 必须是整数", "bad_request") from exc
        if not 0 <= dlc <= 8:
            raise InstrumentError("远程帧 DLC 范围 0–8", "bad_request")
        return Frame(fid, b"", ext=ext, rtr=True, dlc=dlc)
    if fd:
        if len(data) > 64:
            raise InstrumentError("CAN FD 数据最多 64 字节", "bad_request")
        return Frame(fid, fd_pad(data), ext=ext, fd=True, brs=bool(d.get("brs")))
    if len(data) > 8:
        raise InstrumentError("经典 CAN 数据最多 8 字节（更长请勾选 CAN FD）", "bad_request")
    return Frame(fid, data, ext=ext)


def parse_cansend(text: str) -> Frame:
    """can-utils cansend 写法：123#1122、12345678#、123#R、123#R4、123##1AABB（FD，标志 1=BRS）。"""
    t = text.strip()
    m = re.fullmatch(r"([0-9A-Fa-f]{1,8})#(#([0-9A-Fa-f])|R(\d)?|)([0-9A-Fa-f.]*)", t)
    if not m:
        raise InstrumentError("帧格式：ID#数据，例如 123#11223344、18FEF100#00FF、123#R、123##1AABBCC（FD）",
                              "bad_request")
    sid, mid, fdflags, rlen, data = m.groups()
    ext = len(sid) > 3
    if not ext and int(sid, 16) > CAN_SFF_MASK:
        raise InstrumentError("3 位 ID 是标准帧，最大 7FF；扩展帧请写满 8 位，例如 00000800#", "bad_request")
    if mid.startswith("R"):
        return make_frame({"id": sid, "ext": ext, "rtr": True, "dlc": int(rlen or 0)})
    d = {"id": sid, "ext": ext, "data": data.replace(".", "")}
    if mid.startswith("#"):
        d.update(fd=True, brs=bool(int(fdflags, 16) & CANFD_BRS))
    return make_frame(d)


def format_cansend(f: Frame) -> str:
    sid = f"{f.id:08X}" if f.ext else f"{f.id:03X}"
    if f.err:
        return f"{(f.id | CAN_ERR_FLAG):08X}#{f.data.hex().upper()}"
    if f.rtr:
        return f"{sid}#R{f.length if f.length else ''}"
    if f.fd:
        return f"{sid}##{(CANFD_BRS if f.brs else 0) | (CANFD_ESI if f.esi else 0):X}{f.data.hex().upper()}"
    return f"{sid}#{f.data.hex().upper()}"


def frame_bits(f: Frame) -> tuple[float, float]:
    """估算一帧在总线上占的位数：(仲裁速率下的位数, 数据速率下的位数)。含平均位填充与帧间隔。"""
    n = len(f.data)
    if not f.fd:
        base = (64 if f.ext else 44) + (0 if f.rtr else 8 * n)
        return base * 1.1 + 3, 0.0
    arb = (32 if f.ext else 13) + 3                      # SOF、ID、RRS/IDE、FDF、res、BRS
    data = 4 + 1 + 8 * n + (17 if n <= 16 else 21) + 5   # ESI、DLC、数据、CRC、填充计数等
    tail = 3 + 7 + 3                                     # CRC 界定、ACK、EOF、IFS
    if f.brs:
        return (arb + tail) * 1.1, data * 1.1
    return (arb + data + tail) * 1.1, 0.0


# ---------------------------------------------------------------------------
# slcan 编解码
# ---------------------------------------------------------------------------
def slcan_encode(f: Frame) -> str:
    sid = f"{f.id:08X}" if f.ext else f"{f.id:03X}"
    if f.fd:
        c = ("B" if f.brs else "D") if f.ext else ("b" if f.brs else "d")
        data = fd_pad(f.data)
        return f"{c}{sid}{len_to_dlc(len(data)):X}{data.hex().upper()}"
    if f.rtr:
        return f"{'R' if f.ext else 'r'}{sid}{max(0, f.length):X}"
    return f"{'T' if f.ext else 't'}{sid}{len(f.data):X}{f.data.hex().upper()}"


def slcan_decode(line: str, t: float | None = None) -> Frame | None:
    """一行 slcan 应答 → Frame；不是帧的行返回 None，帧格式坏了抛 ValueError。"""
    if not line or line[0] not in "tTrRdDbB":
        return None
    c = line[0]
    ext = c in "TRDB"
    n = 8 if ext else 3
    if len(line) < 2 + n:
        raise ValueError(f"帧太短：{line!r}")
    fid = int(line[1:1 + n], 16)
    dlc = int(line[1 + n], 16)
    fd, rtr = c in "dDbB", c in "rR"
    f = Frame(fid, b"", ext=ext, rtr=rtr, fd=fd, brs=c in "bB", t=t or time.time())
    if rtr:
        f.dlc = min(dlc, 8)
        return f
    ln = FD_DLC[dlc] if fd else dlc
    if not fd and dlc > 8:
        raise ValueError(f"经典帧 DLC 超过 8：{line!r}")
    hexdata = line[2 + n:2 + n + 2 * ln]
    if len(hexdata) != 2 * ln:
        raise ValueError(f"数据长度不符：{line!r}")
    f.data = bytes.fromhex(hexdata)
    return f


# ---------------------------------------------------------------------------
# 自动识别
# ---------------------------------------------------------------------------
SLCAN_USB = {
    ("16d0", "117e"): ("CANable 2.0（slcan 固件，CAN FD）", True),
    ("ad50", "60c4"): ("CANable 1.0 / Pro（slcan 固件）", False),
}
GS_USB = {("1d50", "606f"): "CANable / candleLight（gs_usb 固件）"}


def _rd(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _usb_dir_of(path: str) -> str:
    """从接口目录向上找到带 idVendor 的 USB 设备目录。"""
    p = os.path.realpath(path)
    for _ in range(4):
        if os.path.exists(os.path.join(p, "idVendor")):
            return p
        p = os.path.dirname(p)
    return ""


def _usb_info(usb_dir: str) -> dict:
    if not usb_dir:
        return {"vid": "", "pid": "", "product": "", "manufacturer": "", "serial": ""}
    return {"vid": _rd(os.path.join(usb_dir, "idVendor")).lower(), "pid": _rd(os.path.join(usb_dir, "idProduct")).lower(),
            "product": _rd(os.path.join(usb_dir, "product")), "manufacturer": _rd(os.path.join(usb_dir, "manufacturer")),
            "serial": _rd(os.path.join(usb_dir, "serial"))}


def classify_slcan(info: dict) -> tuple[str, bool, str] | None:
    """USB 信息 → (型号说明, 是否支持 FD, 可信度 high/low)；不像 CANable 时返回 None。"""
    key = (info.get("vid", ""), info.get("pid", ""))
    product = info.get("product", "")
    low = product.lower()
    if key in SLCAN_USB:
        label, fd = SLCAN_USB[key]
        if "2.5" in product:
            label = "CANable 2.5（slcan 固件，CAN FD）"
        return label, fd, "high"
    if "canable" in low:
        fd = low.startswith("canable2") or "2.5" in low or "2.0" in low or " fd" in low
        return (f"{product.split(' ')[0]}（slcan 固件{'，CAN FD' if fd else ''}）", fd, "high")
    if "slcan" in low or (key == ("0483", "5740") and "can" in low):
        return (f"slcan 兼容设备（{product or key[0] + ':' + key[1]}）", False, "low")
    return None


def tty_usb_info(dev_path: str, sys_root: str = "/sys") -> dict:
    name = os.path.basename(os.path.realpath(dev_path))
    return _usb_info(_usb_dir_of(os.path.join(sys_root, "class", "tty", name, "device")))


def ip_details(iface: str | None = None) -> list | dict | None:
    """ip -details -json link show [dev IFACE]；没有 ip 或失败时返回 None。"""
    cmd = ["ip", "-details", "-statistics", "-json", "link", "show"] + (["dev", iface] if iface else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout or "[]")
    except ValueError:
        return None
    if iface:
        return data[0] if data else None
    return data


def _link_summary(d: dict | None) -> dict:
    """从 ip -details 结果里取出 CAN 相关信息。"""
    if not d:
        return {}
    li = d.get("linkinfo") or {}
    info = li.get("info_data") or {}
    bt = info.get("bittiming") or {}
    dbt = info.get("data_bittiming") or {}
    berr = info.get("berr_counter") or {}
    ctrl = [str(x).upper() for x in (info.get("ctrlmode") or [])]
    return {
        "kind": li.get("info_kind", ""),
        "up": "UP" in (d.get("flags") or []),
        "operstate": d.get("operstate", ""),
        "mtu": d.get("mtu"),
        "state": info.get("state", ""),
        "bitrate": bt.get("bitrate"),
        "sample_point": bt.get("sample_point"),
        "data_bitrate": dbt.get("bitrate"),
        "fd_capable": "data_bittiming_const" in info,
        "fd_on": "FD" in ctrl or d.get("mtu") == 72,
        "listen_only": "LISTEN-ONLY" in ctrl,
        "tx_err": berr.get("tx"),
        "rx_err": berr.get("rx"),
        "restarts": (info.get("restart_ms") is not None) and (li.get("info_xstats") or {}).get("restart"),
        "bus_off": (li.get("info_xstats") or {}).get("bus_off"),
        "clock": (info.get("clock") or None),
    }


def scan_can(sys_root: str = "/sys", dev_root: str = "/dev", with_ip: bool = True) -> list[dict]:
    """列出可用的 CAN 接口，按「自动识别」的优先级排序。每项带 auto=True/False（是否会被自动选中）。"""
    out: list[dict] = []
    by_id = {}
    for link in glob.glob(os.path.join(dev_root, "serial", "by-id", "*")):
        by_id[os.path.realpath(link)] = link
    # 1) slcan 串口（CANable slcan 固件）
    for tty in sorted(glob.glob(os.path.join(sys_root, "class", "tty", "ttyACM*"))
                      + glob.glob(os.path.join(sys_root, "class", "tty", "ttyUSB*"))):
        name = os.path.basename(tty)
        info = _usb_info(_usb_dir_of(os.path.join(tty, "device")))
        cls = classify_slcan(info)
        if not cls:
            continue
        label, fd, conf = cls
        dev = os.path.join(dev_root, name)
        out.append({"kind": "slcan", "path": dev, "iface": "", "label": label, "fd": fd, "confidence": conf,
                    "by_id": by_id.get(os.path.realpath(dev), ""), **info,
                    "accessible": os.access(dev, os.R_OK | os.W_OK), "auto": conf == "high",
                    "rank": 0 if conf == "high" else 5})
    # 2) SocketCAN 网卡
    links = {}
    if with_ip:
        for d in ip_details() or []:
            if isinstance(d, dict) and d.get("ifname"):
                links[d["ifname"]] = d
    gs_dirs_with_net = set()
    for net in sorted(glob.glob(os.path.join(sys_root, "class", "net", "*"))):
        if _rd(os.path.join(net, "type")) != "280":          # ARPHRD_CAN
            continue
        name = os.path.basename(net)
        drv_link = os.path.join(net, "device", "driver")
        driver = os.path.basename(os.path.realpath(drv_link)) if os.path.exists(drv_link) else ""
        usb_dir = _usb_dir_of(os.path.join(net, "device")) if os.path.exists(os.path.join(net, "device")) else ""
        info = _usb_info(usb_dir)
        summ = _link_summary(links.get(name))
        kind = summ.get("kind") or ("vcan" if not driver else "can")
        if not driver and kind == "vcan":
            driver = "vcan"
        if driver == "gs_usb" or (info["vid"], info["pid"]) in GS_USB:
            label, rank = GS_USB.get((info["vid"], info["pid"]), f"gs_usb 设备（{info['product'] or name}）"), 1
            if info["product"] and "canable" in info["product"].lower():
                label = f"{info['product']}（candleLight / gs_usb 固件）"
            gs_dirs_with_net.add(usb_dir)
        elif driver == "slcan" or name.startswith("slcan"):
            label, rank = "slcan 网卡（由 slcand 挂接）", 2
        elif driver == "vcan":
            label, rank = "虚拟 CAN（vcan，仅本机）", 9
        else:
            label, rank = f"SocketCAN 网卡（{driver or kind}{'，' + info['product'] if info['product'] else ''}）", 3
        out.append({"kind": "socketcan", "path": "", "iface": name, "label": label, "driver": driver,
                    "fd": bool(summ.get("fd_capable") or summ.get("fd_on")), "confidence": "high", **info,
                    "link": summ, "accessible": True, "auto": rank < 9, "rank": rank})
    # 3) 插着 candleLight 设备但内核没有建出网卡
    for udir in sorted(glob.glob(os.path.join(sys_root, "bus", "usb", "devices", "*"))):
        info = _usb_info(udir if os.path.exists(os.path.join(udir, "idVendor")) else "")
        if (info["vid"], info["pid"]) in GS_USB and os.path.realpath(udir) not in {os.path.realpath(d) for d in gs_dirs_with_net if d}:
            out.append({"kind": "hint", "path": "", "iface": "", "label": f"{GS_USB[(info['vid'], info['pid'])]}：没有对应的 CAN 网卡",
                        "fd": False, "confidence": "high", **info, "accessible": False, "auto": False, "rank": 8,
                        "hint": "内核没有加载 gs_usb 驱动。执行 sudo modprobe gs_usb 后重新扫描。"})
    out.sort(key=lambda x: (x["rank"], x.get("path") or x.get("iface")))
    return out


# ---------------------------------------------------------------------------
# 后端：slcan 串口
# ---------------------------------------------------------------------------
class _BusBase:
    backend = ""
    fd_capable = False
    can_set_bitrate = True

    def __init__(self, on_frame, on_fail, log):
        self.on_frame = on_frame
        self.on_fail = on_fail
        self.log = log
        self.wlock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.info: dict = {}
        self.warning = ""
        self.listen_only = False

    def _start_reader(self, name):
        self._thread = threading.Thread(target=self._reader_guard, name=name, daemon=True)
        self._thread.start()

    def _reader_guard(self):
        try:
            self._reader()
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                LOG.warning("CAN 接收线程退出：%s", exc)
                self.on_fail(exc)

    def _join(self):
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(1.0)

    def bitrates(self) -> list:
        return list(ALL_BITRATES)

    def dbitrates(self) -> list:
        return []

    def link_state(self) -> dict:
        return {}


class SlcanBus(_BusBase):
    backend = "slcan"

    def __init__(self, path: str, fd_capable: bool, on_frame, on_fail, log, label: str = ""):
        super().__init__(on_frame, on_fail, log)
        self.path = path
        self.fd_capable = fd_capable
        self.label = label
        self.tr: SerialTransport | None = None
        self._text: deque = deque(maxlen=50)
        self._text_ev = threading.Condition()
        self.nacks = 0
        self.bad_lines = 0
        self.version = ""

    def describe(self) -> str:
        return f"slcan {self.path}"

    def bitrates(self) -> list:
        return [b for b in ALL_BITRATES if b in SLCAN_BITRATES and (b != 83333 or self.fd_capable)]

    def dbitrates(self) -> list:
        return sorted(SLCAN_DBITRATES) if self.fd_capable else []

    def _write(self, cmd: str, log: bool = True):
        if self.tr is None:
            raise TransportError("串口未打开")
        with self.wlock:
            self.tr._send((cmd + "\r").encode("ascii"))
        if log:
            self.log("tx", cmd)

    def open(self, bitrate: int, dbitrate: int, fd: bool, listen_only: bool):
        if bitrate not in SLCAN_BITRATES or (bitrate == 83333 and not self.fd_capable):
            raise InstrumentError(f"slcan 固件不支持 {bitrate} bit/s，可选：" +
                                  "、".join(_fmt_rate(b) for b in self.bitrates()), "bad_request")
        if fd and not self.fd_capable:
            raise InstrumentError("这只 CANable 的 slcan 固件不支持 CAN FD（需要 CANable 2.x）", "bad_request")
        if fd and dbitrate not in SLCAN_DBITRATES:
            raise InstrumentError("CANable 2.0 slcan 固件的数据段速率只能选 2 M 或 5 M", "bad_request")
        try:
            self.tr = SerialTransport(self.path, 115200, timeout=1.0)
        except TransportError as exc:
            msg = str(exc)
            if "Device or resource busy" in msg or "资源忙" in msg:
                msg += "（串口被其它程序占用，例如 slcand、ModemManager 或另一个上位机）"
            raise InstrumentError(msg, "connect_failed") from exc
        self._start_reader(f"slcan-{os.path.basename(self.path)}")
        self._write("", log=False)              # 清掉固件缓冲里可能残留的半条命令
        self._write("C")
        time.sleep(0.05)
        self.version = self.query_text("V", 0.4)
        self._write("S" + SLCAN_BITRATES[bitrate])
        if self.fd_capable and dbitrate in SLCAN_DBITRATES:
            self._write("Y" + SLCAN_DBITRATES[dbitrate])
        self._write("M1" if listen_only else "M0")
        self._write("A1")
        self._write("O")
        self.listen_only = listen_only
        self.info = {"bitrate": bitrate, "data_bitrate": dbitrate if self.fd_capable else None, "fd": fd,
                     "listen_only": listen_only}

    def query_text(self, cmd: str, wait: float = 0.3) -> str:
        """发命令，收集 wait 秒内收到的非帧文本（V、E 等的应答）。"""
        with self._text_ev:
            self._text.clear()
        self._write(cmd)
        deadline = time.monotonic() + wait
        got = []
        with self._text_ev:
            while True:
                while self._text:
                    got.append(self._text.popleft())
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._text_ev.wait(left)
        return " ".join(g for g in got if g).strip()

    def _reader(self):
        buf = b""
        while not self._stop.is_set():
            try:
                chunk = self.tr._recv(4096, time.monotonic() + 0.2)
            except TransportTimeout:
                if buf.startswith(b"CANable Error Register:"):          # E 的应答没有 \r
                    self._text_line(buf.decode("ascii", "replace"))
                    buf = b""
                continue
            except TransportError:
                if self._stop.is_set():
                    return
                raise
            now = time.time()
            buf += chunk
            while True:
                i = buf.find(b"\r")
                j = buf.find(b"\a")
                if j >= 0 and (i < 0 or j < i):                       # 旧式 NACK
                    self.nacks += 1
                    self.log("err", "设备回 BEL（命令被拒绝）")
                    buf = buf[j + 1:]
                    continue
                if i < 0:
                    if len(buf) > 512:
                        buf = b""
                    break
                line, buf = buf[:i].decode("ascii", "replace").strip("\n "), buf[i + 1:]
                if not line:
                    continue
                if line.startswith("CANable Error Register:"):
                    m = re.match(r"(CANable Error Register: [0-9A-F]+)(.*)", line)
                    if m:
                        self._text_line(m.group(1))
                        line = m.group(2)
                        if not line:
                            continue
                try:
                    f = slcan_decode(line, now)
                except ValueError:
                    self.bad_lines += 1
                    self._text_line(line)
                    continue
                if f is None:
                    if line not in ("z", "Z"):                         # Lawicel 发送确认
                        self._text_line(line)
                    continue
                self.on_frame(f, "rx")

    def _text_line(self, text: str):
        self.log("rx", text)
        with self._text_ev:
            self._text.append(text)
            self._text_ev.notify_all()

    def send(self, f: Frame):
        if self.listen_only:
            raise InstrumentError("当前为只听模式，不能发送", "bad_request")
        if f.fd and not (self.fd_capable and self.info.get("fd")):
            raise InstrumentError("CAN FD 未开启（在总线设置里打开 CAN FD）", "bad_request")
        self._write(slcan_encode(f), log=False)

    def raw(self, cmd: str) -> str:
        if cmd.upper().startswith("X"):
            raise InstrumentError("X 不是 CANable 固件命令（2.0 固件会把它当成数据帧发出）", "bad_request")
        return self.query_text(cmd, 0.4)

    def close(self):
        if self.tr is not None:
            try:
                self._write("C")
            except Exception:  # noqa: BLE001
                pass
        self._join()
        t, self.tr = self.tr, None
        if t is not None:
            t.close()


# ---------------------------------------------------------------------------
# 后端：SocketCAN（candleLight / gs_usb、slcand、其它 CAN 网卡）
# ---------------------------------------------------------------------------
ERR_CLASS = [(0x001, "发送超时"), (0x002, "仲裁丢失"), (0x004, "控制器"), (0x008, "协议错误"),
             (0x010, "收发器"), (0x020, "无 ACK"), (0x040, "总线关闭（Bus-off）"), (0x080, "总线错误"),
             (0x100, "控制器已重启")]
ERR_CTRL = [(0x01, "接收溢出"), (0x02, "发送溢出"), (0x04, "接收警告"), (0x08, "发送警告"),
            (0x10, "接收被动"), (0x20, "发送被动"), (0x40, "恢复主动")]
ERR_PROT = [(0x01, "单比特错误"), (0x02, "帧格式错误"), (0x04, "位填充错误"), (0x08, "显性位错误"),
            (0x10, "隐性位错误"), (0x20, "总线过载"), (0x40, "主动错误标志"), (0x80, "发送时出错")]


def describe_error(cls: int, data: bytes) -> str:
    d = data + bytes(8 - len(data)) if len(data) < 8 else data
    parts = [name for bit, name in ERR_CLASS if cls & bit]
    if cls & 0x004 and d[1]:
        parts.append("/".join(name for bit, name in ERR_CTRL if d[1] & bit))
    if cls & 0x008 and d[2]:
        parts.append("/".join(name for bit, name in ERR_PROT if d[2] & bit))
    if cls & 0x200:
        parts.append(f"TEC={d[6]} REC={d[7]}")
    return "，".join(p for p in parts if p) or f"错误帧 0x{cls:X}"


def _ip_fix_hint(iface: str, bitrate: int, dbitrate: int, fd: bool, listen_only: bool) -> str:
    args = f"bitrate {bitrate}" + (f" dbitrate {dbitrate} fd on" if fd else "") + \
        (" listen-only on" if listen_only else "") + " restart-ms 100"
    return (f"sudo ip link set {iface} down && sudo ip link set {iface} type can {args} && "
            f"sudo ip link set {iface} up")


class SocketCanBus(_BusBase):
    backend = "socketcan"

    def __init__(self, iface: str, on_frame, on_fail, log, label: str = ""):
        super().__init__(on_frame, on_fail, log)
        self.iface = iface
        self.label = label
        self.sock: socket.socket | None = None
        self.kind = ""
        self._link_cache = ({}, 0.0)

    def describe(self) -> str:
        return f"SocketCAN {self.iface}"

    def dbitrates(self) -> list:
        return list(SOCKETCAN_DBITRATES) if self.fd_capable else []

    def _ip(self, args: list) -> tuple[bool, str]:
        """执行 ip 命令；没有权限时再试 sudo -n。返回 (成功, 错误信息)。"""
        last = ""
        for prefix in ([], ["sudo", "-n"]):
            if prefix and not shutil.which("sudo"):
                break
            cmd = prefix + ["ip"] + args
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                last = str(exc)
                continue
            self.log("tx", " ".join(cmd))
            if r.returncode == 0:
                return True, ""
            last = (r.stderr or r.stdout).strip()
            self.log("err", last)
            if "not permitted" not in last.lower() and "password" not in last.lower() and "sudo" not in last.lower():
                break
        return False, last

    def open(self, bitrate: int, dbitrate: int, fd: bool, listen_only: bool):
        if not hasattr(socket, "AF_CAN"):
            raise InstrumentError("当前系统的 Python 不支持 SocketCAN（需要 Linux）", "connect_failed")
        if not os.path.exists(f"/sys/class/net/{self.iface}"):
            raise InstrumentError(f"没有 CAN 网卡 {self.iface}（ip link 里看不到）", "connect_failed")
        link = _link_summary(ip_details(self.iface))
        self.kind = link.get("kind") or ""
        self.fd_capable = bool(link.get("fd_capable") or link.get("fd_on") or self.kind == "vcan")
        if fd and not self.fd_capable:
            raise InstrumentError(f"{self.iface} 不支持 CAN FD（驱动没有数据段时序参数）", "bad_request")
        self.can_set_bitrate = self.kind == "can"
        if self.kind == "can":
            want_fd = bool(fd)
            same = (link.get("up") and link.get("bitrate") == bitrate and bool(link.get("fd_on")) == want_fd
                    and (not want_fd or link.get("data_bitrate") == dbitrate)
                    and bool(link.get("listen_only")) == bool(listen_only))
            if not same:
                args = ["type", "can", "bitrate", str(bitrate)]
                if self.fd_capable:
                    args += (["dbitrate", str(dbitrate), "fd", "on"] if want_fd else ["fd", "off"])
                args += ["listen-only", "on" if listen_only else "off", "restart-ms", "100"]
                ok1, e1 = self._ip(["link", "set", self.iface, "down"])
                ok2, e2 = self._ip(["link", "set", self.iface] + args) if ok1 else (False, e1)
                ok3, e3 = self._ip(["link", "set", self.iface, "up"])
                if not (ok1 and ok2 and ok3):
                    link = _link_summary(ip_details(self.iface))
                    hint = _ip_fix_hint(self.iface, bitrate, dbitrate, want_fd, listen_only)
                    if not link.get("up"):
                        raise InstrumentError(f"无法配置 {self.iface}（{e2 or e1 or e3}）。"
                                              f"需要 root 权限，请在终端执行：{hint}", "connect_failed")
                    self.warning = (f"没有权限修改 {self.iface} 的比特率，沿用当前 "
                                    f"{_fmt_rate(link.get('bitrate'))}{' / ' + _fmt_rate(link.get('data_bitrate')) if link.get('fd_on') else ''}。"
                                    f"要改请执行：{hint}")
                link = _link_summary(ip_details(self.iface))
        elif not link.get("up"):
            ok, e = self._ip(["link", "set", self.iface, "up"])
            if not ok:
                raise InstrumentError(f"{self.iface} 没有启用，且无权限启用（{e}）。请执行：sudo ip link set {self.iface} up",
                                      "connect_failed")
            link = _link_summary(ip_details(self.iface))
        s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        try:
            if self.fd_capable:
                s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1)
            s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_ERR_FILTER, struct.pack("=I", CAN_EFF_MASK))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_TIMESTAMP, 1)
            s.bind((self.iface,))
            s.settimeout(0.2)
        except OSError as exc:
            s.close()
            raise InstrumentError(f"打开 {self.iface} 失败：{exc}", "connect_failed") from exc
        self.sock = s
        eff_fd = bool(link.get("fd_on")) if self.kind == "can" else (fd and self.fd_capable)
        self.listen_only = bool(link.get("listen_only")) if self.kind == "can" else bool(listen_only)
        self.info = {"bitrate": link.get("bitrate") or (bitrate if self.kind != "can" else None),
                     "data_bitrate": link.get("data_bitrate") if eff_fd else None, "fd": eff_fd,
                     "listen_only": self.listen_only, "kind": self.kind}
        self._start_reader(f"socketcan-{self.iface}")

    def _reader(self):
        anc = socket.CMSG_SPACE(16)
        while not self._stop.is_set():
            try:
                data, ancdata, _flags, _addr = self.sock.recvmsg(72, anc)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                raise
            t = time.time()
            for level, typ, cdata in ancdata:
                if level == socket.SOL_SOCKET and typ == socket.SO_TIMESTAMP and len(cdata) >= 16:
                    sec, usec = struct.unpack("=qq", cdata[:16])
                    t = sec + usec / 1e6
            f = self.unpack(data, t)
            if f is not None:
                self.on_frame(f, "rx")

    @staticmethod
    def unpack(data: bytes, t: float | None = None) -> Frame | None:
        if len(data) < 16:
            return None
        can_id, ln, flags = struct.unpack_from("=IBB", data)
        fd = len(data) >= 72
        ln = min(ln, 64 if fd else 8)
        payload = bytes(data[8:8 + ln])
        if can_id & CAN_ERR_FLAG:
            cls = can_id & CAN_EFF_MASK
            return Frame(cls, payload, err=True, t=t or time.time(), note=describe_error(cls, payload))
        ext = bool(can_id & CAN_EFF_FLAG)
        fid = can_id & (CAN_EFF_MASK if ext else CAN_SFF_MASK)
        if can_id & CAN_RTR_FLAG and not fd:
            return Frame(fid, b"", ext=ext, rtr=True, dlc=ln, t=t or time.time())
        return Frame(fid, payload, ext=ext, fd=fd, brs=fd and bool(flags & CANFD_BRS),
                     esi=fd and bool(flags & CANFD_ESI), t=t or time.time())

    @staticmethod
    def pack(f: Frame) -> bytes:
        can_id = f.id | (CAN_EFF_FLAG if f.ext else 0) | (CAN_RTR_FLAG if f.rtr else 0)
        if f.fd:
            data = fd_pad(f.data)
            return struct.pack("=IBBBB64s", can_id, len(data), CANFD_BRS if f.brs else 0, 0, 0, data)
        return struct.pack("=IB3x8s", can_id, f.length if f.rtr else len(f.data), f.data)

    def send(self, f: Frame):
        if self.listen_only:
            raise InstrumentError("当前为只听模式，不能发送", "bad_request")
        if f.fd and not self.info.get("fd"):
            raise InstrumentError("CAN FD 未开启（在总线设置里打开 CAN FD）", "bad_request")
        try:
            with self.wlock:
                self.sock.send(self.pack(f))
        except OSError as exc:
            if exc.errno == 105:            # ENOBUFS：发送队列满（多半是总线上没有其它节点应答）
                raise InstrumentError("发送队列已满：总线上可能没有其它节点应答 ACK，或总线已关闭", "io_error") from exc
            if exc.errno == 100:            # ENETDOWN
                raise InstrumentError(f"{self.iface} 已关闭（ENETDOWN）", "io_error") from exc
            raise InstrumentError(f"发送失败：{exc}", "io_error") from exc

    def link_state(self) -> dict:
        cached, at = self._link_cache
        if time.monotonic() - at < 1.5:
            return cached
        st = _link_summary(ip_details(self.iface))
        self._link_cache = (st, time.monotonic())
        return st

    def raw(self, cmd: str) -> str:
        raise InstrumentError("SocketCAN 网卡没有原始命令；终端里可以输入 123#1122 这样的帧直接发送", "bad_request")

    def close(self):
        self._join()
        s, self.sock = self.sock, None
        if s is not None:
            s.close()


# ---------------------------------------------------------------------------
# 后端：模拟器（几个虚拟 ECU + OBD-II 应答）
# ---------------------------------------------------------------------------
class SimBus(_BusBase):
    backend = "sim"
    fd_capable = True

    def __init__(self, on_frame, on_fail, log):
        super().__init__(on_frame, on_fail, log)
        self.t0 = time.monotonic()
        self.counter = 0
        self.rpm = 800.0
        self.speed = 0.0
        self.coolant = 40.0

    def describe(self) -> str:
        return "模拟器"

    def dbitrates(self) -> list:
        return list(SOCKETCAN_DBITRATES)

    def open(self, bitrate: int, dbitrate: int, fd: bool, listen_only: bool):
        if bitrate not in ALL_BITRATES:
            raise InstrumentError(f"不支持的比特率 {bitrate}", "bad_request")
        self.listen_only = listen_only
        self.info = {"bitrate": bitrate, "data_bitrate": dbitrate if fd else None, "fd": fd, "listen_only": listen_only}
        self._start_reader("can-sim")

    def _reader(self):
        sched = [(0.010, self._engine), (0.020, self._speed), (0.100, self._body), (0.100, self._j1939),
                 (0.050, self._fd), (0.500, self._status)]
        nxt = [time.monotonic() + i * 0.001 for i in range(len(sched))]
        while not self._stop.is_set():
            now = time.monotonic()
            for k, (period, fn) in enumerate(sched):
                if now >= nxt[k]:
                    nxt[k] += period
                    if nxt[k] < now:
                        nxt[k] = now + period
                    f = fn(now - self.t0)
                    if f is not None:
                        self.on_frame(f, "rx")
            self._stop.wait(max(0.0, min(nxt) - time.monotonic()))

    def _engine(self, t):
        self.rpm = 800 + 2200 * (0.5 + 0.5 * math.sin(t / 4.0)) + random.gauss(0, 8)
        self.counter = (self.counter + 1) & 0x0F
        r = int(self.rpm * 4)
        return Frame(0x0C9, bytes([r >> 8 & 0xFF, r & 0xFF, 0x20, 0x00, self.counter, 0, 0, 0]))

    def _speed(self, t):
        self.speed = max(0.0, 60 + 50 * math.sin(t / 9.0))
        v = int(self.speed * 100)
        return Frame(0x1F5, bytes([v >> 8, v & 0xFF, 0x00, 0x03]))

    def _body(self, t):
        self.coolant = min(90.0, 40 + t / 2)
        door = 0x01 if int(t / 7) % 3 == 0 else 0x00
        return Frame(0x3E9, bytes([int(self.coolant + 40), 0x50, door, int(t) & 0xFF, 0x00, 0x00]))

    def _j1939(self, t):
        v = int(self.speed * 256)
        return Frame(0x18FEF100, bytes([0xFF, v & 0xFF, v >> 8, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]), ext=True)

    def _fd(self, t):
        if not self.info.get("fd"):
            return None
        vals = [int(2048 + 1800 * math.sin(t * 2 + k)) for k in range(8)]
        return Frame(0x123, b"".join(struct.pack(">H", v) for v in vals), fd=True, brs=True)

    def _status(self, t):
        return Frame(0x7FF, b"\x5A\xA5", t=time.time())

    def send(self, f: Frame):
        if self.listen_only:
            raise InstrumentError("当前为只听模式，不能发送", "bad_request")
        if f.fd and not self.info.get("fd"):
            raise InstrumentError("CAN FD 未开启（在总线设置里打开 CAN FD）", "bad_request")
        # OBD-II：7DF / 7E0 请求 → 7E8 应答（01 0C 转速、01 0D 车速、01 05 水温）
        if not f.ext and f.id in (0x7DF, 0x7E0) and len(f.data) >= 3 and f.data[1] == 0x01:
            pid = f.data[2]
            if pid == 0x0C:
                r = int(self.rpm * 4)
                payload = bytes([4, 0x41, 0x0C, r >> 8 & 0xFF, r & 0xFF])
            elif pid == 0x0D:
                payload = bytes([3, 0x41, 0x0D, int(self.speed) & 0xFF])
            elif pid == 0x05:
                payload = bytes([3, 0x41, 0x05, int(self.coolant + 40) & 0xFF])
            else:
                payload = bytes([3, 0x7F, 0x01, 0x12])
            resp = Frame(0x7E8, payload + bytes(8 - len(payload)))

            def later():
                time.sleep(0.002)
                self.on_frame(resp, "rx")
            threading.Thread(target=later, daemon=True).start()

    def raw(self, cmd: str) -> str:
        return "模拟器不接受原始命令；可以输入 123#1122 这样的帧发送，或发 7DF#02010C 读转速"

    def close(self):
        self._join()


# ---------------------------------------------------------------------------
# 分析仪
# ---------------------------------------------------------------------------
def _fmt_rate(b) -> str:
    if not b:
        return "?"
    b = float(b)
    if b >= 1e6:
        return f"{b / 1e6:g} Mbit/s"
    if b >= 1e3:
        return f"{b / 1e3:.4g} kbit/s"
    return f"{b:g} bit/s"


class CanAnalyzer:
    kind = "can"
    vendor = "CANable"
    model = "CAN 分析仪"
    title = "CAN 分析仪"
    conn_types = ("auto", "serial", "socketcan", "sim")

    def __init__(self, dev_id="can", conn=None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.conn = {"type": "auto", "serial_path": "", "baud": 115200, "iface": "", "bitrate": 500000,
                     "data_bitrate": 2000000, "fd": False, "listen_only": False, "autoconnect": True}
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        if self.conn["type"] not in self.conn_types:
            self.conn["type"] = "auto"
        self.state, self.message = "offline", "未连接"
        self.idn, self.warning = "", ""
        self.connected_at = None
        self.next_retry = 0.0
        self.fail_count = 0
        self.user_disconnected = False
        self.data_dir: Path | None = None
        self.bus: _BusBase | None = None
        self.detected: dict | None = None
        self.console: deque = deque(maxlen=300)
        self._console_seq = 0
        # 帧与统计
        self.flock = threading.Lock()
        self.frames: deque = deque(maxlen=MAX_FRAMES)
        self.seq = 0
        self.ids: dict = {}
        self.counts = {"rx": 0, "tx": 0, "err": 0, "tx_fail": 0}
        self._pending: list = []
        self._dropped = 0
        self._rate_hist: deque = deque(maxlen=40)        # (monotonic, rx 累计, 仲裁位·秒, 数据位·秒)
        self._busy_s = 0.0
        self.last_stats: dict = {}
        self._push_stop = threading.Event()
        self._push_thread: threading.Thread | None = None
        # 发送、记录、回放
        self.periodic: list[dict] = []
        self._pid = 0
        self._per_ev = threading.Event()
        self._per_thread: threading.Thread | None = None
        self.rec_file = None
        self.rec_name = ""
        self.rec_count = 0
        self.rec_started = 0.0
        self.replay: dict = {"running": False}
        self._replay_stop = threading.Event()

    # -- 通用接口 ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.state == "online" and self.bus is not None

    def _log(self, direction, text):
        self._console_seq += 1
        self.console.append({"seq": self._console_seq, "t": time.time(), "dir": direction,
                             "text": text if len(text) <= 400 else text[:400] + "…"})

    def console_since(self, seq=0):
        return [e for e in list(self.console) if e["seq"] > seq]

    def emit(self, event, data):
        if self.on_event:
            try:
                self.on_event(event, data)
            except Exception:  # noqa: BLE001
                pass

    def _set_state(self, state, message):
        changed = (state, message) != (self.state, self.message)
        self.state, self.message = state, message
        if changed:
            self.emit("device", self.status())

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
        if "iface" in conn:
            name = str(conn["iface"] or "").strip()
            if name and not re.fullmatch(r"[A-Za-z0-9_.\-]{1,15}", name):
                raise InstrumentError("网卡名无效（形如 can0）", "bad_request")
            new["iface"] = name
        if conn.get("baud") not in (None, ""):
            try:
                new["baud"] = int(conn["baud"])
            except (TypeError, ValueError):
                pass
        new.update(self._bus_params(conn))
        if "autoconnect" in conn:
            new["autoconnect"] = bool(conn["autoconnect"])
        if new["type"] == "serial" and not new["serial_path"]:
            raise InstrumentError("请选择 CANable 的串口（通常是 /dev/ttyACM0）", "bad_request")
        if new["type"] == "socketcan" and not new["iface"]:
            raise InstrumentError("请填写 CAN 网卡名（例如 can0）", "bad_request")
        self.conn = new
        return dict(new)

    @staticmethod
    def _bus_params(d: dict) -> dict:
        out = {}
        try:
            if d.get("bitrate") not in (None, ""):
                b = int(float(d["bitrate"]))
                if b not in ALL_BITRATES:
                    raise InstrumentError("比特率可选：" + "、".join(_fmt_rate(x) for x in ALL_BITRATES), "bad_request")
                out["bitrate"] = b
            if d.get("data_bitrate") not in (None, ""):
                db = int(float(d["data_bitrate"]))
                if db not in SOCKETCAN_DBITRATES:
                    raise InstrumentError("数据段速率可选 1/2/4/5/8 Mbit/s", "bad_request")
                out["data_bitrate"] = db
        except (TypeError, ValueError) as exc:
            raise InstrumentError("比特率必须是数字", "bad_request") from exc
        for k in ("fd", "listen_only"):
            if k in d:
                v = d[k]
                out[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "on", "yes")
        return out

    # -- 连接 -------------------------------------------------------------
    def _make_bus(self) -> _BusBase:
        t = self.conn["type"]
        cb = (self._on_frame, self._on_bus_fail, self._log)
        self.detected = None
        if t == "sim":
            return SimBus(*cb)
        if t == "serial":
            info = tty_usb_info(self.conn["serial_path"])
            cls = classify_slcan(info)
            fd = bool(cls and cls[1])
            label = cls[0] if cls else "slcan 设备"
            self.detected = {"kind": "slcan", "path": self.conn["serial_path"], "label": label, "fd": fd, **info}
            return SlcanBus(self.conn["serial_path"], fd, *cb, label=label)
        if t == "socketcan":
            self.detected = {"kind": "socketcan", "iface": self.conn["iface"], "label": f"SocketCAN {self.conn['iface']}"}
            return SocketCanBus(self.conn["iface"], *cb, label=self.detected["label"])
        cands = [c for c in scan_can() if c.get("auto")]
        if not cands:
            hints = [c for c in scan_can(with_ip=False) if c["kind"] == "hint"]
            raise InstrumentError(hints[0]["hint"] if hints else
                                  "没有发现 CANable（slcan 串口或 gs_usb 网卡）。检查 USB 线；"
                                  "也可以在连接设置里手动指定串口或网卡", "connect_failed")
        c = cands[0]
        self.detected = c
        if c["kind"] == "slcan":
            if not c.get("accessible"):
                raise InstrumentError(f"发现 {c['label']}（{c['path']}），但没有读写权限：把用户加入 dialout 组后重新登录",
                                      "connect_failed")
            return SlcanBus(c["path"], c["fd"], *cb, label=c["label"])
        return SocketCanBus(c["iface"], *cb, label=c["label"])

    def connect(self) -> dict:
        with self.lock:
            self._close()
            self.user_disconnected = False
            self.warning = ""
            self._set_state("connecting", "正在识别 CAN 设备…" if self.conn["type"] == "auto" else "正在连接…")
            bus = None
            try:
                bus = self._make_bus()
                bus.open(int(self.conn["bitrate"]), int(self.conn["data_bitrate"]), bool(self.conn.get("fd")),
                         bool(self.conn.get("listen_only")))
                self.bus = bus
            except (InstrumentError, OSError, TransportError) as exc:
                if bus is not None:
                    try:
                        bus.close()
                    except Exception:  # noqa: BLE001
                        pass
                self.bus = None
                self.fail_count += 1
                self.next_retry = time.monotonic() + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self._set_state("error", str(exc))
                raise InstrumentError(str(exc), "connect_failed") from exc
            self.fail_count = 0
            self.connected_at = time.time()
            self.warning = bus.warning
            info = bus.info
            label = getattr(bus, "label", "") or ("模拟器" if bus.backend == "sim" else bus.describe())
            ver = getattr(bus, "version", "")
            self.idn = f"{label}{' · 固件 ' + ver if ver else ''}"
            rate = _fmt_rate(info.get("bitrate"))
            if info.get("fd"):
                rate += f" / FD {_fmt_rate(info.get('data_bitrate'))}"
            mode = "只听" if info.get("listen_only") else "正常"
            self._rate_hist.clear()
            with self.flock:
                self._rate_hist.append((time.monotonic(), self.counts["rx"], self.counts["tx"], self._busy_s))
            self._start_push()
            self._start_periodic()
            self._set_state("online", f"已连接（{bus.describe()}，{rate}，{mode}模式）")
            return self.status()

    def _close(self):
        b, self.bus = self.bus, None
        if b is not None:
            try:
                b.close()
            except Exception:  # noqa: BLE001
                LOG.exception("关闭 CAN 接口失败")

    def _on_bus_fail(self, exc):
        def later():
            with self.lock:
                if self.bus is None:
                    return
                self._close()
                self.next_retry = time.monotonic() + 3.0
                self._set_state("error", f"通信中断：{exc}")
        threading.Thread(target=later, daemon=True).start()

    def disconnect(self, user=True):
        self.stop_replay()
        with self.lock:
            self._close()
            self.user_disconnected = user
            self._set_state("offline", "已断开" if user else "未连接")
        if not user:
            self._push_stop.set()
            self._per_ev.set()
            self.stop_record()

    def reconfigure_bus(self, d: dict) -> dict:
        """总线设置（比特率、FD、只听）：写入连接设置并重新打开接口。"""
        params = self._bus_params(d)
        if not params:
            raise InstrumentError("没有要修改的总线参数", "bad_request")
        self.conn.update(params)
        if self.state in ("online", "error", "connecting") or not self.user_disconnected:
            return self.connect()
        return self.status()

    # -- 状态 -------------------------------------------------------------
    def capabilities(self) -> dict:
        b = self.bus
        if b is None:
            kind = (self.detected or {}).get("kind") or self.conn["type"]
            fd = bool((self.detected or {}).get("fd")) or self.conn["type"] == "sim"
            if kind in ("slcan", "serial"):
                rates = [x for x in ALL_BITRATES if x in SLCAN_BITRATES and (x != 83333 or fd)]
                drates = sorted(SLCAN_DBITRATES) if fd else []
            else:
                rates, drates = list(ALL_BITRATES), list(SOCKETCAN_DBITRATES)
            return {"backend": kind, "fd": fd, "bitrates": rates, "dbitrates": drates, "can_set_bitrate": True,
                    "raw": kind in ("slcan", "serial")}
        return {"backend": b.backend, "fd": b.fd_capable, "bitrates": b.bitrates(), "dbitrates": b.dbitrates(),
                "can_set_bitrate": b.can_set_bitrate, "raw": b.backend == "slcan"}

    def status(self) -> dict:
        st = self.last_stats or {}
        info = self.bus.info if self.bus else {}
        return {
            "id": self.id, "kind": self.kind, "vendor": self.vendor, "model": self.model, "title": self.title,
            "state": self.state, "message": self.message, "idn": self.idn, "warning": self.warning,
            "conn": dict(self.conn), "conn_types": list(self.conn_types), "connected_at": self.connected_at,
            "sim": self.conn.get("type") == "sim",
            "conn_fields": [
                {"key": "iface", "label": "CAN 网卡", "for": "socketcan", "placeholder": "can0",
                 "hint": "candleLight（gs_usb）固件的 CANable 在系统里是 can0 这样的网卡；改比特率需要 root 权限"},
                {"for": "auto", "note": "自动识别 CANable 1.0 / Pro / 2.0 / 2.5：slcan 固件走串口（/dev/ttyACM*），"
                                        "candleLight 固件走 SocketCAN 网卡（can0…）。找到多个时按 slcan → gs_usb → 其它网卡的顺序选第一个，"
                                        "也可以在 CAN 分析仪页的「设备」卡片里指定。"},
                {"for": "serial", "note": "CANable 的 USB 虚拟串口不看波特率。slcan 固件不回 ACK，命令是否生效以收发帧为准。"},
            ],
            "extra": {
                "backend": self.bus.backend if self.bus else None,
                "hw": (self.detected or {}).get("label"),
                "bitrate": info.get("bitrate"), "data_bitrate": info.get("data_bitrate"), "fd": info.get("fd"),
                "listen_only": info.get("listen_only"),
                "rx_fps": st.get("rx_fps"), "bus_load": st.get("bus_load"),
            },
        }

    # -- 帧处理（接收线程里调用，要快）-------------------------------------
    def _on_frame(self, f: Frame, direction: str):
        if f.err:
            direction = "err"
        with self.flock:
            self.seq += 1
            row = [self.seq, round(f.t, 6), direction, f.id, f.flags, f.length, f.data.hex().upper(), f.note]
            self.frames.append(row)
            self.counts[direction] = self.counts.get(direction, 0) + 1
            if len(self._pending) < PUSH_MAX:
                self._pending.append(row)
            else:
                self._dropped += 1
            if not f.err:
                a, d = frame_bits(f)
                info = self.bus.info if self.bus else {}
                br = info.get("bitrate") or 500000
                dbr = info.get("data_bitrate") or br
                self._busy_s += a / br + d / dbr
                key = (f.id, f.ext)
                e = self.ids.get(key)
                if e is None:
                    e = self.ids[key] = {"id": f.id, "ext": f.ext, "count": 0, "t": f.t, "period": None,
                                         "data": "", "changed": [], "dir": direction, "flags": 0, "dlc": 0}
                else:
                    dt = f.t - e["t"]
                    if dt > 0:
                        e["period"] = dt if e["period"] is None else e["period"] * 0.8 + dt * 0.2
                hexd = row[6]
                old = e["data"]
                ch = e["changed"]
                nb = len(hexd) // 2
                if len(ch) != nb:
                    ch = e["changed"] = [f.t if old else 0.0] * nb
                elif old != hexd:
                    for k in range(nb):
                        if old[2 * k:2 * k + 2] != hexd[2 * k:2 * k + 2]:
                            ch[k] = f.t
                e.update(count=e["count"] + 1, t=f.t, data=hexd, flags=f.flags, dlc=f.length, dir=direction)
            rec = self.rec_file
        if rec is not None:
            iface = getattr(self.bus, "iface", "") or "can0"
            try:
                rec.write(f"({f.t:.6f}) {iface} {format_cansend(f)} {'T' if direction == 'tx' else 'R'}\n")
                self.rec_count += 1
            except (OSError, ValueError):
                pass

    def _start_push(self):
        if self._push_thread and self._push_thread.is_alive():
            return
        self._push_stop.clear()
        self._push_thread = threading.Thread(target=self._push_loop, name="can-push", daemon=True)
        self._push_thread.start()

    def _push_loop(self):
        while not self._push_stop.wait(PUSH_INTERVAL):
            with self.flock:
                batch, self._pending = self._pending, []
                dropped, self._dropped = self._dropped, 0
                seq = self.seq
            if batch or dropped:
                self.emit("can_frames", {"frames": batch, "dropped": dropped, "seq": seq})
            if self.state == "offline" and not batch:
                return

    def poll(self):
        rec = self.rec_file
        if rec is not None:
            try:
                rec.flush()                 # 每 0.5 s 落盘一次，程序被强制结束时最多丢这一小段
            except (OSError, ValueError):
                pass
        st = self.stats()
        self.emit("can_stats", st)

    def stats(self) -> dict:
        now = time.monotonic()
        with self.flock:
            counts = dict(self.counts)
            busy = self._busy_s
            nids = len(self.ids)
            seq = self.seq
        self._rate_hist.append((now, counts["rx"], counts["tx"], busy))
        old = next((h for h in self._rate_hist if now - h[0] <= 2.2), self._rate_hist[0])
        span = now - old[0]
        rx_fps = (counts["rx"] - old[1]) / span if span > 0.2 else 0.0
        tx_fps = (counts["tx"] - old[2]) / span if span > 0.2 else 0.0
        load = min(100.0, (busy - old[3]) / span * 100) if span > 0.2 else 0.0
        link = {}
        if self.bus is not None:
            try:
                link = self.bus.link_state() or {}
            except Exception:  # noqa: BLE001
                link = {}
        st = {"t": time.time(), "seq": seq, "rx": counts["rx"], "tx": counts["tx"], "err": counts["err"],
              "tx_fail": counts.get("tx_fail", 0), "ids": nids, "rx_fps": round(rx_fps, 1), "tx_fps": round(tx_fps, 1),
              "bus_load": round(load, 2), "online": self.online,
              "controller": link.get("state") or "", "tec": link.get("tx_err"), "rec": link.get("rx_err"),
              "nacks": getattr(self.bus, "nacks", 0) if self.bus else 0,
              "recording": self.record_state(), "replay": dict(self.replay),
              "periodic": [self._per_view(p) for p in self.periodic]}
        self.last_stats = st
        return st

    def frames_since(self, since: int = 0, limit: int = 5000) -> list:
        with self.flock:
            if since <= 0:
                rows = list(self.frames)[-limit:]
            else:
                first = self.frames[0][0] if self.frames else 0
                start = max(0, since - first + 1)
                rows = list(self.frames)[start:start + limit]
        return rows

    def id_table(self) -> list:
        with self.flock:
            rows = [dict(e, changed=list(e["changed"])) for e in self.ids.values()]
        rows.sort(key=lambda e: (e["ext"], e["id"]))
        return rows

    def clear(self):
        with self.flock:
            self.frames.clear()
            self.ids.clear()
            self._pending.clear()
            self._dropped = 0
            for k in self.counts:
                self.counts[k] = 0
            self._busy_s = 0.0
        self._rate_hist.clear()
        self._rate_hist.append((time.monotonic(), 0, 0, 0.0))
        self.emit("can_cleared", {"seq": self.seq})

    # -- 发送 -------------------------------------------------------------
    def _bus(self) -> _BusBase:
        b = self.bus
        if b is None or self.state != "online":
            raise InstrumentError("CAN 分析仪未连接", "offline")
        return b

    def send(self, f: Frame) -> dict:
        b = self._bus()
        try:
            b.send(f)
        except InstrumentError:
            with self.flock:
                self.counts["tx_fail"] = self.counts.get("tx_fail", 0) + 1
            raise
        except (OSError, TransportError) as exc:
            with self.flock:
                self.counts["tx_fail"] = self.counts.get("tx_fail", 0) + 1
            raise InstrumentError(f"发送失败：{exc}", "io_error") from exc
        f.t = time.time()
        self._on_frame(f, "tx")
        return {"sent": format_cansend(f)}

    def _per_view(self, p):
        return {k: p[k] for k in ("pid", "id", "ext", "fd", "brs", "rtr", "dlc", "data", "period_ms", "enabled",
                                  "sent", "error", "name", "counter")}

    def periodic_add(self, d: dict) -> dict:
        f = make_frame(d)
        try:
            period = float(d.get("period_ms", 100))
        except (TypeError, ValueError) as exc:
            raise InstrumentError("周期必须是数字（毫秒）", "bad_request") from exc
        if not 1 <= period <= 3_600_000:
            raise InstrumentError("周期范围 1 ms – 1 h", "bad_request")
        if len(self.periodic) >= 32:
            raise InstrumentError("周期发送最多 32 条", "bad_request")
        self._pid += 1
        counter = d.get("counter")
        try:
            counter = None if counter in (None, "", -1, "-1") else int(counter)
        except (TypeError, ValueError):
            counter = None
        if counter is not None and not 0 <= counter < max(1, len(f.data)):
            counter = None
        p = {"pid": self._pid, "id": f.id, "ext": f.ext, "fd": f.fd, "brs": f.brs, "rtr": f.rtr, "dlc": f.length,
             "data": f.data.hex().upper(), "period_ms": period, "enabled": bool(d.get("enabled", True)), "sent": 0,
             "error": "", "name": str(d.get("name") or "")[:40], "counter": counter, "_next": 0.0}
        self.periodic.append(p)
        self._per_ev.set()
        return self._per_view(p)

    def periodic_update(self, pid: int, d: dict) -> dict:
        p = next((x for x in self.periodic if x["pid"] == pid), None)
        if p is None:
            raise InstrumentError("没有这条周期发送", "not_found")
        if "enabled" in d:
            p["enabled"] = bool(d["enabled"])
            p["error"] = ""
            p["_next"] = 0.0
        if "period_ms" in d:
            v = float(d["period_ms"])
            if not 1 <= v <= 3_600_000:
                raise InstrumentError("周期范围 1 ms – 1 h", "bad_request")
            p["period_ms"] = v
        if "data" in d:
            f = make_frame({"id": p["id"], "ext": p["ext"], "fd": p["fd"], "brs": p["brs"], "rtr": p["rtr"],
                            "dlc": p["dlc"], "data": d["data"]})
            p["data"], p["dlc"] = f.data.hex().upper(), f.length
        self._per_ev.set()
        return self._per_view(p)

    def periodic_remove(self, pid: int | None = None):
        if pid is None:
            self.periodic.clear()
        else:
            self.periodic[:] = [x for x in self.periodic if x["pid"] != pid]
        self._per_ev.set()

    def _start_periodic(self):
        if self._per_thread and self._per_thread.is_alive():
            return
        self._per_thread = threading.Thread(target=self._periodic_loop, name="can-periodic", daemon=True)
        self._per_thread.start()

    def _periodic_loop(self):
        while True:
            now = time.monotonic()
            wait = 0.5
            for p in list(self.periodic):
                if not p["enabled"] or self.bus is None or self.state != "online":
                    continue
                if p["_next"] <= now:
                    data = bytearray(bytes.fromhex(p["data"]))
                    if p["counter"] is not None and p["counter"] < len(data):
                        data[p["counter"]] = (data[p["counter"]] + 1) & 0xFF
                        p["data"] = data.hex().upper()
                    f = Frame(p["id"], bytes(data), ext=p["ext"], fd=p["fd"], brs=p["brs"], rtr=p["rtr"], dlc=p["dlc"])
                    try:
                        self.send(f)
                        p["sent"] += 1
                        p["error"] = ""
                    except InstrumentError as exc:
                        p["error"] = str(exc)
                        if exc.code == "bad_request":
                            p["enabled"] = False
                    period = p["period_ms"] / 1000
                    # 按计划时刻累加，避免周期漂移；落后超过一个周期时从现在重新计时
                    p["_next"] = p["_next"] + period if p["_next"] and now - p["_next"] < period else now + period
                wait = min(wait, max(0.0, p["_next"] - time.monotonic()))
            if self._per_ev.wait(wait):
                self._per_ev.clear()

    # -- 终端 -------------------------------------------------------------
    def scpi(self, text: str) -> dict:
        t = (text or "").strip()
        if not t:
            raise InstrumentError("命令为空", "bad_request")
        if len(t) > 300 or any(ord(c) < 32 for c in t):
            raise InstrumentError("命令过长或包含控制字符", "bad_request")
        b = self._bus()
        if "#" in t:
            f = parse_cansend(t)
            self._log("tx", t)
            r = self.send(f)
            self._log("rx", f"已发送 {r['sent']}")
            return {"command": t, "reply": f"已发送 {r['sent']}"}
        reply = b.raw(t)
        if not reply and b.backend == "slcan":
            reply = "（无应答：CANable slcan 固件对多数命令不回 ACK）"
            self._log("rx", reply)
        return {"command": t, "reply": reply}

    # -- 记录与导出 --------------------------------------------------------
    def _can_dir(self) -> Path:
        d = Path(self.data_dir or "data") / "can"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def record_state(self) -> dict:
        return {"active": self.rec_file is not None, "name": self.rec_name, "count": self.rec_count,
                "started": self.rec_started}

    def start_record(self) -> dict:
        with self.lock:
            if self.rec_file is not None:
                return self.record_state()
            name = time.strftime("can_%Y%m%d_%H%M%S.log")
            self.rec_file = open(self._can_dir() / name, "w", encoding="ascii", buffering=1 << 16)  # noqa: SIM115
            self.rec_name, self.rec_count, self.rec_started = name, 0, time.time()
            return self.record_state()

    def stop_record(self) -> dict:
        with self.lock:
            f, self.rec_file = self.rec_file, None
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
            return self.record_state()

    def list_logs(self) -> list:
        out = []
        for p in sorted(self._can_dir().glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                        "recording": p.name == self.rec_name and self.rec_file is not None})
        return out

    def log_path(self, name: str) -> Path:
        if not re.fullmatch(r"[\w.\-]+\.log", name or ""):
            raise InstrumentError("文件名无效", "bad_request")
        p = self._can_dir() / name
        if not p.is_file():
            raise InstrumentError("没有这个记录文件", "not_found")
        return p

    def delete_log(self, name: str):
        p = self.log_path(name)
        if name == self.rec_name and self.rec_file is not None:
            raise InstrumentError("正在记录这个文件，先停止记录", "busy")
        p.unlink()

    def export_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["seq", "time", "dir", "id", "type", "dlc", "data", "note"])
        with self.flock:
            rows = list(self.frames)
        for seq, t, d, fid, flags, dlc, data, note in rows:
            typ = "ERR" if flags & F_ERR else ("FD" + ("+BRS" if flags & F_BRS else "") if flags & F_FD else
                                                ("RTR" if flags & F_RTR else "DATA"))
            sid = f"{fid:08X}" if flags & F_EXT else f"{fid:03X}"
            w.writerow([seq, f"{t:.6f}", d, sid, typ + (" EXT" if flags & F_EXT else ""), dlc,
                        " ".join(data[i:i + 2] for i in range(0, len(data), 2)), note])
        return buf.getvalue()

    # -- 回放 -------------------------------------------------------------
    @staticmethod
    def parse_log(text: str) -> list[tuple[float, Frame]]:
        """candump -l 格式：(1700000000.123456) can0 123#1122 [R|T]。"""
        out = []
        for line in text.splitlines():
            m = re.match(r"\s*\((\d+(?:\.\d+)?)\)\s+\S+\s+(\S+)", line)
            if not m:
                continue
            tok = m.group(2)
            sid = tok.split("#", 1)[0]
            if len(sid) == 8 and int(sid, 16) & CAN_ERR_FLAG:
                continue                                       # 错误帧不回放
            try:
                out.append((float(m.group(1)), parse_cansend(tok)))
            except (InstrumentError, ValueError):
                continue
        return out

    def start_replay(self, name: str, loop: bool = False, speed: float = 1.0, only_dir: str = "") -> dict:
        self._bus()
        if self.replay.get("running"):
            raise InstrumentError("正在回放，先停止", "busy")
        p = self.log_path(name)
        lines = p.read_text(encoding="ascii", errors="replace").splitlines()
        if only_dir in ("R", "T"):
            lines = [ln for ln in lines if ln.rstrip().endswith(" " + only_dir)]
        frames = self.parse_log("\n".join(lines))
        if not frames:
            raise InstrumentError("文件里没有可回放的帧", "bad_request")
        speed = max(0.01, min(100.0, float(speed or 1.0)))
        self._replay_stop.clear()
        self.replay = {"running": True, "name": name, "total": len(frames), "done": 0, "loop": bool(loop),
                       "speed": speed, "error": "", "loops": 0}

        def run():
            try:
                while not self._replay_stop.is_set():
                    t0, w0 = frames[0][0], time.monotonic()
                    for i, (ts, f) in enumerate(frames):
                        target = w0 + (ts - t0) / speed
                        while not self._replay_stop.is_set():
                            left = target - time.monotonic()
                            if left <= 0:
                                break
                            self._replay_stop.wait(min(left, 0.2))
                        if self._replay_stop.is_set():
                            break
                        try:
                            self.send(Frame(f.id, f.data, ext=f.ext, rtr=f.rtr, fd=f.fd, brs=f.brs, dlc=f.dlc))
                        except InstrumentError as exc:
                            self.replay["error"] = str(exc)
                            if exc.code in ("offline", "bad_request"):
                                return
                        self.replay["done"] = i + 1
                    if not loop:
                        break
                    self.replay["loops"] += 1
            finally:
                self.replay["running"] = False
                self.emit("can_stats", self.stats())
        threading.Thread(target=run, name="can-replay", daemon=True).start()
        return dict(self.replay)

    def stop_replay(self) -> dict:
        self._replay_stop.set()
        return dict(self.replay)


__all__ = ["CanAnalyzer", "Frame", "SlcanBus", "SocketCanBus", "SimBus", "scan_can", "slcan_encode", "slcan_decode",
           "parse_cansend", "format_cansend", "make_frame", "classify_slcan"]
