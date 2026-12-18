"""NanoSDR（ADALM-PLUTO 兼容，AD9363 + XC7Z010CLG400）软件无线电驱动。

连接：USB 线插背面「USB」口后，电脑上出现 RNDIS 网卡，板子固定地址 192.168.2.1：
    30431  iiod（libiio 网络协议）—— 本驱动用纯 Python 实现，不依赖 libiio
    22     SSH（root / analog）       —— 页面内终端（见 termsession.py）
    串口   PlutoSDR Serial Console（/dev/ttyACM*，115200 8N1）

IIO 设备（Pluto 固件固定名称）：
    ad9361-phy               射频收发器控制（本振、采样率、带宽、增益、端口、温度、RSSI）
    cf-ad9361-lpc            接收数据（voltage0 = I，voltage1 = Q，le:S12/16）
    cf-ad9361-dds-core-lpc   发射：DDS（altvoltage0/1 = I 路 F1/F2，altvoltage2/3 = Q 路 F1/F2）
                             与 DMA 循环缓冲区（voltage0/1 = TX1 I/Q，le:S16/16，12 位数据在高位）
    2R2T 固件时 cf-ad9361-lpc 多出 voltage2/3（RX2 I/Q），用作矢量网络分析的参考通道（见 vna.py）

发射须先在页面上「允许发射」（保存在 devices.json 的 tx_enable），之后单音、双音、任意波形、回环自检与
矢量网络分析都可以直接发射；断开连接或关闭允许时自动停止发射。
    xadc                     Zynq 温度与电源电压

依据：随板《开箱快速测试指南 V1.3》、ADI Pluto 文档、本机实测（固件 v0.39，iiod 0.26，ad9363a）。
"""

from __future__ import annotations

import glob
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time

import logging

from . import arbwave
from .base import InstrumentError
from .iiod import DEFAULT_PORT, IIODClient, IIODError, parse_context

PHY, RXDEV, DDS, XADC = "ad9361-phy", "cf-ad9361-lpc", "cf-ad9361-dds-core-lpc", "xadc"
USB_VID, USB_PID = "0456", "b673"
DEFAULT_HOST = "192.168.2.1"
SAMPLE_RATES = [2.4e6, 3.0e6, 3.2e6, 4.0e6, 5.0e6, 6.0e6, 10e6, 20e6, 30.72e6]
STREAM_LIMIT = 5.0e6          # USB 网卡实测连续吞吐约 5.4 MS/s，超过会丢样
FS_MIN, FS_MAX = 2_083_334, 61_440_000
GAIN_MODES = {"manual": "手动", "slow_attack": "慢速 AGC", "fast_attack": "快速 AGC", "hybrid": "混合 AGC"}
TX_FULL_SCALE = 32767         # DMA 发射数据：16 位有符号，DAC 取高 12 位
TX_MAX_SAMPLES = 1 << 20
TX_MIN_SAMPLES = 4096
TX_WAVES = {"tone": "单音（缓冲区）", "comb": "梳状谱（多音）", "noise": "带限噪声", "chirp": "线性调频",
            "preset": "周期任意波", "pulse": "可调脉冲", "iq": "自定义 IQ"}
TUNING_MODES = {"default": (325e6, 3.8e9, "出厂默认 325–3800 MHz（AD9363）"),
                "extended": (70e6, 6.0e9, "扩展 70–6000 MHz（按 AD9364 工作，规格外）")}
EXT_ENV = (("attr_name", "compatible"), ("attr_val", "ad9364"), ("compatible", "ad9364"))   # 指南附录 E
LOG = logging.getLogger("sdr")
XADC_EXPECT = {"vccint": (0.95, 1.1, "内核电压约 1.0 V"), "vccbram": (0.95, 1.1, "约 1.0 V"),
               "vccaux": (1.7, 1.9, "辅助电压约 1.8 V")}


def _num(text: str) -> float | None:
    m = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text or "")
    return float(m.group(0)) if m else None


def parse_hz(v) -> float:
    """"125M" / "125e6" / 125000000 → Hz。"""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip().replace(" ", "").replace("Hz", "").replace("hz", "")
    if not s:
        return 0.0
    m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)([kKMG]?)", s)
    if not m:
        raise ValueError(s)
    return float(m.group(1)) * {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}[m.group(2)]


def _range(text: str):
    """"[a b c]" → (a, step, c)。"""
    v = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", text or "")]
    return (v[0], v[1], v[2]) if len(v) >= 3 else None


def default_block(fs) -> int:
    return 1 << max(14, min(18, int(math.log2(max(fs, 1) / 40))))         # 约 25 ms 一块


class IIODSource:
    """真实设备的接收数据流（独立 TCP 连接）。channels=2 时同时收 RX1、RX2，read() 返回 (2, n)。"""

    def __init__(self, host, port, fs, block=None, channels=1, buffers=None):
        self.block = int(block or default_block(fs))
        self.channels = int(channels)
        self.kernel_buffers = 4                       # libiio 默认内核缓冲区个数
        self.cli = IIODClient(host, port, timeout=5.0).connect()
        self.cli.set_timeout(4000)
        if buffers:
            try:
                if self.cli.set_buffers_count(RXDEV, buffers) >= 0:
                    self.kernel_buffers = int(buffers)
            except IIODError:
                pass
        self.cli.open_buffer(RXDEV, self.block, (1 << (2 * self.channels)) - 1)

    def read(self):
        import numpy as np
        raw = self.cli.read_buffer(RXDEV, self.block * 4 * self.channels)
        x = (np.frombuffer(raw, dtype="<i2").astype(np.float32) / 2048.0).view(np.complex64)
        if self.channels == 1:
            return x
        return np.ascontiguousarray(x.reshape(-1, self.channels).T)

    def close(self):
        try:
            self.cli.close_buffer(RXDEV)
        finally:
            self.cli.close()


class IIODTxBuffer:
    """发射循环缓冲区：写一次，硬件循环播放，直到 close()。"""

    def __init__(self, host, port, data: bytes, samples: int, mask: int):
        self.cli = IIODClient(host, port, timeout=8.0).connect()
        self.cli.set_timeout(8000)
        try:
            self.cli.open_buffer(DDS, samples, mask, cyclic=True)
            self.cli.write_buffer(DDS, data)
        except IIODError:
            self.close()
            raise

    def close(self):
        try:
            self.cli.close_buffer(DDS)
        finally:
            self.cli.close()


class NanoSDR:
    kind = "sdr"
    vendor = "NanoSDR（Pluto 兼容）"
    model = "NanoSDR"
    title = "软件无线电"
    conn_types = ("net", "sim")

    def __init__(self, dev_id="sdr", conn=None, on_event=None):
        self.id = dev_id
        self.on_event = on_event
        self.lock = threading.RLock()
        self.generator_lock = threading.RLock()
        self.conn = {"type": "net", "host": DEFAULT_HOST, "port": DEFAULT_PORT, "ssh_user": "root",
                     "ssh_password": "analog", "conv_offset": 0.0, "autoconnect": True,
                     "tx_enable": False}
        if conn:
            self.conn.update({k: v for k, v in conn.items() if k in self.conn})
        if self.conn["type"] not in self.conn_types:
            self.conn["type"] = "net"
        self.state, self.message = "offline", "未连接"
        self.idn, self.warning = "", ""
        self.connected_at = None
        self.next_retry = 0.0
        self.fail_count = 0
        self.user_disconnected = False
        self.cli = None
        self.sim = None
        self.ctx: dict = {}
        self.info: dict = {}
        self.rf: dict = {}
        self.last_sensors: dict = {}
        self.streamer = None
        self._stop_timer = None
        self._tx_by_us = False
        self.txbuf = None               # 正在播放的发射循环缓冲区
        self.txbuf_info = None
        self._txbuf_req = None
        self.vna = None
        self.scan = None                # 全景扫描（sdrscan.py）
        self._fast_retry_until = 0.0
        self.data_dir = None            # 由调试中心设置，用于保存 fw_printenv 备份

    @property
    def off(self) -> float:
        """上变频器偏移：射频频率 = 板子本振 − 偏移（例如 125 MHz 上变频器填 125M）。只作用于接收。"""
        try:
            return float(self.conn.get("conv_offset") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    # -- 通用接口 ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.state == "online" and self.cli is not None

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

    def console_since(self, seq=0):
        return []

    def scpi(self, command: str):
        raise InstrumentError("软件无线电没有 SCPI，请使用页面里的 SSH / 串口终端", "unsupported")

    def configure(self, conn: dict) -> dict:
        new = dict(self.conn)
        if "type" in conn:
            if conn["type"] not in self.conn_types:
                raise InstrumentError(f"不支持的连接方式：{conn['type']}", "bad_request")
            new["type"] = conn["type"]
        if "host" in conn:
            h = re.sub(r"^\w+://", "", str(conn["host"] or "").strip()).split("/")[0]
            new["host"] = h or DEFAULT_HOST
        if conn.get("port") not in (None, ""):
            try:
                p = int(conn["port"])
            except (TypeError, ValueError) as exc:
                raise InstrumentError("端口必须是整数", "bad_request") from exc
            if not 1 <= p <= 65535:
                raise InstrumentError("端口范围 1–65535", "bad_request")
            new["port"] = p
        for k in ("ssh_user", "ssh_password"):
            if k in conn:
                new[k] = str(conn[k] or "")
        if "conv_offset" in conn:
            try:
                off = parse_hz(conn["conv_offset"])
            except ValueError as exc:
                raise InstrumentError("上变频器偏移格式不对（例如 125M，不用填 0）", "bad_request") from exc
            if not -6e9 < off < 6e9:
                raise InstrumentError("上变频器偏移超出范围", "bad_request")
            new["conv_offset"] = off
        if "autoconnect" in conn:
            new["autoconnect"] = bool(conn["autoconnect"])
        if "tx_enable" in conn:
            new["tx_enable"] = bool(conn["tx_enable"])
        self.conn = new
        return dict(new)

    def status(self) -> dict:
        rf = self.rf or {}
        return {
            "id": self.id, "kind": self.kind, "vendor": self.vendor, "model": self.model, "title": self.title,
            "state": self.state, "message": self.message, "idn": self.idn, "warning": self.warning,
            "conn": dict(self.conn), "conn_types": list(self.conn_types), "connected_at": self.connected_at,
            "sim": self.conn.get("type") == "sim",
            "conn_fields": [
                {"key": "host", "label": "IP 地址", "for": "net", "placeholder": DEFAULT_HOST,
                 "hint": "USB 线插背面「USB」口后，电脑出现 RNDIS 网卡，板子固定为 192.168.2.1"},
                {"key": "port", "label": "IIO 端口", "for": "net", "placeholder": str(DEFAULT_PORT)},
                {"key": "ssh_user", "label": "SSH 用户", "for": "net,sim", "placeholder": "root"},
                {"key": "ssh_password", "label": "SSH 密码", "for": "net,sim", "placeholder": "analog",
                 "secret": True, "hint": "出厂账号 root / analog（指南 4.2）"},
                {"key": "conv_offset", "label": "上变频器偏移", "for": "net,sim", "placeholder": "0（不用填）",
                 "hint": "AD936x 本振最低 70 MHz。接 10–70 MHz 等低频信号须外接上变频器，填它的本振（如 125M），"
                         "页面上的频率就按实际射频频率显示与输入"},
            ],
            "extra": {"rx_lo": rf.get("rx_lo"), "fs": rf.get("fs"), "conv_offset": self.off,
                      "streaming": bool(self.streamer and self.streamer.running),
                      "tx_enable": bool(self.conn.get("tx_enable")), "tx_on": self.tx_active(),
                      "vna": bool(self.vna and self.vna.running), "scan": bool(self.scan and self.scan.running),
                      "temp": self.last_sensors.get("phy_temp"),
                      "web_url": f"http://{self.conn['host']}/" if self.conn.get("type") == "net" else None},
        }

    # -- 连接 -------------------------------------------------------------
    def _new_client(self):
        if self.conn["type"] == "sim":
            if self.sim is None:
                from .sdrsim import SimPluto
                self.sim = SimPluto()
            return self.sim.client()
        return IIODClient(self.conn["host"], int(self.conn["port"]), timeout=5.0).connect()

    def connect(self) -> dict:
        with self.lock:
            self._close()
            self.user_disconnected = False
            self._set_state("connecting", "正在连接…")
            try:
                self.cli = self._new_client()
                ver = self.cli.version()
                self.ctx = parse_context(self.cli.xml())
                for need in (PHY, RXDEV):
                    if need not in self.ctx["devices"]:
                        raise InstrumentError(f"设备里没有 {need}，不是 Pluto 兼容固件？", "connect_failed")
                a = self.ctx["attrs"]
                self.info = {"iiod": ver, "hw_model": a.get("hw_model", ""), "serial": a.get("hw_serial", ""),
                             "fw": a.get("fw_version", ""), "chip": a.get("ad9361-phy,model", ""),
                             "kernel": a.get("local,kernel", ""), "xo": a.get("ad9361-phy,xo_correction", ""),
                             "devices": list(self.ctx["devices"])}
                self.read_settings()
            except (InstrumentError, OSError, ValueError) as exc:
                self._close()
                self.fail_count += 1
                now = time.monotonic()
                if now < self._fast_retry_until:          # 板子正在重启：每 3 秒重试，不报错
                    self.next_retry = now + 3.0
                    self._set_state("connecting", "板子重启中，等待重新连接…")
                    raise InstrumentError("板子重启中", "connect_failed") from exc
                self.next_retry = now + min(60.0, 3.0 * 2 ** min(self.fail_count, 4))
                self._set_state("error", str(exc))
                raise InstrumentError(str(exc), "connect_failed") from exc
            self.fail_count = 0
            self._fast_retry_until = 0.0
            self.connected_at = time.time()
            chip = (self.info["chip"] or "AD936x").upper()
            self.idn = f"{chip} · 固件 {self.info['fw'] or '?'} · 序列号 …{self.info['serial'][-8:]}"
            via = "模拟器" if self.conn["type"] == "sim" else f"{self.conn['host']}:{self.conn['port']}"
            self.warning = ""
            self._set_state("online", f"已连接（{via}）")
            return self.status()

    def _close(self):
        cli, self.cli = self.cli, None
        if cli is not None:
            try:
                cli.close()
            except Exception:  # noqa: BLE001
                pass

    def busy_with(self) -> str | None:
        if self.vna is not None and self.vna.running:
            return "矢量网络分析仪正在扫频"
        if self.scan is not None and self.scan.running:
            return "全景扫描进行中"
        return None

    def disconnect(self, user=True):
        if self.vna is not None and self.vna.running:
            self.vna.stop()
        if self.scan is not None and self.scan.running:
            self.scan.stop()
        self.stream_stop()
        with self.lock:
            self._txbuf_close()
            if self.cli is not None and self._tx_by_us:
                try:
                    self._dds_off_locked()
                except InstrumentError:
                    pass
            self._close()
            self.user_disconnected = user
            self._set_state("offline", "已断开" if user else "未连接")

    def _c(self):
        if not self.online and self.state != "connecting":
            raise InstrumentError("软件无线电未连接", "offline")
        return self.cli

    def _io(self, fn):
        with self.lock:
            cli = self._c()
            try:
                return fn(cli)
            except IIODError as exc:
                if exc.code in ("io_error", "timeout") and not cli.connected:
                    self._close()
                    self.next_retry = time.monotonic() + 3.0
                    self._set_state("error", f"通信中断：{exc}")
                raise

    def _ra(self, attr, chan=None, out=False, dev=PHY):
        return self._io(lambda c: c.read_attr(dev, attr, chan, out))

    def _wa(self, attr, value, chan=None, out=False, dev=PHY):
        return self._io(lambda c: c.write_attr(dev, attr, value, chan, out))

    def _try(self, attr, chan=None, out=False, dev=PHY, default=""):
        try:
            return self._ra(attr, chan, out, dev)
        except IIODError:
            return default

    # -- 参数 -------------------------------------------------------------
    def read_settings(self) -> dict:
        with self.lock:
            hw_lo = _num(self._ra("frequency", "altvoltage0", True))
            rf = {
                "rx_lo": hw_lo - self.off, "rx_lo_hw": hw_lo, "conv_offset": self.off,
                "tx_lo": _num(self._ra("frequency", "altvoltage1", True)),
                "fs": _num(self._ra("sampling_frequency", "voltage0")),
                "rx_bw": _num(self._ra("rf_bandwidth", "voltage0")),
                "tx_bw": _num(self._try("rf_bandwidth", "voltage0", True)),
                "gain_mode": self._ra("gain_control_mode", "voltage0"),
                "gain": _num(self._ra("hardwaregain", "voltage0")),
                "rf_port": self._try("rf_port_select", "voltage0"),
                "tx_atten": -(_num(self._try("hardwaregain", "voltage0", True)) or 0.0),
                "tx_port": self._try("rf_port_select", "voltage0", True),
                "ensm": self._try("ensm_mode"),
            }
            if self.rx_channels() >= 2:
                rf["rx2_gain"] = _num(self._try("hardwaregain", "voltage1"))
            rf["dds"] = self._read_dds_locked()
            rf["txbuf"] = dict(self.txbuf_info) if self.txbuf_info else None
            rf["tx_enable"] = bool(self.conn.get("tx_enable"))
            self.rf = rf
        self.emit("sdr_settings", rf)
        return rf

    def meta(self) -> dict:
        with self.lock:
            lo = _range(self._try("frequency_available", "altvoltage0", True)) or (325e6, 1, 3.8e9)
            gain = _range(self._try("hardwaregain_available", "voltage0")) or (-3, 1, 71)
            bw = _range(self._try("rf_bandwidth_available", "voltage0")) or (200e3, 1, 56e6)
            ports = self._try("rf_port_select_available", "voltage0").split() or ["A_BALANCED"]
            modes = self._try("gain_control_mode_available", "voltage0").split() or list(GAIN_MODES)
            tx_ports = self._try("rf_port_select_available", "voltage0", True).split()
        mode = "extended" if lo[0] <= 80e6 or lo[2] >= 5.9e9 else "default"
        return {"lo_range": [max(0.0, lo[0] - self.off), lo[2] - self.off], "lo_range_hw": [lo[0], lo[2]],
                "conv_offset": self.off, "tuning_mode": mode, "tuning_modes": TUNING_MODES, "gain_range": [gain[0], gain[2]], "bw_range": [bw[0], bw[2]],
                "fs_range": [FS_MIN, FS_MAX], "sample_rates": SAMPLE_RATES, "stream_limit": STREAM_LIMIT,
                "ports": ports, "gain_modes": [{"value": m, "label": GAIN_MODES.get(m, m)} for m in modes],
                "info": self.info, "settings": self.rf, "tx_ports": tx_ports, "rx_channels": self.rx_channels(),
                "tx_buffer": bool(self.tx_mask()), "tx_waves": TX_WAVES,
                "tx_presets": {k: {"label": label, "group": group} for k, (label, _, group) in arbwave.PRESETS.items()},
                "tx_enable": bool(self.conn.get("tx_enable"))}

    def apply(self, d: dict) -> dict:
        m = self.meta()
        writes = []

        def num(key, lo, hi, label, unit=""):
            try:
                v = float(d[key])
            except (TypeError, ValueError) as exc:
                raise InstrumentError(f"{label}必须是数字", "bad_request") from exc
            if not lo <= v <= hi:
                raise InstrumentError(f"{label}超出范围（{lo:g} ~ {hi:g} {unit}）", "bad_request")
            return v

        if d.get("rx_lo") is not None:
            try:
                v = float(d["rx_lo"])
            except (TypeError, ValueError) as exc:
                raise InstrumentError("接收频率必须是数字", "bad_request") from exc
            lo0, lo1 = m["lo_range_hw"]
            if not lo0 <= v + self.off <= lo1:
                hint = ""
                if v < lo0 - self.off:
                    hint = ("；低于 70 MHz 须外接上变频器并在连接设置里填偏移" if lo0 <= 80e6 else
                            "；在「设备信息 → 调谐范围」扩展到 70–6000 MHz")
                elif v + self.off > lo1 and lo1 < 5.9e9:
                    hint = "；在「设备信息 → 调谐范围」扩展到 70–6000 MHz"
                raise InstrumentError(f"接收频率 {v / 1e6:g} MHz 超出当前调谐范围（{m['lo_range'][0] / 1e6:g} ~ "
                                      f"{m['lo_range'][1] / 1e6:g} MHz）{hint}", "bad_request")
            writes.append(("frequency", str(int(round(v + self.off))), "altvoltage0", True))
        if d.get("tx_lo") is not None:
            v = num("tx_lo", *m["lo_range_hw"], "发射本振", "Hz")
            writes.append(("frequency", str(int(round(v))), "altvoltage1", True))
        fs_changed = False
        if d.get("fs") is not None:
            v = num("fs", FS_MIN, FS_MAX, "采样率", "S/s")
            writes.append(("sampling_frequency", str(int(round(v))), "voltage0", False))
            fs_changed = abs(v - (self.rf.get("fs") or 0)) > 1
        if d.get("rx_bw") is not None:
            v = num("rx_bw", *m["bw_range"], "接收带宽", "Hz")
            writes.append(("rf_bandwidth", str(int(round(v))), "voltage0", False))
        if d.get("rf_port"):
            if d["rf_port"] not in m["ports"]:
                raise InstrumentError(f"端口只能是 {' / '.join(m['ports'])}", "bad_request")
            writes.append(("rf_port_select", d["rf_port"], "voltage0", False))
        mode = d.get("gain_mode")
        if mode:
            if mode not in [g["value"] for g in m["gain_modes"]]:
                raise InstrumentError("增益模式无效", "bad_request")
            writes.append(("gain_control_mode", mode, "voltage0", False))
        if d.get("gain") is not None:
            v = num("gain", *m["gain_range"], "接收增益", "dB")
            if (mode or self.rf.get("gain_mode")) != "manual":
                writes.append(("gain_control_mode", "manual", "voltage0", False))
            writes.append(("hardwaregain", f"{v:.0f}", "voltage0", False))
        if d.get("tx_atten") is not None:
            v = num("tx_atten", 0, 89.75, "发射衰减", "dB")
            writes.append(("hardwaregain", f"{-round(v * 4) / 4:.2f}", "voltage0", True))
        if d.get("tx_bw") is not None:
            v = num("tx_bw", *m["bw_range"], "发射带宽", "Hz")
            writes.append(("rf_bandwidth", str(int(round(v))), "voltage0", True))
        if d.get("tx_port"):
            if m["tx_ports"] and d["tx_port"] not in m["tx_ports"]:
                raise InstrumentError(f"发射端口只能是 {' / '.join(m['tx_ports'])}", "bad_request")
            writes.append(("rf_port_select", d["tx_port"], "voltage0", True))
        if not writes:
            raise InstrumentError("没有要修改的参数", "bad_request")
        if d.get("rx_lo") is not None and self.streamer is not None and self.streamer.watch_cfg:
            self._stop_watch()                             # 手动改接收频率即退出双频守候
        with self.lock:
            for attr, val, chan, out in writes:
                self._wa(attr, val, chan, out)
        rf = self.read_settings()
        if fs_changed and self.streamer is not None:
            self.streamer.reopen = True
        if fs_changed and self.txbuf_info and self.txbuf_info["kind"] == "iq":
            self.txbuf_info.update(fs=rf["fs"], period_s=self.txbuf_info["samples"] / rf["fs"])
            rf = self.read_settings()
        if fs_changed and self.txbuf is not None and self._txbuf_req:
            try:                                       # 波形按采样点生成：采样率变了就重新生成
                self.tx_waveform(self._txbuf_req)
                rf = self.rf
            except InstrumentError as exc:
                LOG.warning("采样率改变后重新生成发射波形失败：%s", exc)
        self.emit("device", self.status())
        return rf

    # -- 发射 -------------------------------------------------------------
    @property
    def tx_enabled(self) -> bool:
        return bool(self.conn.get("tx_enable"))

    def require_tx(self):
        if not self.tx_enabled:
            raise InstrumentError("发射未允许：先在「发射」卡片打开「允许发射」", "tx_disabled")

    def set_tx_enable(self, on: bool) -> dict:
        self.conn["tx_enable"] = bool(on)
        if not on:
            if self.vna is not None and self.vna.running:
                self.vna.stop()
            if self.online:
                self.tx_off()
        if self.online:
            self.read_settings()
        self.emit("device", self.status())
        return self.status()

    def tx_active(self) -> bool:
        dds = (self.rf or {}).get("dds") or {}
        return bool(self.txbuf is not None or dds.get("on"))

    def rx_channels(self) -> int:
        """接收通道数（1 或 2）：按 cf-ad9361-lpc 里带 scan-element 的输入通道数 / 2。"""
        dev = self.ctx.get("devices", {}).get(RXDEV)
        if not dev:
            return 1
        n = sum(1 for c in dev["channels"] if not c["output"] and c.get("format"))
        return max(1, n // 2)

    def tx_mask(self) -> int:
        """TX1 I/Q 在 DDS 设备里的扫描掩码；没有 DMA 发射通道时为 0。"""
        dev = self.ctx.get("devices", {}).get(DDS)
        if not dev:
            return 0
        idx = [c.get("index") for c in dev["channels"] if c["output"] and c.get("format")
               and c["id"] in ("voltage0", "voltage1")]
        return sum(1 << i for i in idx if i is not None) if len(idx) == 2 else 0

    def _read_dds_locked(self) -> dict | None:
        if DDS not in self.ctx.get("devices", {}):
            return None
        try:
            f1 = _num(self._ra("frequency", "altvoltage0", True, DDS))
            if f1 is not None and _num(self._try("phase", "altvoltage0", True, DDS)) == 270000:
                f1 = -f1
            s_i = _num(self._ra("scale", "altvoltage0", True, DDS)) or 0.0
            s_q = _num(self._ra("scale", "altvoltage2", True, DDS)) or 0.0
            f2 = _num(self._try("frequency", "altvoltage1", True, DDS))
            if f2 is not None and _num(self._try("phase", "altvoltage1", True, DDS)) == 270000:
                f2 = -f2
            s2 = _num(self._try("scale", "altvoltage1", True, DDS)) or 0.0
            raw = _num(self._ra("raw", "altvoltage0", True, DDS))
        except IIODError:
            return None
        scale = max(s_i, s_q)
        db = (lambda v: round(20 * math.log10(v), 1) if v > 0 else None)
        on = bool(raw) and (scale > 0 or s2 > 0) and self.txbuf is None
        return {"freq": f1, "scale": scale, "scale_db": db(scale), "freq2": f2 if s2 > 0 else None,
                "scale2_db": db(s2), "on": on}

    def _dds_off_locked(self):
        for ch in ("altvoltage0", "altvoltage1", "altvoltage2", "altvoltage3"):
            self._wa("scale", "0", ch, True, DDS)
        self._tx_by_us = False

    def generate_tx(self, request: dict) -> dict:
        """Start the TX generator with a single serialized RF and waveform update."""
        with self.generator_lock, self.lock:
            self._c()
            self.require_tx()
            busy = self.busy_with()
            if busy:
                raise InstrumentError(busy, "busy")
            kind = request.get("kind", "cw")
            if not isinstance(kind, str) or (kind not in ("cw", "two") and kind not in TX_WAVES):
                raise InstrumentError("不支持的信号发生器波形", "bad_request")
            rf = {k: request[k] for k in ("tx_lo", "tx_atten", "tx_bw", "tx_port") if k in request}
            wave = dict(request)
            if kind == "cw":
                try:
                    target = float(request["rf_hz"])
                    bw = float(rf.get("tx_bw", self.rf["tx_bw"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise InstrumentError("请填写输出频率和发射带宽", "bad_request") from exc
                lo, hi = self.meta()["lo_range_hw"]
                if not lo <= target <= hi or not math.isfinite(bw) or bw <= 0:
                    raise InstrumentError("目标射频或带宽超出设备范围", "bad_request")
                # Keep the CW away from LO leakage and inside the TX passband.
                offset = round(min(self.rf["fs"] / 8, bw / 4, (hi-lo) / 2))
                if target - offset < lo:
                    offset = -offset
                rf["tx_lo"] = round(target) - offset
                wave["freq"] = offset
            if kind in ("cw", "tone", "two"):
                wave["on"] = True
                if kind != "two":
                    wave.pop("freq2", None)
                elif wave.get("freq2") is None:
                    raise InstrumentError("双音模式需要第二个基带频率", "bad_request")
            if self.tx_active():
                self.tx_off()
            try:
                if rf:
                    self.apply(rf)
                if kind in ("cw", "tone", "two"):
                    return self.set_dds(wave)
                return self.tx_waveform(wave)
            except Exception:
                if self.online:
                    self.tx_off()
                raise

    def set_dds(self, d: dict) -> dict:
        """DDS 单音 / 双音：I 路相位 90°、Q 路 0°（与 IIO Oscilloscope 的 One CW Tone 一致，得到 +f 的单边带）。
        F2 有值时再叠加第二个单音（双音互调测试）。两音幅度之和不超过满幅。"""
        if DDS not in self.ctx.get("devices", {}):
            raise InstrumentError("设备里没有 DDS", "unsupported")
        if not d.get("on"):
            self._txbuf_close()
            with self.lock:
                self._dds_off_locked()
            return self.read_settings()
        self.require_tx()
        fs = self.rf.get("fs") or 30.72e6
        try:
            f = float(d.get("freq", 1e6))
            sdb = float(d.get("scale_db", -30))
            f2 = float(d["freq2"]) if d.get("freq2") not in (None, "") else None
            s2db = float(d["scale2_db"]) if d.get("scale2_db") not in (None, "") else sdb
        except (TypeError, ValueError) as exc:
            raise InstrumentError("单音频率 / 幅度必须是数字", "bad_request") from exc
        for v in (f, f2):
            if v is not None and not 0 < abs(v) < fs / 2:
                raise InstrumentError(f"单音频率须在 0 ~ ±{fs / 2 / 1e6:.3f} MHz（采样率的一半）内", "bad_request")
        for v in (sdb, s2db if f2 is not None else sdb):
            if not -60 <= v <= 0:
                raise InstrumentError("单音幅度范围 −60 ~ 0 dBFS", "bad_request")
        a1 = 10 ** (sdb / 20)
        a2 = 10 ** (s2db / 20) if f2 is not None else 0.0
        if a1 + a2 > 1.0001:
            raise InstrumentError("两个单音幅度之和超过满幅（例如各用 −6 dBFS 或更小）", "bad_request")
        self._txbuf_close()
        with self.lock:
            s1, s2 = f"{a1:.6f}", f"{a2:.6f}"
            f2w = f2 if f2 is not None else f
            for ch, freq, ph, sc in (("altvoltage0", f, 90000, s1), ("altvoltage2", f, 0, s1),
                                     ("altvoltage1", f2w, 90000, s2), ("altvoltage3", f2w, 0, s2)):
                self._wa("frequency", str(int(round(abs(freq)))), ch, True, DDS)
                self._wa("phase", str((-ph if freq < 0 else ph) % 360000), ch, True, DDS)
                self._wa("scale", sc, ch, True, DDS)
            self._wa("raw", "1", "altvoltage0", True, DDS)
            self._tx_by_us = True
        return self.read_settings()

    # -- 任意波形（DMA 循环缓冲区） -----------------------------------------
    def _txbuf_close(self):
        buf, self.txbuf = self.txbuf, None
        self.txbuf_info = None
        if buf is not None:
            try:
                buf.close()
            except Exception:  # noqa: BLE001
                pass

    def tx_waveform(self, d: dict) -> dict:
        """生成波形并以循环缓冲区发射。d: {kind, scale_db, freq, bw, spacing, period, iq_b64}。"""
        import base64
        import numpy as np
        self.require_tx()
        mask = self.tx_mask()
        if not mask:
            raise InstrumentError("固件没有 DMA 发射通道（cf-ad9361-dds-core-lpc voltage0/1）", "unsupported")
        fs = float(self.rf.get("fs") or 2.4e6)
        kind = d.get("kind") or "tone"
        if kind not in TX_WAVES:
            raise InstrumentError(f"波形只能是 {' / '.join(TX_WAVES)}", "bad_request")
        try:
            sdb = float(d.get("scale_db", -12))
        except (TypeError, ValueError) as exc:
            raise InstrumentError("幅度必须是数字", "bad_request") from exc
        if not -60 <= sdb <= 0:
            raise InstrumentError("幅度范围 −60 ~ 0 dBFS（峰值）", "bad_request")
        if kind == "iq":
            encoded = d.get("iq_b64")
            if not isinstance(encoded, str) or len(encoded) > 4 * ((4 * TX_MAX_SAMPLES + 2) // 3):
                raise InstrumentError("IQ 文件须为 int16 小端 I/Q，最大 4 MiB", "bad_request")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise InstrumentError("IQ 数据不是合法的 base64", "bad_request") from exc
            if not 16 <= len(raw) <= 4 * TX_MAX_SAMPLES or len(raw) % 4:
                raise InstrumentError("IQ 数据须为 int16 小端 I/Q 交错，长度为 4 的倍数", "bad_request")
            x = np.frombuffer(raw, dtype="<i2").astype(np.float32).view(np.complex64)
            pk = float(max(np.abs(x.real).max(), np.abs(x.imag).max())) or 1.0
            x = x / pk
        else:
            try:
                x = make_waveform(kind, fs, d)
            except (TypeError, ValueError) as exc:
                raise InstrumentError(f"波形参数无效：{exc}", "bad_request") from exc
        source_points = len(x)
        if len(x) < TX_MIN_SAMPLES:                    # DMA 缓冲区太短不稳：整周期重复到至少 4096 点
            x = np.tile(x, -(-TX_MIN_SAMPLES // len(x)))
        if len(x) > TX_MAX_SAMPLES:
            raise InstrumentError(f"波形太长（{len(x)} 点，最多 {TX_MAX_SAMPLES}）", "bad_request")
        x = x * (10 ** (sdb / 20))
        iq = np.empty(2 * len(x), dtype="<i2")
        iq[0::2] = np.clip(np.round(x.real * TX_FULL_SCALE), -32768, 32767)
        iq[1::2] = np.clip(np.round(x.imag * TX_FULL_SCALE), -32768, 32767)
        pwr = float(np.mean(np.abs(x) ** 2))
        info = {"kind": kind, "label": TX_WAVES[kind], "samples": len(x), "fs": fs, "period_s": len(x) / fs,
                "peak_dbfs": round(sdb, 1), "rms_dbfs": round(10 * math.log10(pwr + 1e-20), 1),
                "params": {k: d.get(k) for k in ("freq", "bw", "spacing", "period") if d.get(k) is not None}}
        info["source_samples"] = source_points
        if kind in ("preset", "pulse"):
            info["repeat_hz"] = fs / source_points
            if kind == "preset":
                info["label"] = arbwave.PRESETS[d.get("preset", "triangle")][0]
            else:
                info["duty_pct"] = 100 * np.count_nonzero(x[:source_points]) / source_points
        self._txbuf_close()
        with self.lock:
            if self._tx_by_us:
                self._dds_off_locked()
        if self.conn["type"] == "sim":
            self.txbuf = self.sim.tx_start(x.astype(np.complex64))
        else:
            self.txbuf = IIODTxBuffer(self.conn["host"], int(self.conn["port"]), iq.tobytes(), len(x), mask)
        self.txbuf_info = info
        self._txbuf_req = {k: v for k, v in d.items() if k != "iq_b64"} if kind != "iq" else None
        return self.read_settings()

    def tx_off(self) -> dict:
        with self.lock:
            self._txbuf_close()
            if DDS in self.ctx.get("devices", {}):
                self._dds_off_locked()
        return self.read_settings()

    # -- 供 VNA 使用 ------------------------------------------------------
    def snapshot_rf(self) -> dict:
        return dict(self.rf)

    def restore_rf(self, old: dict):
        restore = {k: old.get(k) for k in ("tx_lo", "fs", "rx_bw", "tx_bw", "tx_atten") if old.get(k)}
        if old.get("rx_lo_hw"):
            restore["rx_lo"] = old["rx_lo_hw"] - self.off
        if old.get("gain_mode"):
            restore["gain_mode"] = old["gain_mode"]
        if old.get("gain_mode") == "manual" and old.get("gain") is not None:
            restore["gain"] = old["gain"]
        if restore:
            self.apply(restore)
        if old.get("rx2_gain") is not None and self.rx_channels() >= 2:
            try:
                self.set_rx2_gain(old["rx2_gain"])
            except InstrumentError:
                pass

    def set_rx2_gain(self, g: float):
        with self.lock:
            try:
                if self._try("gain_control_mode", "voltage1") not in ("", "manual"):
                    self._wa("gain_control_mode", "manual", "voltage1")
            except IIODError:
                pass
            self._wa("hardwaregain", f"{float(g):.0f}", "voltage1")

    def tune_pair(self, lo_hw: float):
        """收发本振同时设到 lo_hw（硬件频率，不含上变频器偏移）。"""
        v = str(int(round(lo_hw)))
        with self.lock:
            self._wa("frequency", v, "altvoltage0", True)
            self._wa("frequency", v, "altvoltage1", True)

    def open_source(self, fs, block=None, channels=1, buffers=None):
        if self.conn["type"] == "sim":
            return self.sim.source(fs, block=block, channels=channels)
        return IIODSource(self.conn["host"], int(self.conn["port"]), fs, block, channels, buffers)

    def tune_rx(self, lo_hw: float):
        with self.lock:
            self._wa("frequency", str(int(round(lo_hw))), "altvoltage0", True)

    def get_scan(self):
        if self.scan is None:
            from .sdrscan import SpectrumScan
            self.scan = SpectrumScan(self)
        return self.scan

    def get_vna(self):
        if self.vna is None:
            from .vna import VNA
            self.vna = VNA(self)
        return self.vna

    # -- 传感器 -----------------------------------------------------------
    def sensors(self) -> dict:
        out: dict = {"t": time.time()}
        with self.lock:
            t = _num(self._try("input", "temp0"))
            out["phy_temp"] = round(t / 1000, 1) if t is not None else None
            r = _num(self._try("rssi", "voltage0"))
            out["rssi"] = r
            if XADC in self.ctx.get("devices", {}):
                xd = self.ctx["devices"][XADC]
                for ch in xd["channels"]:
                    try:
                        raw = _num(self._ra("raw", ch["id"], False, XADC))
                        scale = _num(self._ra("scale", ch["id"], False, XADC))
                        if ch["id"].startswith("temp"):
                            off = _num(self._try("offset", ch["id"], False, XADC)) or 0.0
                            out["xadc_temp"] = round((raw + off) * scale / 1000, 1)
                        elif ch.get("name"):
                            out[ch["name"]] = round(raw * scale / 1000, 4)
                    except (IIODError, TypeError):
                        continue
        self.last_sensors = out
        return out

    def poll(self):
        if not self.online:
            return
        try:
            s = self.sensors()
            s["streaming"] = bool(self.streamer and self.streamer.running)
            if self.streamer is not None:
                s["stream"] = dict(self.streamer.stats)
            self.emit("sdr_status", s)
        except InstrumentError:
            pass

    # -- 数据流 -----------------------------------------------------------
    def _open_source(self, fs, **kw):
        return self.open_source(fs, **kw)

    def _watch_retune(self, lo_rf: float):
        self.tune_rx(lo_rf + self.off)

    def _rf_now(self):
        return {"lo": self.rf.get("rx_lo") or 0.0, "fs": self.rf.get("fs") or 2.4e6}

    def stream_subscribe(self):
        from .sdrdsp import SdrStreamer
        self._c()
        if self.busy_with():
            raise InstrumentError(f"{self.busy_with()}，先停止再接收", "busy")
        with self.lock:
            if self._stop_timer is not None:
                self._stop_timer.cancel()
                self._stop_timer = None
            if self.streamer is None:
                self.streamer = SdrStreamer(self._open_source, self._rf_now, retune=self._watch_retune)
            q = self.streamer.subscribe()
            if not self.streamer.running:
                self.streamer.start()
                self.emit("device", self.status())
        return q

    def stream_unsubscribe(self, q):
        st = self.streamer
        if st is None:
            return
        if st.unsubscribe(q) == 0:
            with self.lock:
                if self._stop_timer is not None:
                    self._stop_timer.cancel()
                self._stop_timer = threading.Timer(2.0, self._idle_stop)
                self._stop_timer.daemon = True
                self._stop_timer.start()

    def _idle_stop(self):
        st = self.streamer
        if st is not None and st.n_subs == 0:
            self.stream_stop()

    def stream_stop(self):
        st = self.streamer
        if st is not None and st.running:
            st.stop()
            self.emit("device", self.status())

    def set_dsp(self, d: dict) -> dict:
        from .sdrdsp import MODES, SdrStreamer, clamp_bw
        kw = {}
        if "mode" in d:
            if d["mode"] not in MODES:
                raise InstrumentError("解调方式无效", "bad_request")
            kw["mode"] = d["mode"]
        fs = self.rf.get("fs") or 2.4e6
        try:
            if d.get("offset") is not None:
                off = float(d["offset"])
                if abs(off) > fs / 2:
                    raise InstrumentError("监听频率不在当前采样带宽内", "bad_request")
                kw["offset"] = off
            if "bw" in d:
                kw["bw"] = float(d["bw"]) if d["bw"] not in (None, "") else None
                mode = kw.get("mode") or (self.streamer.params["mode"] if self.streamer else "off")
                if kw["bw"] is not None:
                    if not kw["bw"] > 0:
                        raise InstrumentError("滤波带宽必须大于 0", "bad_request")
                    if mode in MODES and mode != "off":
                        kw["bw"] = clamp_bw(kw["bw"], fs, mode)
            if "squelch" in d:
                kw["squelch"] = float(d["squelch"]) if d["squelch"] not in (None, "") else None
            if d.get("fft_size") is not None:
                n = int(d["fft_size"])
                if n not in (512, 1024, 2048, 4096, 8192, 16384):
                    raise InstrumentError("FFT 点数只能是 512 ~ 16384 的 2 的幂", "bad_request")
                kw["fft_size"] = n
            if d.get("fps") is not None:
                kw["fps"] = min(max(float(d["fps"]), 2.0), 30.0)
            if d.get("avg") is not None:
                kw["avg"] = min(max(int(d["avg"]), 1), 16)
            if d.get("time_points") is not None:
                kw["time_points"] = min(max(int(d["time_points"]), 64), 8192)
            if "vfo2" in d:
                kw["vfo2"] = self._vfo(d["vfo2"], fs, "第二路") if d["vfo2"] else None
        except (TypeError, ValueError) as exc:
            raise InstrumentError("解调参数必须是数字", "bad_request") from exc
        with self.lock:
            if self.streamer is None:
                self.streamer = SdrStreamer(self._open_source, self._rf_now, retune=self._watch_retune)
            self.streamer.set_params(**kw)
            return dict(self.streamer.params)

    def _vfo(self, v: dict, fs: float, label: str, need_squelch=False) -> dict:
        from .sdrdsp import MODES, clamp_bw
        if not isinstance(v, dict):
            raise InstrumentError(f"{label}设置格式不对", "bad_request")
        mode = v.get("mode") or "nfm"
        if mode not in MODES or mode == "off":
            raise InstrumentError(f"{label}解调方式无效", "bad_request")
        try:
            f = parse_hz(v.get("freq"))
            bw = float(v["bw"]) if v.get("bw") not in (None, "") else None
            sq = float(v["squelch"]) if v.get("squelch") not in (None, "") else None
        except (TypeError, ValueError) as exc:
            raise InstrumentError(f"{label}频率 / 带宽 / 静噪必须是数字", "bad_request") from exc
        if not f > 0:
            raise InstrumentError(f"{label}频率无效", "bad_request")
        if need_squelch and sq is None:
            sq = -60.0
        if sq is not None and not -140 <= sq <= 0:
            raise InstrumentError(f"{label}静噪范围 −140 ~ 0 dBFS", "bad_request")
        return {"freq": f, "mode": mode, "bw": clamp_bw(bw, fs, mode) if bw else None, "squelch": sq}

    def _stop_watch(self):
        """关闭守候并等接收线程真正放下它（否则线程里正在执行的一步可能在之后又改一次本振）。"""
        st = self.streamer
        if st is None:
            return
        st.set_watch(None)
        for _ in range(100):
            if st.watch is None or not st.running:
                break
            time.sleep(0.01)
        st.watch = None
        st.stats["watch"] = None

    def set_watch(self, d: dict) -> dict:
        """双频守候：{on, a: {freq, mode, bw, squelch}, b: {…}, dwell, hang, priority: "a"|"b"|null}。
        关闭时接收机停在最后守候的那个频率上（本振、解调方式、偏移一并设好）。"""
        from .sdrdsp import WATCH_OFFSET, SdrStreamer
        self._c()
        if self.busy_with():
            raise InstrumentError(self.busy_with(), "busy")
        with self.lock:
            if self.streamer is None:
                self.streamer = SdrStreamer(self._open_source, self._rf_now, retune=self._watch_retune)
        st = self.streamer
        if not d.get("on"):
            w = st.watch
            self._stop_watch()
            if w is not None:
                c = w.ch[w.cur]
                off = WATCH_OFFSET.get(c["mode"], -200e3)
                self.apply({"rx_lo": c["freq"] - off})
                st.set_params(mode=c["mode"], offset=off, bw=c.get("bw"), squelch=None)
            return {"watch": None, "dsp": dict(st.params)}
        fs = self.rf.get("fs") or 2.4e6
        a = self._vfo(d.get("a"), fs, "频率 A", True)
        b = self._vfo(d.get("b"), fs, "频率 B", True)
        lo0, lo1 = self.meta()["lo_range"]
        for c, name in ((a, "A"), (b, "B")):
            lo = c["freq"] - WATCH_OFFSET.get(c["mode"], -200e3)
            if not lo0 <= lo <= lo1:
                raise InstrumentError(f"频率 {name} {c['freq'] / 1e6:g} MHz 超出调谐范围（{lo0 / 1e6:g} ~ {lo1 / 1e6:g} MHz）",
                                      "bad_request")
        try:
            dwell = min(max(float(d.get("dwell", 0.2)), 0.05), 5.0)
            hang = min(max(float(d.get("hang", 1.5)), 0.0), 30.0)
        except (TypeError, ValueError) as exc:
            raise InstrumentError("驻留 / 保持时间必须是数字", "bad_request") from exc
        pr = d.get("priority")
        if pr not in (None, "", "a", "b"):
            raise InstrumentError("优先频率只能是 a / b / 无", "bad_request")
        cfg = {"ch": [a, b], "dwell": dwell, "hang": hang, "priority": {"a": 0, "b": 1}.get(pr)}
        st.set_watch(cfg)
        self.emit("device", self.status())
        return {"watch": {**cfg, "priority": pr or None}, "dsp": dict(st.params)}

    # -- 调谐范围（指南附录 E） ---------------------------------------------
    def ssh_exec(self, cmd: str, timeout: float = 15.0) -> str:
        if self.conn.get("type") == "sim":
            return self.sim.shell(cmd)
        argv = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                "-o", "ConnectTimeout=6", "-p", "22", f"{self.conn.get('ssh_user') or 'root'}@{self.conn['host']}", cmd]
        env = dict(os.environ)
        pw = self.conn.get("ssh_password") or ""
        if pw:
            if not shutil.which("sshpass"):
                raise InstrumentError("电脑上没有 sshpass，无法自动登录（可在终端里手动执行附录 E 的命令）", "unsupported")
            argv = ["sshpass", "-e", "ssh", "-o", "PubkeyAuthentication=no"] + argv[1:]
            env["SSHPASS"] = pw
        else:
            argv.insert(1, "-oBatchMode=yes")
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise InstrumentError("SSH 执行超时", "timeout") from exc
        if r.returncode == 255:
            raise InstrumentError(f"SSH 登录失败：{(r.stderr or '').strip()[:120]}", "connect_failed")
        return r.stdout + r.stderr

    @staticmethod
    def _parse_env(text: str) -> dict:
        env = {}
        for ln in text.splitlines():
            if "=" in ln and not ln.startswith("##"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip()
        return env

    def tuning_status(self) -> dict:
        env = self._parse_env(self.ssh_exec("fw_printenv attr_name attr_val compatible 2>&1"))
        if all(env.get(k) == v for k, v in EXT_ENV):
            mode = "extended"
        elif not any(k in env for k, _ in EXT_ENV):
            mode = "default"
        else:
            mode = "custom"
        out = {"env": {k: env.get(k) for k, _ in EXT_ENV}, "env_mode": mode, "conv_offset": self.off}
        if self.online:
            m = self.meta()
            out.update(lo_range_hw=m["lo_range_hw"], lo_range=m["lo_range"], active_mode=m["tuning_mode"])
            out["pending_reboot"] = mode in ("default", "extended") and mode != m["tuning_mode"]
        return out

    def set_tuning(self, mode: str) -> dict:
        """写 U-Boot 环境变量并重启板子。先把完整的 fw_printenv 备份到 data/sdr/。"""
        if mode not in TUNING_MODES:
            raise InstrumentError("调谐范围只能是 default 或 extended", "bad_request")
        full = self.ssh_exec("fw_printenv 2>&1")
        if "=" not in full:
            raise InstrumentError(f"读取 fw_printenv 失败：{full.strip()[:120]}", "io_error")
        backup = None
        if self.data_dir is not None:
            d = os.path.join(str(self.data_dir), "sdr")
            os.makedirs(d, exist_ok=True)
            sn = (self.info.get("serial") or "unknown")[-12:]
            backup = os.path.join(d, f"fw_printenv_{sn}_{time.strftime('%Y%m%d_%H%M%S')}.txt")
            with open(backup, "w", encoding="utf-8") as f:
                f.write(full)
        if mode == "extended":
            cmd = " && ".join(f"fw_setenv {k} {v}" for k, v in EXT_ENV)
        else:
            cmd = "; ".join(f"fw_setenv {k}" for k, _ in EXT_ENV)
        self.ssh_exec(cmd + " 2>&1", timeout=30)
        env = self._parse_env(self.ssh_exec("fw_printenv attr_name attr_val compatible 2>&1"))
        ok = all(env.get(k) == v for k, v in EXT_ENV) if mode == "extended" else not any(k in env for k, _ in EXT_ENV)
        if not ok:
            raise InstrumentError(f"写入环境变量后核对不一致：{env}（备份在 {backup}）", "io_error")
        self.ssh_exec("(sleep 1; reboot) >/dev/null 2>&1 &", timeout=10)
        self.disconnect(user=False)
        self._fast_retry_until = time.monotonic() + 150
        self.next_retry = time.monotonic() + (0.5 if self.conn.get("type") == "sim" else 12.0)
        self.fail_count = 0
        self._set_state("connecting", "板子重启中（约 30 秒），之后自动重新连接…")
        return {"mode": mode, "env": env, "backup": backup, "rebooting": True}

    # -- 单次采集（自检用） -------------------------------------------------
    def capture(self, n: int = 16384):
        import numpy as np
        if self.busy_with():
            raise InstrumentError(self.busy_with(), "busy")
        was = self.streamer is not None and self.streamer.running
        if was:
            self.streamer.stop()
        try:
            src = self._open_source(self.rf.get("fs") or 2.4e6)
            try:
                out = []
                got = 0
                src.read()                                     # 丢掉切换参数前留在缓冲区里的旧数据
                while got < n:
                    x = src.read()
                    out.append(x)
                    got += len(x)
            finally:
                src.close()
            return np.concatenate(out)[:n]
        finally:
            if was and self.streamer is not None and self.streamer.n_subs:
                self.streamer.start()

    def loopback_test(self) -> dict:
        """指南第 5 节回环：本振 2400 MHz、30.72 MS/s、18 MHz 带宽、DDS 1 MHz −30 dBFS、TX 衰减 10 dB。
        结束后恢复原参数并关闭 DDS。需要馈线（或两根天线）连接 TX 与 RX。"""
        with self.generator_lock:
            self.require_tx()
            if self.tx_active() or self.busy_with():
                raise InstrumentError("先停止当前发射或扫频，再进行回环自检", "busy")
            return self._run_loopback_test()

    def _run_loopback_test(self) -> dict:
        old = dict(self.rf)
        try:
            self.apply({"rx_lo": 2.4e9 - self.off, "tx_lo": 2.4e9, "fs": 30.72e6, "rx_bw": 18e6, "gain_mode": "slow_attack",
                        "tx_atten": 10})
            with self.lock:
                try:
                    self._wa("rf_bandwidth", "18000000", "voltage0", True)
                except IIODError:
                    pass
            self.set_dds({"on": True, "freq": 1e6, "scale_db": -30})
            time.sleep(0.3)
            x = self.capture(16384)
        finally:
            try:
                self.tx_off()
                restore = {k: old.get(k) for k in ("rx_lo", "tx_lo", "fs", "rx_bw", "tx_atten") if old.get(k)}
                if old.get("gain_mode"):
                    restore["gain_mode"] = old["gain_mode"]
                if old.get("gain_mode") == "manual" and old.get("gain") is not None:
                    restore["gain"] = old["gain"]
                self.apply(restore)
            except InstrumentError:
                pass
        return analyze_loopback(x, 30.72e6, 1e6)


# ---------------------------------------------------------------------------
# 收藏频段（全景扫描 / 接收机共用）：data/sdr/bands.json
# ---------------------------------------------------------------------------
_bands_lock = threading.Lock()


def _bands_file(data_dir):
    return os.path.join(str(data_dir), "sdr", "bands.json") if data_dir is not None else None


def load_bands(data_dir) -> list:
    import json
    path = _bands_file(data_dir)
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [b for b in data if isinstance(b, dict) and b.get("name")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_bands(data_dir, bands):
    import json
    path = _bands_file(data_dir)
    if not path:
        raise InstrumentError("没有数据目录，无法保存频段", "unsupported")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(bands, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def save_band(data_dir, d: dict) -> list:
    name = str(d.get("name") or "").strip()[:40]
    if not name:
        raise InstrumentError("频段名称不能为空", "bad_request")
    try:
        start, stop = parse_hz(d.get("start")), parse_hz(d.get("stop"))
    except ValueError as exc:
        raise InstrumentError("频段起止频率格式不对", "bad_request") from exc
    if not 0 < start < stop <= 7e9:
        raise InstrumentError("频段须满足 0 < 起始 < 终止 ≤ 7 GHz", "bad_request")
    with _bands_lock:
        bands = [b for b in load_bands(data_dir) if b["name"] != name]
        bands.append({"name": name, "start": start, "stop": stop, "note": str(d.get("note") or "")[:200],
                      "t": time.time()})
        bands.sort(key=lambda b: b["start"])
        if len(bands) > 200:
            raise InstrumentError("收藏频段最多 200 个", "bad_request")
        _write_bands(data_dir, bands)
    return bands


def delete_band(data_dir, name: str) -> list:
    with _bands_lock:
        bands = [b for b in load_bands(data_dir) if b["name"] != name]
        _write_bands(data_dir, bands)
    return bands


def make_waveform(kind: str, fs: float, d: dict):
    """循环播放的基带波形（complex64，峰值归一化到 1）。长度取整数周期，首尾相接无跳变（线性调频除外）。"""
    import numpy as np
    fs = float(fs)

    def hz(key, default):
        v = d.get(key)
        return parse_hz(v) if v not in (None, "") else float(default)

    if kind in ("preset", "pulse"):
        repeat = hz("freq", 10e3)
        if not fs / TX_MAX_SAMPLES <= repeat <= fs / 4:
            raise ValueError(f"重复频率须在 {fs / TX_MAX_SAMPLES:g} 到 {fs / 4:g} Hz 之间")
        n = round(fs / repeat)
        if kind == "pulse":
            duty = float(d.get("duty", 50))
            if not 0 < duty < 100:
                raise ValueError("占空比须大于 0 且小于 100%")
            high = round(n * duty / 100)
            if not 0 < high < n:
                raise ValueError("高低电平各需至少一个采样点，请调整重复频率或占空比")
            x = (np.arange(n) < high).astype(np.float32)
        else:
            key = d.get("preset", "triangle")
            if not isinstance(key, str) or key not in arbwave.PRESETS:
                raise ValueError("请选择有效的任意波预设")
            # Evaluate the preset at the actual sample phases even for long periods.
            fn = arbwave.compile_formula(arbwave.PRESETS[key][1])
            x = np.fromiter((fn(i/n, n, i) for i in range(n)), dtype=np.float32, count=n)
    elif kind == "tone":
        f = hz("freq", 100e3)
        if not 0 < abs(f) < fs / 2:
            raise ValueError(f"频率须在 0 ~ ±{fs / 2 / 1e6:.3f} MHz 内")
        n = 1 << 14
        cycles = max(1, round(abs(f) * n / fs))                # 整数周期：实际频率微调到 cycles·fs/n
        x = np.exp(2j * np.pi * math.copysign(cycles, f) * np.arange(n) / n)
    elif kind == "comb":
        bw, sp = hz("bw", fs * 0.8), hz("spacing", 100e3)
        if not 0 < bw <= fs * 0.9 or not fs / TX_MAX_SAMPLES < sp < bw:
            raise ValueError("梳状谱带宽须 ≤ 0.9·采样率，间隔须小于带宽")
        n = int(round(fs / sp))
        k = np.arange(-int(bw / 2 / (fs / n)), int(bw / 2 / (fs / n)) + 1)
        k = k[k != 0]                                            # 去掉直流（与本振泄漏重合）
        ph = np.pi * np.arange(len(k)) ** 2 / len(k)            # Schroeder 相位，降低峰均比
        X = np.zeros(n, dtype=np.complex128)
        X[k % n] = np.exp(1j * ph)
        x = np.fft.ifft(X)
    elif kind == "noise":
        bw = hz("bw", fs * 0.5)
        if not 0 < bw <= fs * 0.95:
            raise ValueError("噪声带宽须在 0 ~ 0.95·采样率")
        n = 1 << 16
        f = np.fft.fftfreq(n, 1 / fs)
        X = np.exp(2j * np.pi * np.random.default_rng(1).random(n)) * (np.abs(f) <= bw / 2)
        X[0] = 0
        x = np.fft.ifft(X)
    elif kind == "chirp":
        bw, period = hz("bw", fs * 0.5), float(d.get("period") or 1e-3)
        if not 0 < bw <= fs * 0.95:
            raise ValueError("扫频宽度须在 0 ~ 0.95·采样率")
        n = int(round(fs * period))
        if not 256 <= n <= TX_MAX_SAMPLES:
            raise ValueError(f"周期须在 {256 / fs * 1e6:.1f} µs ~ {TX_MAX_SAMPLES / fs * 1e3:.0f} ms")
        t = np.arange(n) / fs
        x = np.exp(1j * np.pi * (bw / period * t ** 2 - bw * t))   # −bw/2 → +bw/2
    else:
        raise ValueError(f"未知波形 {kind}")
    pk = float(np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))) or 1.0
    return (x / pk).astype(np.complex64)


def analyze_loopback(x, fs: float, f_tone: float) -> dict:
    import numpy as np
    n = len(x)
    win = np.hanning(n)
    X = np.fft.fft(x * win)
    p = np.abs(X) ** 2
    freqs = np.fft.fftfreq(n, 1 / fs)
    p_nodc = p.copy()
    p_nodc[np.abs(freqs) < fs / n * 4] = 0
    k = int(np.argmax(p_nodc))
    f_peak = float(freqs[k])
    floor = float(np.median(p)) + 1e-20
    snr = float(10 * np.log10(p[k] / floor))
    I = np.fft.fft(x.real * win)[k]
    Q = np.fft.fft(x.imag * win)[k]
    phase = float((np.degrees(np.angle(I) - np.angle(Q)) + 180) % 360 - 180)
    peak_code = float(max(np.abs(x.real).max(), np.abs(x.imag).max()) * 2048)
    amp_db = float(10 * np.log10(p[k] / (win.sum() ** 2) + 1e-20))
    clipped = peak_code >= 2040
    ok = snr > 25 and abs(abs(phase) - 90) < 25 and abs(f_peak - f_tone) < f_tone * 0.05 and not clipped
    seg = x[:400]
    return {"ok": bool(ok), "f_peak": f_peak, "snr_db": round(snr, 1), "phase_deg": round(phase, 1),
            "level_dbfs": round(amp_db, 1), "peak_code": round(peak_code), "clipped": bool(clipped),
            "wave": {"i": [round(float(v) * 2048) for v in seg.real], "q": [round(float(v) * 2048) for v in seg.imag],
                     "fs": fs},
            "verdict": ("通过：两路平滑正弦，相位约差 90°" if ok else
                        "未通过：" + ("波形削顶，加大 TX 衰减" if clipped else
                                    "没有看到 1 MHz 单音（检查馈线 / 天线是否接在 TX 与 RX）" if snr <= 25 or
                                    abs(f_peak - f_tone) >= f_tone * 0.05 else "I/Q 相位差不是 90°"))}


# ---------------------------------------------------------------------------
# 电脑端检查（指南 1.2 合格判定 1、2、4、5）
# ---------------------------------------------------------------------------
def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def find_usb() -> dict | None:
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if _read(d + "/idVendor") == USB_VID and _read(d + "/idProduct") == USB_PID:
            return {"path": os.path.realpath(d), "product": _read(d + "/product"),
                    "manufacturer": _read(d + "/manufacturer"), "serial": _read(d + "/serial"),
                    "speed": _read(d + "/speed")}
    return None


def find_console() -> str | None:
    hits = sorted(glob.glob("/dev/serial/by-id/*PlutoSDR*"))
    if hits:
        return os.path.realpath(hits[0])
    usb = find_usb()
    if usb:
        for tty in glob.glob("/sys/class/tty/ttyACM*"):
            if os.path.realpath(tty + "/device").startswith(usb["path"]):
                return "/dev/" + os.path.basename(tty)
    return None


def find_netif() -> dict | None:
    usb = find_usb()
    if not usb:
        return None
    for n in glob.glob("/sys/class/net/*"):
        dev = os.path.realpath(n + "/device") if os.path.exists(n + "/device") else ""
        if dev.startswith(usb["path"]):
            return {"name": os.path.basename(n), "state": _read(n + "/operstate")}
    return None


def find_disk() -> dict | None:
    p = "/dev/disk/by-label/PlutoSDR"
    if not os.path.exists(p):
        return None
    real = os.path.realpath(p)
    mount = None
    for ln in _read("/proc/mounts").splitlines():
        parts = ln.split()
        if len(parts) > 1 and os.path.realpath(parts[0]) == real:
            mount = parts[1].replace("\\040", " ")
            break
    return {"device": real, "mount": mount,
            "info_html": bool(mount and os.path.exists(os.path.join(mount, "info.html")))}


def tcp_ms(host: str, port: int, timeout: float = 2.0) -> float | None:
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.monotonic() - t0) * 1000, 1)
    except OSError:
        return None


def ssh_check(host: str, user: str, password: str, port: int = 22) -> tuple[bool, str]:
    if not shutil.which("ssh"):
        return False, "电脑上没有 ssh 命令"
    argv = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=5", "-o", "BatchMode=" + ("no" if password else "yes"), "-p", str(port),
            f"{user}@{host}", "cat /etc/os-release | head -1; uptime"]
    env = dict(os.environ)
    if password:
        if not shutil.which("sshpass"):
            return False, "电脑上没有 sshpass，无法自动输入密码（终端里手动输入即可）"
        argv = ["sshpass", "-e"] + argv[:1] + ["-o", "PubkeyAuthentication=no"] + argv[1:]
        env["SSHPASS"] = password
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=12, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "登录超时"
    if r.returncode == 0:
        return True, " · ".join(x.strip() for x in r.stdout.strip().splitlines() if x.strip())[:160]
    return False, (r.stderr.strip() or f"退出码 {r.returncode}")[:160]


def selftest(dev: NanoSDR, loopback: bool = False) -> dict:
    sim = dev.conn.get("type") == "sim"
    host = dev.conn.get("host") or DEFAULT_HOST
    items = []

    def add(key, title, ok, detail):
        items.append({"key": key, "title": title, "ok": ok, "detail": detail})

    if sim:
        add("usb", "USB 枚举", True, "模拟器")
    else:
        usb = find_usb()
        add("usb", "USB 枚举（IIO）", bool(usb),
            f"{usb['manufacturer']} {usb['product']} · USB {'2.0 高速' if usb['speed'] == '480' else usb['speed'] + ' Mb/s'}"
            if usb else "没有发现 0456:b673：确认接的是背面丝印「USB」的口，换线或换后置 USB 口")
        disk = find_disk()
        add("disk", "PlutoSDR 磁盘", bool(disk),
            (f"{disk['device']} 已挂载到 {disk['mount']}" + ("，有 info.html" if disk["info_html"] else "")
             if disk and disk["mount"] else f"{disk['device']}（未挂载，不影响使用）") if disk else
            "没有名为 PlutoSDR 的磁盘")
        nif = find_netif()
        add("rndis", "RNDIS 网卡", bool(nif), f"{nif['name']}（{nif['state']}）" if nif else "没有找到该设备的 USB 网卡")
        cons = find_console()
        add("console", "PlutoSDR 串口控制台", bool(cons),
            f"{cons}{'' if os.access(cons, os.R_OK | os.W_OK) else '（当前用户无读写权限，需加入 dialout 组）'}"
            if cons else "没有发现 PlutoSDR Serial Console（ttyACM）")
    if not sim:
        t_iio, t_ssh = tcp_ms(host, int(dev.conn.get("port") or DEFAULT_PORT)), tcp_ms(host, 22)
        add("net", f"网络 {host}", t_iio is not None,
            f"IIO 端口 {t_iio} ms，SSH 端口 {t_ssh if t_ssh is not None else '不通'}{' ms' if t_ssh is not None else ''}"
            if t_iio is not None else "连不上：检查 RNDIS 网卡是否启用、地址是否在 192.168.2.x、VPN 是否改了路由")
        ok, msg = ssh_check(host, dev.conn.get("ssh_user") or "root", dev.conn.get("ssh_password") or "")
        add("ssh", "SSH 登录", ok, msg)
    if dev.online:
        i = dev.info
        add("iio", "系统信息", True, f"{i['hw_model']} · 固件 {i['fw']} · 芯片 {i['chip']} · 序列号 {i['serial']}")
        s = dev.sensors()
        bad = []
        if not s.get("phy_temp"):
            bad.append("射频芯片温度读不到")
        for k, (lo, hi, _) in XADC_EXPECT.items():
            if s.get(k) is not None and not lo <= s[k] <= hi:
                bad.append(f"{k} = {s[k]:.3f} V")
        parts = [f"射频芯片 {s.get('phy_temp')} °C"]
        if s.get("xadc_temp") is not None:
            parts.append(f"Zynq {s['xadc_temp']} °C")
        parts += [f"{k} {s[k]:.3f} V" for k in ("vccint", "vccaux", "vccbram") if s.get(k) is not None]
        add("sensors", "传感器（指南 5.2）", not bad, " · ".join(parts) + (" ⚠ " + "，".join(bad) if bad else ""))
    else:
        add("iio", "IIO 连接", False, dev.message or "未连接")
    add("leds", "指示灯", None, "请目视：POWER 常亮，DONE 常亮，STAT 闪烁")
    lb = None
    if loopback and dev.online:
        try:
            lb = dev.loopback_test()
            add("loopback", "收发回环（指南第 5 节）", lb["ok"],
                f"{lb['verdict']} · 峰值 {lb['f_peak'] / 1e6:.4f} MHz，信噪比 {lb['snr_db']} dB，"
                f"相位差 {lb['phase_deg']}°，最大码值 {lb['peak_code']}/2048")
        except InstrumentError as exc:
            add("loopback", "收发回环（指南第 5 节）", False, str(exc))
    passed = all(it["ok"] for it in items if it["ok"] is not None)
    return {"items": items, "passed": passed, "loopback": lb, "t": time.time()}
