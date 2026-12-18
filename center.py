"""调试中心：多仪器注册、连接管理、自动重连、状态轮询与事件广播。

设备：
    dmm    ADCMT 7461A 万用表（沿用 app.py 原有驱动，这里只做适配）
    scope  鼎阳 SDS824X HD 示波器（LAN / USB）
    awg    普源 DG1022U 信号源（USB）
    logic  逻辑分析仪 DreamSourceLab DSLogic Plus（DSView libsigrok4DSL）/ sigrok / 文件导入 / 模拟
    psu    电源：XY-SK120 数控电源（串口 Modbus）或固纬 GPD-3303S（USB 虚拟串口），由连接设置里的 model 选择
    sdr    NanoSDR 软件无线电（Pluto 兼容，USB 网卡 192.168.2.1，iiod / SSH / 串口控制台）
    can    CAN 分析仪（CANable 全系列自动识别：slcan 串口 / candleLight gs_usb 网卡，另支持 SocketCAN）

连接设置保存在 data/devices.json。LAB_SIM=1 时所有新仪器都使用模拟器（不保存设置）。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from pathlib import Path

from instruments.base import InstrumentError
from instruments.canbus import CanAnalyzer
from instruments.dg1022u import DG1022U
from instruments.gpd3303s import GPD3303S
from instruments.logic import LogicAnalyzer
from instruments.plutosdr import NanoSDR
from instruments.sds800x import SDS800XHD
from instruments.sk120 import SK120

LOG = logging.getLogger("center")

PSU_MODELS = {"sk120": SK120, "gpd3303s": GPD3303S}


def psu_class(conn: dict | None):
    return PSU_MODELS.get(str((conn or {}).get("model") or "sk120").lower(), SK120)


POLL_INTERVAL = {"scope": 1.5, "awg": 0.0, "logic": 0.0, "psu": 0.5, "sdr": 2.0, "can": 0.5}


class DeviceCenter:
    def __init__(self, data_dir: Path, dmm_adapter=None, lab_sim: bool = False):
        self.data_dir = Path(data_dir)
        self.config_file = self.data_dir / "devices.json"
        self.lab_sim = lab_sim
        self.dmm = dmm_adapter
        self.clients: list[queue.Queue] = []
        self.clients_lock = threading.Lock()
        self.busy: dict[str, str] = {}        # 设备 id → 占用它的联合测量任务说明
        saved = self._load_config()
        self.devices = {}
        for cls, dev_id in ((SDS800XHD, "scope"), (DG1022U, "awg"), (LogicAnalyzer, "logic"), (SK120, "psu"),
                            (NanoSDR, "sdr"), (CanAnalyzer, "can")):
            conn = dict(saved.get(dev_id) or {})
            if dev_id == "psu":
                cls = psu_class(conn)
            if lab_sim:
                conn["type"] = "sim"
                conn["autoconnect"] = True
            self.devices[dev_id] = cls(dev_id, conn, on_event=self.broadcast)
        for dev in self.devices.values():
            if hasattr(dev, "data_dir"):
                dev.data_dir = self.data_dir
            if hasattr(dev, "restore_state"):
                dev.restore_state()
        self._connecting: set = set()
        self._polling: set = set()
        self._last_poll: dict = {}
        self._stop = threading.Event()
        self._thread = None
        from instruments.joint import JointRunner
        self.joint = JointRunner(self, self.data_dir / "joint")

    # -- 生命周期 ---------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._monitor, name="center-monitor", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        prog = getattr(self, "psu_program", None)       # 电源可编程输出
        if prog is not None:
            try:
                prog.stop(wait=2.0)
            except Exception:  # noqa: BLE001
                LOG.exception("停止可编程输出失败")
        try:
            self.joint.stop(wait=2.0)
        except Exception:  # noqa: BLE001
            LOG.exception("停止联合测量失败")
        for dev in self.devices.values():
            try:
                dev.disconnect(user=False)
            except Exception:  # noqa: BLE001
                pass
        import sys
        if "instruments.termsession" in sys.modules:          # 网页终端（SSH / 串口）
            try:
                sys.modules["instruments.termsession"].manager.shutdown()
            except Exception:  # noqa: BLE001
                LOG.exception("关闭网页终端失败")
        # DSLogic 驱动库在初始化时启动了热插拔线程，退出前释放
        if "instruments.dslogic" in sys.modules:
            try:
                sys.modules["instruments.dslogic"].DSLogicNative.shutdown()
            except Exception:  # noqa: BLE001
                LOG.exception("释放 DSLogic 驱动失败")

    def _monitor(self):
        while not self._stop.wait(0.5):
            now = time.monotonic()
            for dev in list(self.devices.values()):
                if dev.online:
                    interval = POLL_INTERVAL.get(dev.id, 0.0)
                    if (interval and dev.id not in self._polling and dev.id not in self.busy
                            and now - self._last_poll.get(dev.id, 0.0) >= interval):
                        self._last_poll[dev.id] = now
                        self._spawn(self._bg_poll, dev, self._polling)
                elif (dev.conn.get("autoconnect") and not dev.user_disconnected
                      and dev.state not in ("connecting", "local") and dev.id not in self._connecting
                      and now >= dev.next_retry):
                    self._spawn(self._bg_connect, dev, self._connecting)

    def _spawn(self, fn, dev, flag_set: set):
        flag_set.add(dev.id)

        def run():
            try:
                fn(dev)
            finally:
                flag_set.discard(dev.id)
        threading.Thread(target=run, name=f"{fn.__name__}-{dev.id}", daemon=True).start()

    @staticmethod
    def _bg_connect(dev):
        try:
            dev.connect()
            LOG.info("%s 已连接：%s", dev.id, dev.idn)
        except InstrumentError as exc:
            LOG.debug("%s 自动连接失败：%s", dev.id, exc)

    @staticmethod
    def _bg_poll(dev):
        try:
            dev.poll()
        except InstrumentError as exc:
            LOG.debug("%s 轮询失败：%s", dev.id, exc)
        except Exception:  # noqa: BLE001
            LOG.exception("%s 轮询异常", dev.id)

    # -- 设备 -------------------------------------------------------------
    def get(self, dev_id: str):
        dev = self.devices.get(dev_id)
        if dev is None:
            raise InstrumentError(f"没有设备 {dev_id}", "not_found")
        return dev

    def device_list(self) -> list:
        out = []
        if self.dmm is not None:
            try:
                out.append(self.dmm.status())
            except Exception:  # noqa: BLE001
                LOG.exception("读取万用表状态失败")
        for dev in self.devices.values():
            st = dev.status()
            st["busy"] = self.busy.get(dev.id)
            out.append(st)
        return out

    def configure(self, dev_id: str, conn: dict) -> dict:
        dev = self.get(dev_id)
        if dev_id in self.busy:
            raise InstrumentError(f"设备正被联合测量使用：{self.busy[dev_id]}", "busy")
        if dev_id == "psu" and conn.get("model") not in (None, "") and (
                str(conn["model"]).lower() not in PSU_MODELS or psu_class(conn) is not type(dev)):
            return self._switch_psu_model(dev, conn)
        old = dict(dev.conn)
        new = dev.configure(conn)
        changed = {k: v for k, v in new.items() if old.get(k) != v}
        if changed and any(k != "autoconnect" for k in changed) and dev.state != "offline":
            dev.disconnect(user=False)
        dev.next_retry = 0.0
        dev.fail_count = 0
        self._save_config()
        self.broadcast("device", dev.status())
        return dev.status()

    def _switch_psu_model(self, dev, conn: dict) -> dict:
        """电源换型号：先用新驱动校验设置，成功后再断开旧驱动并替换（同一个 id）。"""
        model = str(conn["model"]).lower()
        if model not in PSU_MODELS:
            raise InstrumentError(f"不支持的电源型号：{conn['model']}", "bad_request")
        prog = getattr(self, "psu_program", None)
        if prog is not None and prog.state()["running"]:
            raise InstrumentError("可编程输出正在运行，请先停止", "busy")
        keep = {k: dev.conn[k] for k in ("type", "serial_path", "autoconnect") if k in dev.conn}
        new = PSU_MODELS[model](dev.id, keep, on_event=self.broadcast)
        new.configure(conn)
        if hasattr(new, "data_dir"):
            new.data_dir = self.data_dir
        if dev.state != "offline":
            dev.disconnect(user=False)
        self.devices[dev.id] = new
        LOG.info("电源型号切换为 %s", new.model)
        self._save_config()
        self.broadcast("device", new.status())
        return new.status()

    def connect(self, dev_id: str) -> dict:
        dev = self.get(dev_id)
        return dev.connect()

    def disconnect(self, dev_id: str) -> dict:
        dev = self.get(dev_id)
        if dev_id in self.busy:
            raise InstrumentError(f"设备正被联合测量使用：{self.busy[dev_id]}", "busy")
        dev.disconnect(user=True)
        return dev.status()

    # -- 配置文件 ---------------------------------------------------------
    def _load_config(self) -> dict:
        try:
            with open(self.config_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            LOG.warning("devices.json 无法读取，使用默认设置")
            return {}

    def _save_config(self):
        if self.lab_sim:
            return
        data = {dev_id: dev.conn for dev_id, dev in self.devices.items()}
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.config_file.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            tmp.replace(self.config_file)
        except OSError:
            LOG.exception("保存 devices.json 失败")

    # -- 事件 -------------------------------------------------------------
    def add_client(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self.clients_lock:
            self.clients.append(q)
        return q

    def remove_client(self, q):
        with self.clients_lock:
            if q in self.clients:
                self.clients.remove(q)

    def broadcast(self, event: str, data):
        if event == "device" and isinstance(data, dict):
            data = dict(data, busy=self.busy.get(data.get("id")))
        with self.clients_lock:
            clients = list(self.clients)
        for q in clients:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass
