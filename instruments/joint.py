"""多仪器联合测量。

任务类型：
    bode     频率响应：信号源输出正弦逐点扫频，示波器同一次采集读输入/输出两个通道，
             用已知频率处的单频 DFT 求幅度比（dB）与相位差（°）。示波器时基与垂直档位自动调整。
    sweep    参数扫描：信号源逐点修改频率/幅度/偏置/占空比，每点读取一组“探针”
             （万用表读数、示波器测量项、逻辑分析仪通道频率/占空比……）。
    monitor  同步记录：不改任何设置，按固定间隔同时读取一组探针，得到时间序列。
    transistor 晶体管 / 二极管直流特性：输出特性曲线族、转移特性、正向特性（见 transistor.py）。

结果实时推送到网页（joint_point 事件），并保存为 data/joint/JOINT_*.csv（附 .json 元数据）。
任务运行期间相关仪器被标记为“占用”，单台仪器页面的修改操作会被拒绝。
"""

from __future__ import annotations

import csv
import json
import logging
import math
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from . import waveform as wf
from .base import InstrumentError
from .sds800x import GRID_X, GRID_Y, TDIV_STEPS, VDIV_STEPS

LOG = logging.getLogger("joint")

FILE_RE = re.compile(r"^JOINT_[a-z]+_\d{8}_\d{6}\.csv$")
MAX_POINTS = 2000

TASK_TITLES = {"bode": "频率响应（波特图）", "sweep": "参数扫描", "monitor": "同步记录",
               "transistor": "晶体管特性"}
# psu_*：用电源（SK120 / GPD-3303S 主通道）作为扫描源；范围取两者的并集，超出当前型号的由驱动拒绝
PSU_PARAMS = {"psu_voltage": ("电源电压", "V", 0.0, 36.0), "psu_current": ("电源限流", "A", 0.0, 6.0)}
PSU_ITEMS = {"vout": ("输出电压", "V"), "iout": ("输出电流", "A"), "power": ("输出功率", "W"),
             "vin": ("输入电压", "V")}
SWEEP_PARAMS = {"freq": ("频率", "Hz"), "amp": ("幅度", "Vpp"), "offset": ("偏置", "V"),
                "duty": ("占空比", "%")}
LOGIC_ITEMS = {"freq": ("频率", "Hz"), "duty": ("占空比", "%"), "period": ("周期", "s"),
               "edges": ("边沿数", "")}


def _f(params: dict, key: str, default, lo=None, hi=None, name=None) -> float:
    v = params.get(key, default)
    try:
        v = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name or key} 必须是数字", "bad_request") from exc
    if not math.isfinite(v) or (lo is not None and v < lo) or (hi is not None and v > hi):
        raise InstrumentError(f"{name or key} 超出范围（{lo} ~ {hi}）", "bad_request")
    return v


def sweep_points(start: float, stop: float, n: int, spacing: str) -> list:
    if n < 1:
        raise InstrumentError("点数至少为 1", "bad_request")
    if n == 1:
        return [start]
    if spacing == "log":
        if start <= 0 or stop <= 0:
            raise InstrumentError("对数扫描的起止值必须大于 0", "bad_request")
        a, b = math.log10(start), math.log10(stop)
        return [10 ** (a + (b - a) * i / (n - 1)) for i in range(n)]
    return [start + (stop - start) * i / (n - 1) for i in range(n)]


def step_at_least(value: float, steps: list) -> float:
    for s in steps:
        if s >= value * 0.999:
            return s
    return steps[-1]


class JointRunner:
    def __init__(self, center, out_dir: Path):
        self.center = center
        self.out_dir = Path(out_dir)
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.task: dict | None = None
        self.last: dict | None = None
        self.last_waveform: dict | None = None

    # -- 状态 -------------------------------------------------------------
    def state(self, with_points: bool = False) -> dict:
        with self.lock:
            t = self.task
            out = {"running": bool(t and t["running"]), "last": self.last}
            if t:
                out.update({k: t[k] for k in ("id", "type", "title", "done", "total", "message",
                                               "started_at", "finished_at", "columns", "file",
                                               "params", "x", "plot", "error", "summary")})
                if with_points:
                    out["points"] = list(t["points"])
            return out

    def _emit(self, event, data):
        try:
            self.center.broadcast(event, data)
        except Exception:  # noqa: BLE001
            LOG.exception("推送联合测量事件失败")

    def _msg(self, text: str):
        with self.lock:
            if self.task:
                self.task["message"] = text
        self._emit("joint_log", {"t": time.time(), "text": text})

    # -- 启停 -------------------------------------------------------------
    def start(self, kind: str, params: dict) -> dict:
        if kind not in TASK_TITLES:
            raise InstrumentError(f"未知任务类型：{kind}", "bad_request")
        params = dict(params or {})
        with self.lock:
            if self.task and self.task["running"]:
                raise InstrumentError("已有联合测量任务在运行", "busy")
            plan = getattr(self, f"_plan_{kind}")(params)
            writes_psu = kind == "transistor" or str(params.get("param", "")).startswith("psu_")
            if "psu" in plan["devices"] and kind in ("sweep", "transistor") and writes_psu:
                psu = self.center.get("psu")
                if psu.online and hasattr(psu, "check_automation"):
                    psu.check_automation()       # GPD-3303S：主通道软件关断时不允许写设定
            ts = datetime.now()
            self.task = {
                "id": ts.strftime("%Y%m%d%H%M%S"),
                "type": kind,
                "title": plan.get("title") or TASK_TITLES[kind],
                "params": params,
                "running": True,
                "done": 0,
                "total": plan["total"],
                "message": "准备中…",
                "started_at": time.time(),
                "finished_at": None,
                "columns": plan["columns"],
                "x": plan["x"],
                "plot": plan.get("plot", {}),
                "points": [],
                "file": f"JOINT_{kind}_{ts.strftime('%Y%m%d_%H%M%S')}.csv",
                "error": None,
                "summary": [],
            }
            for dev in plan["devices"]:
                self.center.busy[dev] = self.task["title"]
            self._stop.clear()
            self.thread = threading.Thread(target=self._run, args=(plan,), name="joint", daemon=True)
            self.thread.start()
        for dev in plan["devices"]:
            self._emit("device", self.center.get(dev).status())
        self._emit("joint_state", self.state())
        return self.state()

    def stop(self, wait: float = 0.0) -> dict:
        self._stop.set()
        t = self.thread
        if wait and t and t.is_alive():
            t.join(wait)
        return self.state()

    def _sleep(self, seconds: float) -> bool:
        """可被“停止”打断的等待；返回 False 表示被停止。"""
        return not self._stop.wait(max(0.0, seconds))

    # -- 设备检查 ---------------------------------------------------------
    def _need(self, dev_id: str):
        if dev_id == "dmm":
            dmm = self.center.dmm
            if dmm is None or dmm.status().get("state") not in ("online", "local"):
                raise InstrumentError("万用表未连接", "offline")
            return dmm
        dev = self.center.get(dev_id)
        if getattr(dev, "local_mode", False) or dev.state == "local":
            raise InstrumentError(f"{dev.title or dev.model}已交还面板操作，请先恢复控制", "local_mode")
        if not dev.online:
            raise InstrumentError(f"{dev.title or dev.model}（{dev.model}）未连接", "offline")
        return dev

    # -- 探针 -------------------------------------------------------------
    def _parse_probes(self, raw) -> list:
        probes = []
        for p in raw or []:
            t = p.get("type")
            if t == "dmm":
                probes.append({"type": "dmm", "key": "dmm", "label": "万用表", "unit": "",
                               "count": int(_f(p, "count", 3, 1, 100, "万用表平均次数"))})
            elif t == "scope":
                ch = int(_f(p, "ch", 1, 1, 4, "示波器通道"))
                item = str(p.get("item", "pkpk"))
                if item not in wf.MEASURE_META:
                    raise InstrumentError(f"示波器测量项无效：{item}", "bad_request")
                mode = "hw" if p.get("mode") == "hw" else "soft"
                meta = wf.MEASURE_META[item]
                probes.append({"type": "scope", "ch": ch, "item": item, "mode": mode,
                               "key": f"c{ch}_{item}{'_hw' if mode == 'hw' else ''}",
                               "label": f"C{ch} {meta['label']}{'（仪器）' if mode == 'hw' else ''}",
                               "unit": meta["unit"]})
            elif t == "psu":
                item = str(p.get("item", "iout"))
                if item not in PSU_ITEMS:
                    raise InstrumentError(f"电源测量项无效：{item}", "bad_request")
                label, unit = PSU_ITEMS[item]
                probes.append({"type": "psu", "item": item, "key": f"psu_{item}",
                               "label": f"电源 {label}", "unit": unit})
            elif t == "logic":
                ch = int(_f(p, "ch", 0, 0, 31, "逻辑通道"))
                item = str(p.get("item", "freq"))
                if item not in LOGIC_ITEMS:
                    raise InstrumentError(f"逻辑测量项无效：{item}", "bad_request")
                label, unit = LOGIC_ITEMS[item]
                probes.append({"type": "logic", "ch": ch, "item": item, "key": f"d{ch}_{item}",
                               "label": f"D{ch} {label}", "unit": unit})
            else:
                raise InstrumentError(f"未知探针类型：{t}", "bad_request")
        keys = [p["key"] for p in probes]
        if len(set(keys)) != len(keys):
            raise InstrumentError("探针重复", "bad_request")
        return probes

    @staticmethod
    def _probe_devices(probes) -> set:
        return {p["type"] for p in probes}

    def _read_probes(self, probes: list, point: dict):
        scope_soft = [p for p in probes if p["type"] == "scope" and p["mode"] == "soft"]
        if scope_soft:
            chs = sorted({p["ch"] for p in scope_soft})
            wave = self._need("scope").fetch_waveforms(chs, 4000)
            self.last_waveform = wave
            for p in scope_soft:
                entry = wave["channels"].get(str(p["ch"]))
                point[p["key"]] = entry["measure"].get(p["item"]) if entry else None
        for p in probes:
            if p["type"] == "scope" and p["mode"] == "hw":
                point[p["key"]] = self._need("scope").measure_hw(p["ch"], p["item"])
            elif p["type"] == "dmm":
                r = self._need("dmm").measure(count=p["count"], timeout=10.0)
                point[p["key"]] = r.get("value")
                p["unit"] = r.get("unit") or p["unit"]
                point["dmm_unit"] = r.get("unit")
            elif p["type"] == "logic":
                r = self._need("logic").measure_channel(p["ch"], capture_first=True)
                point[p["key"]] = r.get(p["item"])
            elif p["type"] == "psu":
                st = psu_status if (psu_status := point.get("_psu")) else self._need("psu").read_status()
                point["_psu"] = st
                point[p["key"]] = st.get(p["item"])
        point.pop("_psu", None)

    def _probe_columns(self, probes) -> list:
        return [{"key": p["key"], "label": p["label"], "unit": p["unit"]} for p in probes]

    # -- 任务规划 ---------------------------------------------------------
    def _plan_bode(self, p: dict) -> dict:
        start = _f(p, "start", 100.0, 1e-3, 25e6, "起始频率")
        stop = _f(p, "stop", 100e3, 1e-3, 25e6, "终止频率")
        n = int(_f(p, "points", 30, 2, MAX_POINTS, "点数"))
        spacing = "lin" if p.get("spacing") == "lin" else "log"
        amp = _f(p, "amplitude", 1.0, 0.002, 20.0, "幅度")
        offset = _f(p, "offset", 0.0, -10.0, 10.0, "偏置")
        awg_ch = int(_f(p, "awg_ch", 1, 1, 2, "信号源通道"))
        in_ch = int(_f(p, "in_ch", 1, 1, 4, "输入通道"))
        out_ch = int(_f(p, "out_ch", 2, 1, 4, "输出通道"))
        if in_ch == out_ch:
            raise InstrumentError("输入与输出通道不能相同", "bad_request")
        settle = _f(p, "settle", 0.15, 0.0, 30.0, "稳定时间")
        cycles = _f(p, "cycles", 4, 1, 50, "显示周期数")
        p.update(start=start, stop=stop, points=n, spacing=spacing, amplitude=amp, offset=offset,
                 awg_ch=awg_ch, in_ch=in_ch, out_ch=out_ch, settle=settle, cycles=cycles,
                 auto_vscale=bool(p.get("auto_vscale", True)),
                 output_off=bool(p.get("output_off", True)), dmm=bool(p.get("dmm", False)))
        self._need("awg")
        self._need("scope")
        devices = ["awg", "scope"]
        columns = [{"key": "freq", "label": "频率", "unit": "Hz"},
                   {"key": "vin", "label": f"输入 C{in_ch} Vpp", "unit": "V"},
                   {"key": "vout", "label": f"输出 C{out_ch} Vpp", "unit": "V"},
                   {"key": "gain", "label": "增益", "unit": "dB"},
                   {"key": "phase", "label": "相位", "unit": "°"}]
        if p["dmm"]:
            self._need("dmm")
            columns.append({"key": "dmm", "label": "万用表", "unit": ""})
        return {"total": n, "columns": columns, "devices": devices, "x": "freq",
                "plot": {"xlog": spacing == "log", "y": ["gain"], "y2": ["phase"]},
                "freqs": sweep_points(start, stop, n, spacing)}

    def _plan_sweep(self, p: dict) -> dict:
        param = p.get("param", "freq")
        if param in PSU_PARAMS:
            return self._plan_psu_sweep(p, param)
        if param not in SWEEP_PARAMS:
            raise InstrumentError("扫描参数无效", "bad_request")
        lo = {"freq": 1e-3, "amp": 0.002, "offset": -10, "duty": 20}[param]
        hi = {"freq": 25e6, "amp": 20, "offset": 10, "duty": 80}[param]
        label, unit = SWEEP_PARAMS[param]
        start = _f(p, "start", lo if param != "freq" else 100.0, lo, hi, f"起始{label}")
        stop = _f(p, "stop", hi if param != "freq" else 10e3, lo, hi, f"终止{label}")
        n = int(_f(p, "points", 20, 1, MAX_POINTS, "点数"))
        spacing = "log" if p.get("spacing") == "log" else "lin"
        awg_ch = int(_f(p, "awg_ch", 1, 1, 2, "信号源通道"))
        settle = _f(p, "settle", 0.3, 0.0, 60.0, "稳定时间")
        probes = self._parse_probes(p.get("probes"))
        if not probes:
            raise InstrumentError("请至少添加一个测量探针", "bad_request")
        p.update(param=param, start=start, stop=stop, points=n, spacing=spacing, awg_ch=awg_ch,
                 settle=settle, enable_output=bool(p.get("enable_output", True)),
                 output_off=bool(p.get("output_off", False)))
        self._need("awg")
        devices = ["awg"]
        for t in self._probe_devices(probes):
            self._need(t)
            if t != "dmm":
                devices.append(t)
        columns = [{"key": "x", "label": f"CH{awg_ch} {label}", "unit": unit}] + self._probe_columns(probes)
        return {"total": n, "columns": columns, "devices": sorted(set(devices)), "x": "x",
                "plot": {"xlog": spacing == "log", "y": [pr["key"] for pr in probes]},
                "values": sweep_points(start, stop, n, spacing), "probes": probes,
                "title": f"参数扫描：CH{awg_ch} {label}"}

    def _plan_psu_sweep(self, p: dict, param: str) -> dict:
        label, unit, lo, hi = PSU_PARAMS[param]
        start = _f(p, "start", 1.0 if param == "psu_voltage" else 0.1, lo, hi, f"起始{label}")
        stop = _f(p, "stop", 12.0 if param == "psu_voltage" else 1.0, lo, hi, f"终止{label}")
        n = int(_f(p, "points", 20, 1, MAX_POINTS, "点数"))
        spacing = "log" if p.get("spacing") == "log" and start > 0 else "lin"
        settle = _f(p, "settle", 0.5, 0.0, 60.0, "稳定时间")
        probes = self._parse_probes(p.get("probes"))
        if not probes:
            raise InstrumentError("请至少添加一个测量探针", "bad_request")
        p.update(param=param, start=start, stop=stop, points=n, spacing=spacing, settle=settle,
                 enable_output=bool(p.get("enable_output", True)), output_off=bool(p.get("output_off", False)))
        self._need("psu")
        devices = ["psu"]
        for t in self._probe_devices(probes):
            self._need(t)
            if t != "dmm":
                devices.append(t)
        columns = [{"key": "x", "label": label, "unit": unit}] + self._probe_columns(probes)
        return {"total": n, "columns": columns, "devices": sorted(set(devices)), "x": "x",
                "plot": {"xlog": spacing == "log", "y": [pr["key"] for pr in probes]},
                "values": sweep_points(start, stop, n, spacing), "probes": probes,
                "title": f"参数扫描：{label}"}

    def _plan_monitor(self, p: dict) -> dict:
        interval = _f(p, "interval", 1.0, 0.1, 3600.0, "间隔")
        count = int(_f(p, "count", 60, 1, 100000, "次数"))
        probes = self._parse_probes(p.get("probes"))
        if not probes:
            raise InstrumentError("请至少添加一个测量探针", "bad_request")
        p.update(interval=interval, count=count)
        devices = []
        for t in self._probe_devices(probes):
            self._need(t)
            if t != "dmm":
                devices.append(t)
        columns = [{"key": "t", "label": "时间", "unit": "s"}] + self._probe_columns(probes)
        return {"total": count, "columns": columns, "devices": sorted(set(devices)), "x": "t",
                "plot": {"xlog": False, "y": [pr["key"] for pr in probes]}, "probes": probes}

    def _plan_transistor(self, p: dict) -> dict:
        from . import transistor as tr
        c = tr.parse(p)
        devs = tr.devices_for(c)
        for d in devs:
            self._need(d)
        cols, x, plot, title = tr.columns_for(c)
        total = len(c["sweep"]) * len(c["steps"]) if c["test"] == "output" else len(c["sweep"])
        if total > MAX_POINTS:
            raise InstrumentError(f"总点数 {total} 超过上限 {MAX_POINTS}", "bad_request")
        return {"total": total, "columns": cols, "devices": [d for d in devs if d != "dmm"], "x": x,
                "plot": plot, "title": title, "cfg": c, "all_devices": devs}

    def _is_sim(self, dev_id: str) -> bool:
        if dev_id == "dmm":
            return bool(self.center.dmm and self.center.dmm.status().get("sim"))
        return self.center.get(dev_id).conn.get("type") == "sim"

    def _exec_transistor(self, p: dict, plan: dict):
        from . import transistor as tr
        from .bench import BENCH
        c = plan["cfg"]
        sim = all(self._is_sim(d) for d in plan["all_devices"])
        if sim:                       # 全部是模拟器：接上虚拟晶体管夹具
            BENCH.fixture = tr.Fixture(c)
        try:
            tr.run(self, c)
        finally:
            if sim:
                BENCH.fixture = None

    # -- 执行 -------------------------------------------------------------
    def _run(self, plan: dict):
        t = self.task
        kind = t["type"]
        status = "完成"
        try:
            getattr(self, f"_exec_{kind}")(t["params"], plan)
            if self._stop.is_set():
                status = "已停止"
        except InstrumentError as exc:
            status = "失败"
            t["error"] = str(exc)
            LOG.warning("联合测量失败：%s", exc)
        except Exception as exc:  # noqa: BLE001
            status = "失败"
            t["error"] = f"内部错误：{exc}"
            LOG.exception("联合测量异常")
        finally:
            try:
                self._restore(kind, t["params"])
            except Exception:  # noqa: BLE001
                LOG.exception("恢复仪器设置失败")
            saved = self._save()
            with self.lock:
                t["running"] = False
                t["finished_at"] = time.time()
                t["message"] = f"{status}：{t['done']}/{t['total']} 点" + (
                    f"，{t['error']}" if t["error"] else "") + ("" if saved else "（保存失败）")
                self.last = {"title": t["title"], "message": t["message"], "file": t["file"] if saved else None,
                             "finished_at": t["finished_at"]}
                for dev in [d for d, v in self.center.busy.items() if v == t["title"]]:
                    self.center.busy.pop(dev, None)
            for dev_id in ("scope", "awg", "logic", "psu"):
                try:
                    self._emit("device", self.center.get(dev_id).status())
                except InstrumentError:
                    pass
            self._emit("joint_state", self.state())

    def _add_point(self, point: dict):
        with self.lock:
            self.task["points"].append(point)
            self.task["done"] = len(self.task["points"])
            idx = self.task["done"] - 1
        self._emit("joint_point", {"index": idx, "point": point, "done": self.task["done"],
                                   "total": self.task["total"]})

    def _restore(self, kind: str, p: dict):
        if kind == "bode":
            scope = self.center.get("scope")
            if scope.online:
                scope.send([":TRIGger:MODE AUTO", ":TRIGger:RUN"])
        if kind == "sweep" and p.get("param") in PSU_PARAMS:
            if p.get("output_off"):
                psu = self.center.get("psu")
                if psu.online:
                    psu.set_output(False)
            return
        if kind in ("bode", "sweep") and p.get("output_off"):
            awg = self.center.get("awg")
            if awg.online:
                awg.set_channel(int(p.get("awg_ch", 1)), {"output": False})

    # bode ---------------------------------------------------------------
    def _exec_bode(self, p: dict, plan: dict):
        awg = self._need("awg")
        scope = self._need("scope")
        ch, cin, cout = p["awg_ch"], p["in_ch"], p["out_ch"]
        self._msg("设置信号源与示波器…")
        awg.set_channel(ch, {"func": "SIN", "freq": plan["freqs"][0], "amp": p["amplitude"],
                             "offset": p["offset"], "output": True})
        vguess = step_at_least(p["amplitude"] / 6.0, VDIV_STEPS)
        cmds = [f":CHANnel{cin}:SWITch ON", f":CHANnel{cout}:SWITch ON",
                ":TRIGger:TYPE EDGE", f":TRIGger:EDGE:SOURce C{cin}", ":TRIGger:EDGE:SLOPe RISing",
                f":TRIGger:EDGE:LEVel {p['offset']:.4E}", ":ACQuire:TYPE NORMal"]
        if p["auto_vscale"]:
            for c in (cin, cout):
                cmds += [f":CHANnel{c}:SCALe {vguess:.4E}", f":CHANnel{c}:OFFSet {-p['offset']:.4E}"]
        scope.send(cmds)
        vdiv = {cin: vguess, cout: vguess}
        for i, f in enumerate(plan["freqs"]):
            if self._stop.is_set():
                return
            self._msg(f"第 {i + 1}/{len(plan['freqs'])} 点：{f:.6g} Hz")
            awg.set_freq_fast(ch, f)
            tdiv = step_at_least(p["cycles"] / f / GRID_X, TDIV_STEPS)
            scope.send([f":TIMebase:SCALe {tdiv:.4E}"])
            if not self._sleep(p["settle"]):
                return
            point = None
            for _attempt in range(4):
                wave = scope.single_fetch([cin, cout], 4000)
                self.last_waveform = _display_wave(wave)
                a, b = wave["channels"].get(str(cin)), wave["channels"].get(str(cout))
                if not a or not b:
                    raise InstrumentError("示波器没有返回输入/输出通道的波形", "bad_reply")
                if not p["auto_vscale"]:
                    break
                changed = False
                for c, entry in ((cin, a), (cout, b)):
                    new = _better_vdiv(entry, vdiv[c], p["offset"])
                    if new:
                        vdiv[c] = new
                        changed = True
                        scope.send([f":CHANnel{c}:SCALe {new:.4E}"])
                if not changed:
                    break
                if not self._sleep(0.05):
                    return
            ta = wf.tone(a["values"], a["dt"], f, a["t0"])
            tb = wf.tone(b["values"], b["dt"], f, b["t0"])
            if not ta or not tb or ta["amp"] <= 0:
                point = {"freq": f, "vin": None, "vout": None, "gain": None, "phase": None}
            else:
                gain = 20 * math.log10(tb["amp"] / ta["amp"]) if tb["amp"] > 0 else None
                point = {"freq": f, "vin": ta["vpp"], "vout": tb["vpp"], "gain": gain,
                         "phase": wf.wrap_phase(tb["phase"] - ta["phase"])}
            if wave.get("forced"):
                point["note"] = "强制触发"
            if p["dmm"]:
                r = self._need("dmm").measure(count=3, timeout=10.0)
                point["dmm"] = r.get("value")
            self._add_point(point)

    # sweep --------------------------------------------------------------
    def _exec_sweep(self, p: dict, plan: dict):
        if p["param"] in PSU_PARAMS:
            psu = self._need("psu")
            if p["enable_output"]:
                psu.set_output(True)
            setter = psu.set_voltage if p["param"] == "psu_voltage" else psu.set_current
            for i, x in enumerate(plan["values"]):
                if self._stop.is_set():
                    return
                self._msg(f"第 {i + 1}/{len(plan['values'])} 点：{PSU_PARAMS[p['param']][0]} = {x:.6g}")
                setter(x)
                if not self._sleep(p["settle"]):
                    return
                point = {"x": x}
                self._read_probes(plan["probes"], point)
                self._add_point(point)
            return
        awg = self._need("awg")
        ch = p["awg_ch"]
        if p["enable_output"]:
            awg.set_channel(ch, {"output": True})
        for i, x in enumerate(plan["values"]):
            if self._stop.is_set():
                return
            self._msg(f"第 {i + 1}/{len(plan['values'])} 点：{SWEEP_PARAMS[p['param']][0]} = {x:.6g}")
            awg.set_param_fast(ch, p["param"], x)
            if not self._sleep(p["settle"]):
                return
            point = {"x": x}
            self._read_probes(plan["probes"], point)
            self._add_point(point)

    # monitor ------------------------------------------------------------
    def _exec_monitor(self, p: dict, plan: dict):
        t0 = time.monotonic()
        for i in range(p["count"]):
            if self._stop.is_set():
                return
            target = t0 + i * p["interval"]
            if not self._sleep(target - time.monotonic()):
                return
            self._msg(f"第 {i + 1}/{p['count']} 次采样")
            point = {"t": round(time.monotonic() - t0, 3), "time": time.time()}
            self._read_probes(plan["probes"], point)
            self._add_point(point)

    # -- 保存 -------------------------------------------------------------
    def _save(self) -> bool:
        t = self.task
        if not t or not t["points"]:
            return False
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            path = self.out_dir / t["file"]
            cols = t["columns"]
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow([f"{c['label']} ({c['unit']})" if c["unit"] else c["label"] for c in cols] + ["备注"])
                for pt in t["points"]:
                    w.writerow([_csv_num(pt.get(c["key"])) for c in cols] + [pt.get("note", "")])
            meta = {k: t[k] for k in ("id", "type", "title", "params", "columns", "x", "plot",
                                      "started_at", "done", "total", "error", "summary")}
            meta["finished_at"] = time.time()
            meta["points"] = t["points"]
            with open(path.with_suffix(".json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, default=str)
            return True
        except OSError:
            LOG.exception("保存联合测量结果失败")
            return False

    def files(self) -> list:
        out = []
        if not self.out_dir.exists():
            return out
        for path in sorted(self.out_dir.glob("JOINT_*.csv"), reverse=True):
            if not FILE_RE.match(path.name):
                continue
            info = {"name": path.name, "size": path.stat().st_size, "mtime": path.stat().st_mtime}
            try:
                with open(path.with_suffix(".json"), encoding="utf-8") as f:
                    meta = json.load(f)
                info.update(title=meta.get("title"), type=meta.get("type"), points=meta.get("done"))
            except (OSError, ValueError):
                pass
            out.append(info)
        return out[:200]

    def file_path(self, name: str) -> Path:
        if not FILE_RE.match(name or ""):
            raise InstrumentError("文件名无效", "bad_request")
        path = self.out_dir / name
        if not path.exists():
            raise InstrumentError("文件不存在", "not_found")
        return path

    def file_data(self, name: str) -> dict:
        path = self.file_path(name)
        try:
            with open(path.with_suffix(".json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as exc:
            raise InstrumentError("缺少结果元数据，只能下载 CSV", "not_found") from exc


def _csv_num(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.9g}"
    return v


def _display_wave(wave: dict) -> dict:
    """把联合测量采到的原始波形转成示波器页能显示的格式（抽点、四舍五入）。"""
    out = dict(wave)
    chans = {}
    for k, c in wave["channels"].items():
        vals = c["values"]
        step = max(1, len(vals) // 2000)
        chans[k] = dict(c, values=[round(v, 6) for v in vals[::step]], dt=c["dt"] * step,
                        n=len(vals[::step]), measure=wf.measure(vals, c["dt"], 0.4 * c["vdiv"]))
    out["channels"] = chans
    return out


def _better_vdiv(entry: dict, cur: float, offset: float) -> float | None:
    """根据信号峰峰值选择垂直档位：削顶时放大档位，太小时缩小档位。"""
    vals = entry["values"]
    if not vals:
        return None
    vdiv = entry.get("vdiv") or cur
    off = entry.get("voffset", -offset)
    hi = max(vals) + off
    lo = min(vals) + off
    pp = max(vals) - min(vals)
    limit = (GRID_Y / 2 - 0.05) * vdiv
    if hi >= limit or lo <= -limit:          # 削顶
        target = step_at_least(max(pp, vdiv * GRID_Y) / 6.0 * 1.6, VDIV_STEPS)
        return target if target > vdiv else None
    if pp < 2.0 * vdiv and vdiv > VDIV_STEPS[0]:   # 不足 2 格：放大显示，提升分辨率
        target = step_at_least(pp / 6.0, VDIV_STEPS)
        return target if target < vdiv * 0.99 else None
    return None
