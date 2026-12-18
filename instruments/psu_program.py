"""电源可编程输出（软件定序）。

SK120 / GPD-3303S 本身只有固定设定值和存储组，没有序列输出功能。这里由软件按时间表把设定电压 / 限流
逐点写入电源，实现：

    steps   步进列表：每步电压、限流、持续时间，可选“渐变到本步”
    ramp    斜坡：从起始电压在给定时间内线性变到终止电压
    stair   阶梯：从起始电压按步长逐级变化，每级停留给定时间
    wave    波形：正弦 / 三角 / 方波 / 锯齿，给定中心电压、幅度、周期、总时长

公共参数：interval（写入间隔，≥ 0.1 s）、repeat（循环次数，0 表示一直循环）、
output_on（开始时打开输出）、end_action（结束后 hold 保持 / off 关闭输出）、
abort_on_protect（电源进入保护时立即停止）。

运行期间电源被标记为“占用”，页面上的手动修改会被拒绝（关闭输出始终允许）。
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from pathlib import Path

from .base import InstrumentError

LOG = logging.getLogger("psu_program")

MIN_INTERVAL = 0.1           # 串口 Modbus 每次写入约 10–20 ms，留足余量
MAX_POINTS = 20000           # 单次循环的最大点数
MAX_DURATION = 7 * 24 * 3600
KINDS = {"steps": "步进列表", "ramp": "斜坡", "stair": "阶梯", "wave": "波形"}
SHAPES = {"sine": "正弦", "triangle": "三角", "square": "方波", "saw": "锯齿"}
NAME_RE = re.compile(r"^[\w一-鿿\-]{1,40}$")
BUSY_TEXT = "可编程输出"


def _f(d: dict, key: str, name: str, lo: float, hi: float, default=None) -> float:
    v = d.get(key, default)
    if v is None or v == "":
        raise InstrumentError(f"请填写{name}", "bad_request")
    try:
        v = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name}必须是数字", "bad_request") from exc
    if not math.isfinite(v) or v < lo or v > hi:
        raise InstrumentError(f"{name}超出范围（{lo:g} ~ {hi:g}）", "bad_request")
    return v


def _limits(psu) -> tuple:
    """当前电源型号的电压 / 电流上限（SK120 36 V / 6 A，GPD-3303S 32 V / 3.2 A）。"""
    from . import sk120
    return getattr(psu, "v_max", sk120.V_MAX), getattr(psu, "i_max", sk120.I_MAX)


def expand(program: dict, v_max: float, i_max: float) -> dict:
    """把程序展开成时间点列表。返回 {points: [[t, v, i或None], ...], duration, kind}。

    i 为 None 表示这一点不改限流。时间 t 从 0 开始（秒），点按时间排序。
    """
    if not isinstance(program, dict):
        raise InstrumentError("程序格式无效", "bad_request")
    kind = program.get("kind")
    if kind not in KINDS:
        raise InstrumentError("请选择程序类型（步进列表 / 斜坡 / 阶梯 / 波形）", "bad_request")
    dt = _f(program, "interval", "写入间隔", MIN_INTERVAL, 60.0, 0.2)
    pts: list = []

    def add(t, v, i=None):
        if len(pts) >= MAX_POINTS:
            raise InstrumentError(f"程序点数超过 {MAX_POINTS}，请增大写入间隔或缩短时长", "bad_request")
        pts.append([round(t, 6), round(v, 3), None if i is None else round(i, 4)])

    if kind == "steps":
        steps = program.get("steps") or []
        if not isinstance(steps, list) or not steps:
            raise InstrumentError("步进列表为空", "bad_request")
        if len(steps) > 1000:
            raise InstrumentError("步进最多 1000 步", "bad_request")
        t = 0.0
        prev_v = None
        for k, st in enumerate(steps, 1):
            v = _f(st, "v", f"第 {k} 步电压", 0.0, v_max)
            i = None if st.get("i") in (None, "") else _f(st, "i", f"第 {k} 步限流", 0.0, i_max)
            dur = _f(st, "duration", f"第 {k} 步时长", MIN_INTERVAL, MAX_DURATION)
            if st.get("ramp") and prev_v is not None and dur > dt:
                n = max(1, int(dur / dt))
                for j in range(n):
                    add(t + j * dur / n, prev_v + (v - prev_v) * (j + 1) / n, i if j == 0 else None)
            else:
                add(t, v, i)
            t += dur
            prev_v = v
        duration = t
    elif kind == "ramp":
        v0 = _f(program, "v_start", "起始电压", 0.0, v_max)
        v1 = _f(program, "v_end", "终止电压", 0.0, v_max)
        dur = _f(program, "duration", "斜坡时长", MIN_INTERVAL, MAX_DURATION)
        i = None if program.get("i") in (None, "") else _f(program, "i", "限流", 0.0, i_max)
        n = max(1, int(round(dur / dt)))
        for j in range(n + 1):
            add(dur * j / n, v0 + (v1 - v0) * j / n, i if j == 0 else None)
        hold = _f(program, "hold", "终点停留", 0.0, MAX_DURATION, 0.0)
        duration = dur + hold if hold else dur + dt
    elif kind == "stair":
        v0 = _f(program, "v_start", "起始电压", 0.0, v_max)
        v1 = _f(program, "v_end", "终止电压", 0.0, v_max)
        step = abs(_f(program, "v_step", "步长", 0.001, v_max))
        dwell = _f(program, "dwell", "每级停留", MIN_INTERVAL, MAX_DURATION)
        i = None if program.get("i") in (None, "") else _f(program, "i", "限流", 0.0, i_max)
        n = int(math.floor(abs(v1 - v0) / step + 1e-9))
        sign = 1 if v1 >= v0 else -1
        levels = [v0 + sign * step * k for k in range(n + 1)]
        if abs(levels[-1] - v1) > 1e-9:
            levels.append(v1)
        if program.get("both_ways"):
            levels = levels + levels[-2::-1]
        for k, v in enumerate(levels):
            add(k * dwell, v, i if k == 0 else None)
        duration = len(levels) * dwell
    else:  # wave
        shape = program.get("shape", "sine")
        if shape not in SHAPES:
            raise InstrumentError("波形只能是正弦 / 三角 / 方波 / 锯齿", "bad_request")
        center = _f(program, "center", "中心电压", 0.0, v_max)
        amp = _f(program, "amplitude", "幅度（峰值）", 0.0, v_max)
        if center - amp < -1e-9 or center + amp > v_max + 1e-9:
            raise InstrumentError(f"中心 ± 幅度超出 0 ~ {v_max:g} V", "bad_request")
        period = _f(program, "period", "周期", 2 * dt, 3600.0)
        if period < 4 * dt:
            raise InstrumentError(f"周期太短：至少为写入间隔的 4 倍（{4 * dt:g} s）", "bad_request")
        dur = _f(program, "duration", "总时长", period / 4, MAX_DURATION, period)
        i = None if program.get("i") in (None, "") else _f(program, "i", "限流", 0.0, i_max)
        n = int(round(dur / dt))
        for j in range(n):
            t = j * dt
            x = (t / period) % 1.0
            if shape == "sine":
                y = math.sin(2 * math.pi * x)
            elif shape == "triangle":
                y = 4 * x - 1 if x < 0.5 else 3 - 4 * x
            elif shape == "square":
                y = 1.0 if x < 0.5 else -1.0
            else:
                y = 2 * x - 1
            add(t, min(v_max, max(0.0, center + amp * y)), i if j == 0 else None)
        duration = n * dt
    if duration > MAX_DURATION:
        raise InstrumentError("程序总时长太长", "bad_request")
    return {"kind": kind, "points": pts, "duration": round(duration, 6), "interval": dt}


class ProgramRunner:
    """在后台线程里按时间表写入电源设定值。"""

    def __init__(self, center, data_dir: Path):
        self.center = center
        self.dir = Path(data_dir) / "psu_programs"
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.st = {"running": False, "message": "未运行", "name": "", "kind": "", "loop": 0, "loops": 0,
                   "index": 0, "points": 0, "elapsed": 0.0, "duration": 0.0, "v_set": None, "i_set": None,
                   "started_at": None, "finished_at": None}
        self.plan: dict | None = None
        self.actual: list = []          # [[t_rel, v_set, vout, iout], ...]，供页面叠加计划与实际

    # -- 状态 -------------------------------------------------------------
    def state(self, with_plan: bool = False) -> dict:
        with self.lock:
            out = dict(self.st)
            if with_plan and self.plan:
                out["plan"] = self.plan
                out["actual"] = list(self.actual[-5000:])
            return out

    def _set(self, **kw):
        with self.lock:
            self.st.update(kw)
        self.center.broadcast("psu_program", self.state())

    # -- 启停 -------------------------------------------------------------
    def start(self, program: dict, name: str = "") -> dict:
        psu = self.center.get("psu")
        if getattr(psu, "local_mode", False) or psu.state == "local":
            raise InstrumentError("电源已交还面板操作，请先点击「恢复控制」", "local_mode")
        if not psu.online:
            raise InstrumentError("电源未连接", "offline")
        with self.lock:
            if self.st["running"]:
                raise InstrumentError("已有程序在运行", "busy")
        if "psu" in self.center.busy:
            raise InstrumentError(f"电源正被占用（{self.center.busy['psu']}）", "busy")
        if hasattr(psu, "check_automation"):
            psu.check_automation()               # GPD-3303S：主通道软件关断时不允许运行
        plan = expand(program, *_limits(psu))
        repeat = int(_f(program, "repeat", "循环次数", 0, 100000, 1))
        opts = {"repeat": repeat, "output_on": bool(program.get("output_on", True)),
                "end_action": "off" if program.get("end_action") == "off" else "hold",
                "abort_on_protect": bool(program.get("abort_on_protect", True))}
        self._stop.clear()
        self.plan = {**plan, **opts, "name": name or KINDS[plan["kind"]]}
        self.actual = []
        self.center.busy["psu"] = BUSY_TEXT
        self.center.broadcast("device", psu.status() | {"busy": BUSY_TEXT})
        self._set(running=True, message="准备中…", name=self.plan["name"], kind=plan["kind"], loop=0,
                  loops=repeat, index=0, points=len(plan["points"]), elapsed=0.0,
                  duration=plan["duration"], started_at=time.time(), finished_at=None)
        self.thread = threading.Thread(target=self._run, name="psu-program", daemon=True)
        self.thread.start()
        return self.state()

    def stop(self, output_off: bool | None = None, wait: float = 3.0) -> dict:
        self._stop.set()
        t = self.thread
        if t and t.is_alive():
            t.join(wait)
        if output_off:
            try:
                self.center.get("psu").set_output(False)
            except InstrumentError:
                pass
        return self.state()

    # -- 执行 -------------------------------------------------------------
    def _wait_until(self, target: float, psu, plan) -> bool:
        """分小段等待到 target（monotonic）；期间每 0.5 s 读一次电源状态并检查保护。

        运行期间电源处于“占用”状态，调试中心的后台轮询会跳过它，所以这里自己读。
        返回 False 表示被要求停止。
        """
        while True:
            now = time.monotonic()
            if now - self._last_read >= 0.5:
                self._last_read = now
                try:
                    st = psu.read_status()
                except InstrumentError:
                    st = psu.last or {}
                if plan["abort_on_protect"] and st.get("protect"):
                    raise InstrumentError(f"电源进入保护（{st.get('protect_text', st.get('protect'))}），已停止程序",
                                          "protect")
            remain = target - time.monotonic()
            if remain <= 0:
                return True
            if self._stop.wait(min(remain, 0.1)):
                return False

    def _run(self):
        psu = self.center.get("psu")
        plan = self.plan
        pts = plan["points"]
        result = "完成"
        last_emit = 0.0
        self._last_read = 0.0
        try:
            # 先写入第一点再打开输出，避免以旧设定值上电
            if pts:
                psu.write_setpoints(pts[0][1], pts[0][2])
            if plan["output_on"]:
                psu.set_output(True)
            loop = 0
            t_prog = time.monotonic()
            while not self._stop.is_set():
                loop += 1
                t0 = time.monotonic()
                for idx, (t, v, i) in enumerate(pts):
                    if not self._wait_until(t0 + t, psu, plan):
                        break
                    psu.write_setpoints(v, i)
                    last = psu.last or {}
                    now = time.monotonic()
                    with self.lock:
                        self.actual.append([round(now - t_prog, 3), v, last.get("vout"), last.get("iout")])
                        if len(self.actual) > 20000:
                            del self.actual[:5000]
                    if now - last_emit > 0.2:
                        last_emit = now
                        self._set(loop=loop, index=idx + 1, elapsed=round(now - t_prog, 2), v_set=v,
                                  i_set=i if i is not None else self.st.get("i_set"),
                                  message=f"运行中：第 {loop}{'/' + str(plan['repeat']) if plan['repeat'] else ''} 轮，"
                                          f"第 {idx + 1}/{len(pts)} 点，设定 {v:.3f} V")
                if self._stop.is_set():
                    result = "已停止"
                    break
                # 等完最后一段的持续时间
                if not self._wait_until(t0 + plan["duration"], psu, plan):
                    result = "已停止"
                    break
                if plan["repeat"] and loop >= plan["repeat"]:
                    break
            if plan["end_action"] == "off":
                psu.set_output(False)
        except InstrumentError as exc:
            result = f"失败：{exc}"
            LOG.warning("可编程输出中止：%s", exc)
            if getattr(exc, "code", "") == "protect" or plan["end_action"] == "off":
                try:
                    psu.set_output(False)
                except InstrumentError:
                    pass
        except Exception as exc:  # noqa: BLE001
            result = f"内部错误：{exc}"
            LOG.exception("可编程输出异常")
        finally:
            if self.center.busy.get("psu") == BUSY_TEXT:
                self.center.busy.pop("psu", None)
            try:
                self.center.broadcast("device", psu.status())
            except Exception:  # noqa: BLE001
                pass
            self._set(running=False, finished_at=time.time(), message=result)

    # -- 保存的程序 -------------------------------------------------------
    def _path(self, name: str) -> Path:
        if not NAME_RE.match(name or ""):
            raise InstrumentError("名称只能包含中文、字母、数字、- 和 _，最长 40 个字符", "bad_request")
        return self.dir / f"{name}.json"

    def save(self, name: str, program: dict) -> dict:
        expand(program, *_limits(self.center.get("psu")))        # 先校验
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(name)
        p.write_text(json.dumps(program, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"name": name}

    def load(self, name: str) -> dict:
        p = self._path(name)
        if not p.exists():
            raise InstrumentError("没有这个程序", "not_found")
        return json.loads(p.read_text(encoding="utf-8"))

    def delete(self, name: str):
        p = self._path(name)
        if p.exists():
            p.unlink()

    def list(self) -> list:
        if not self.dir.exists():
            return []
        return [{"name": p.stem, "mtime": p.stat().st_mtime} for p in sorted(self.dir.glob("*.json"))]
