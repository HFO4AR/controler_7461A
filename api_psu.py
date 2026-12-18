"""电源 HTTP 接口（XY-SK120 / 固纬 GPD-3303S，按连接设置里的型号）。"""

from __future__ import annotations

from flask import Blueprint, request

from api_center import body, center, err, ok
from instruments import psu_program, sk120
from instruments.gpd3303s import TRACK_TEXT
from instruments.base import InstrumentError

bp = Blueprint("psu", __name__)


def psu():
    return center().get("psu")


def _limits(dev=None) -> dict:
    dev = dev or psu()
    return {"voltage": getattr(dev, "v_max", sk120.V_MAX), "current": getattr(dev, "i_max", sk120.I_MAX),
            "power": getattr(dev, "p_max", sk120.P_MAX)}


def _is_gpd(dev) -> bool:
    return getattr(dev, "family", "") == "gpd"


def _free():
    c = center()
    if "psu" in c.busy:
        raise InstrumentError(f"电源正被联合测量使用（{c.busy['psu']}），请先停止任务", "busy")


@bp.get("/api/psu/meta")
def psu_meta():
    dev = psu()
    if _is_gpd(dev):
        return ok(family=dev.family, model=dev.model, limits=_limits(dev), channels=[1, 2], memories=[1, 2, 3, 4],
                  track_modes=TRACK_TEXT)
    return ok(family=getattr(dev, "family", "sk120"), model=dev.model, limits=_limits(dev),
              protect_codes=sk120.PROTECT_TEXT, baud_codes=sk120.BAUD_CODES)


@bp.get("/api/psu/status")
def psu_status():
    try:
        dev = psu()
        if getattr(dev, "local_mode", False) or dev.state == "local":
            return ok(status=dev.last, local_mode=True)
        if not dev.online:
            raise InstrumentError("电源未连接", "offline")
        if request.args.get("refresh") == "1" or not dev.last:
            return ok(status=dev.read_status())
        return ok(status=dev.last)
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/psu/history")
def psu_history():
    try:
        sec = float(request.args.get("seconds", "300"))
    except ValueError:
        sec = 300.0
    return ok(history=psu().history_since(max(1.0, min(sec, 3600.0))))


@bp.post("/api/psu/set")
def psu_set():
    try:
        _free()
        d, dev = body(), psu()
        st = None
        if d.get("channel") not in (None, "") or _is_gpd(dev):
            if not _is_gpd(dev):
                raise InstrumentError("当前电源只有一路输出", "bad_request")
            return ok(status=dev.set_channel(d.get("channel"), d.get("voltage"), d.get("current")))
        if "current" in d:
            st = dev.set_current(d["current"])
        if "voltage" in d:
            st = dev.set_voltage(d["voltage"])
        if st is None:
            raise InstrumentError("请给出 voltage 或 current", "bad_request")
        return ok(status=st)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/output")
def psu_output():
    try:
        on = bool(body().get("on"))
        if on:
            _free()           # 关闭输出任何时候都允许
        else:
            r = getattr(center(), "psu_program", None)
            if r is not None and r.state()["running"]:
                r.stop()      # 手动关闭输出时同时停止可编程输出
        return ok(status=psu().set_output(on))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/track")
def psu_track():
    """GPD-3303S：CH1/CH2 独立 / 串联跟踪 / 并联跟踪（mode = indep | series | parallel）。"""
    try:
        _free()
        dev = psu()
        if not _is_gpd(dev):
            raise InstrumentError("当前电源不支持跟踪模式", "unsupported")
        return ok(status=dev.set_track(body().get("mode", "indep")))
    except InstrumentError as exc:
        return err(exc)


def _gpd():
    dev = psu()
    if not _is_gpd(dev):
        raise InstrumentError("当前电源只有一路输出", "unsupported")
    return dev


@bp.post("/api/psu/channel_output")
def psu_channel_output():
    """GPD-3303S 单路软件开关：{channel: 1|2, on: bool}。关 = 设定写 0 V / 0 A，端子并不断开。"""
    try:
        d = body()
        if d.get("on"):
            _free()                # 软件关断任何时候都允许，打开需要电源空闲
        return ok(status=_gpd().set_channel_enable(d.get("channel"), bool(d.get("on"))))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/sequence")
def psu_sequence():
    """GPD-3303S 上 / 下电时序：{on, order: [1, 2], delay: 秒（0–5）, master: 同时开关总输出}。"""
    try:
        _free()
        d = body()
        return ok(status=_gpd().run_sequence(bool(d.get("on")), d.get("order") or [1, 2], d.get("delay", 0.1),
                                             bool(d.get("master", True))))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/clear_protect")
def psu_clear():
    try:
        return ok(status=psu().clear_protect())
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/psu/protection")
def psu_protection():
    try:
        return ok(protection=psu().protection())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/protection")
def psu_set_protection():
    try:
        _free()
        return ok(protection=psu().set_protection(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/psu/groups")
def psu_groups():
    try:
        return ok(groups=psu().read_groups())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/groups/<int:n>")
def psu_write_group(n):
    try:
        _free()
        return ok(group=psu().write_group(n, body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/groups/<int:n>/recall")
def psu_recall(n):
    try:
        _free()
        return ok(status=psu().recall_group(n))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/settings")
def psu_settings():
    try:
        d = body()
        if d.get("local"):
            _free()
        return ok(status=psu().set_misc(d))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/release")
def psu_release():
    """GPD-3303S：发送 LOCAL 解除面板锁定并释放串口占用，暂停后台轮询。"""
    try:
        _free()
        dev = psu()
        if not _is_gpd(dev):
            raise InstrumentError("当前电源型号不需要释放面板占用", "unsupported")
        st = dev.release_to_local()
        return ok(device=dev.status(), status=st)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/resume")
def psu_resume():
    """GPD-3303S：重新打开串口，恢复上位机远程控制与轮询。"""
    try:
        _free()
        dev = psu()
        if not _is_gpd(dev):
            raise InstrumentError("当前电源型号不需要释放面板占用", "unsupported")
        st = dev.resume_remote()
        return ok(device=dev.status(), status=st)
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 可编程输出（软件定序）
# ---------------------------------------------------------------------------
def runner() -> psu_program.ProgramRunner:
    c = center()
    r = getattr(c, "psu_program", None)
    if r is None:
        r = c.psu_program = psu_program.ProgramRunner(c, c.data_dir)
    return r


def _decimate(points: list, n: int = 2000) -> list:
    if len(points) <= n:
        return points
    step = len(points) / n
    return [points[int(k * step)] for k in range(n)] + [points[-1]]


@bp.get("/api/psu/program")
def psu_program_state():
    r = runner()
    st = r.state(with_plan=True)
    if st.get("plan"):
        st["plan"] = dict(st["plan"], points=_decimate(st["plan"]["points"]))
    return ok(state=st, saved=r.list(), kinds=psu_program.KINDS, shapes=psu_program.SHAPES,
              min_interval=psu_program.MIN_INTERVAL, limits=_limits())


@bp.post("/api/psu/program/preview")
def psu_program_preview():
    try:
        lim = _limits()
        plan = psu_program.expand(body().get("program") or {}, lim["voltage"], lim["current"])
    except InstrumentError as exc:
        return err(exc)
    return ok(points=_decimate(plan["points"]), count=len(plan["points"]), duration=plan["duration"],
              interval=plan["interval"])


@bp.post("/api/psu/program/start")
def psu_program_start():
    d = body()
    try:
        return ok(state=runner().start(d.get("program") or {}, str(d.get("name") or "")))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/program/stop")
def psu_program_stop():
    return ok(state=runner().stop(output_off=bool(body().get("output_off"))))


@bp.post("/api/psu/program/save")
def psu_program_save():
    d = body()
    try:
        return ok(**runner().save(str(d.get("name") or ""), d.get("program") or {}), saved=runner().list())
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/psu/program/load")
def psu_program_load():
    try:
        return ok(program=runner().load(request.args.get("name", "")))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/psu/program/delete")
def psu_program_delete():
    try:
        runner().delete(str(body().get("name") or ""))
        return ok(saved=runner().list())
    except InstrumentError as exc:
        return err(exc)
