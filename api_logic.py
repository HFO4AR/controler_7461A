"""逻辑分析仪 HTTP 接口。"""

from __future__ import annotations

import csv
import io
import time

from flask import Blueprint, Response, request

from api_center import body, center, err, ok
from instruments import logic as lg
from instruments.base import InstrumentError

bp = Blueprint("logic", __name__)

MAX_UPLOAD = 50 * 1024 * 1024


def dev() -> lg.LogicAnalyzer:
    return center().get("logic")


def _free():
    c = center()
    if "logic" in c.busy:
        raise InstrumentError(f"逻辑分析仪正被联合测量使用（{c.busy['logic']}）", "busy")


def _cap() -> lg.Capture:
    cap = dev().capture
    if cap is None:
        raise InstrumentError("还没有采集数据：请先采集或导入文件", "bad_request")
    return cap


def _int_arg(name, default):
    v = request.args.get(name)
    if v in (None, ""):
        return default
    return int(float(v))


@bp.get("/api/logic/meta")
def logic_meta():
    return ok(
        backends=[{"value": "sigrok", "label": "sigrok 设备"}, {"value": "file", "label": "仅导入文件"},
                  {"value": "sim", "label": "模拟器"}],
        samplerates=lg.SAMPLERATES, sample_counts=lg.SAMPLE_COUNTS, max_samples=lg.MAX_SAMPLES,
        decoders=lg.DECODERS, engine=lg.engine_status(), drivers=[{"value": v, "label": label} for v, label in lg.SIGROK_DRIVERS],
        sigrok_available=bool(lg.sigrok_path()), install_hint=lg.INSTALL_HINT,
        sim_max_duration=lg.SIM_MAX_DURATION,
        capture_modes=[{"value": "single", "label": "单次"}, {"value": "repeat", "label": "重复"},
                       {"value": "loop", "label": "循环（流模式滚动）"}],
        trigger_modes=[{"value": "none", "label": "不触发"}, {"value": "simple", "label": "简单触发"},
                       {"value": "advanced", "label": "高级触发（多级）"}, {"value": "serial", "label": "串行触发"}],
        trigger_chars=[{"value": "X", "label": "不关心"}, {"value": "0", "label": "低电平"},
                       {"value": "1", "label": "高电平"}, {"value": "R", "label": "上升沿"},
                       {"value": "F", "label": "下降沿"}, {"value": "C", "label": "任意边沿"}],
        max_trigger_stages=lg.MAX_TRIG_STAGES, dsl_max_samples=lg.DSL_MAX_SAMPLES,
    )


@bp.get("/api/logic/settings")
def logic_settings():
    return ok(settings=dev().get_settings(), capture=dev().capture.summary() if dev().capture else None)


@bp.post("/api/logic/settings")
def logic_settings_set():
    try:
        return ok(settings=dev().update_settings(body()))
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.post("/api/logic/capture")
def logic_capture():
    """采集。请求体可带设置覆盖项；"async": true 时在后台采集（单次 / 重复 / 循环），
    立即返回状态，之后用 /api/logic/capture/status 查询、/api/logic/capture/stop 停止。"""
    try:
        _free()
        d = dict(body() or {})
        is_async = bool(d.pop("async", False))
        if is_async:
            return ok(status=dev().start_capture(d or None))
        return ok(capture=dev().capture_now(d or None))
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.get("/api/logic/capture/status")
def logic_capture_status():
    return ok(status=dev().capture_status(),
              capture=dev().capture.summary() if dev().capture else None)


@bp.post("/api/logic/capture/stop")
def logic_capture_stop():
    keep = body().get("keep", True)
    return ok(status=dev().stop_capture(keep=bool(keep)))


@bp.get("/api/logic/capture")
def logic_window():
    try:
        cap = _cap()
        start = _int_arg("start", 0)
        end = _int_arg("end", cap.samples)
        max_edges = _int_arg("max_edges", 20000)
        return ok(capture=cap.summary(), window=lg.window(cap, start, end, max_edges))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


def _decoded() -> lg.DecodeResult:
    d = dev().decoded
    cap = dev().capture
    if d is None:
        raise InstrumentError("还没有解码结果", "bad_request")
    if cap is None or d.capture_id != cap.id:
        raise InstrumentError("采集数据已更新，请重新解码", "stale")
    return d


@bp.get("/api/logic/decoders")
def logic_decoders():
    """全部协议解码器的元数据（DSView/sigrok 解码器 + 内置兜底解码器）。"""
    st = lg.engine_status()
    return ok(engine=st, decoders=lg.decoder_list(), num_formats=["hex", "dec", "oct", "bin", "ascii"])


@bp.post("/api/logic/decode")
def logic_decode():
    """运行解码。请求体：
        {"stacks": [[{"id", "channels", "options"}, ...], ...], "num_format": "hex"}
    也接受单个栈 {"stack": [...]}，以及旧格式 {"protocol", "channels", "options"}（内置解码器）。
    返回行摘要、整段采集的注解窗口与表格第一页；完整结果缓存在服务端，
    之后用 /api/logic/decode/window 与 /api/logic/decode/table 按需读取。"""
    try:
        d = body()
        if "stacks" in d:
            stacks = d["stacks"]
        elif "stack" in d:
            stacks = [d["stack"]]
        elif d.get("protocol"):
            stacks = [[{"id": lg.BUILTIN_PREFIX + str(d["protocol"]), "channels": d.get("channels") or {},
                        "options": d.get("options") or {}}]]
        else:
            raise InstrumentError("请先添加解码器", "bad_request")
        if not isinstance(stacks, list) or not all(
                (isinstance(x, list) and x) or (isinstance(x, dict) and (x.get("layers") or x.get("stack")))
                for x in stacks):
            raise InstrumentError("解码栈格式无效", "bad_request")
        cap = _cap()
        fmt = str(d.get("num_format", "hex"))
        res = lg.decode_many(cap, stacks, num_format=fmt, timeout_s=float(d.get("timeout", 30)),
                             rng_start=d.get("start"), rng_end=d.get("end"))
        dev().decoded = res
        win_end = cap.samples
        return ok(result=res.summary(), window={"start": 0, "end": win_end, "rows": res.window(0, win_end)},
                  table=res.table(None, "", 0, 500), capture_id=cap.id)
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.get("/api/logic/decode/window")
def logic_decode_window():
    try:
        res = _decoded()
        start = max(0, _int_arg("start", 0))
        end = min(res.samples, _int_arg("end", res.samples))
        per_row = min(10000, max(100, _int_arg("max_per_row", 2500)))
        return ok(window={"start": start, "end": end, "rows": res.window(start, end, per_row)},
                  capture_id=res.capture_id)
    except (InstrumentError, ValueError) as exc:
        return err(exc)


def _table_args():
    rows = [x for x in (request.args.get("rows") or "").split(",") if x]
    return rows or None, request.args.get("q", "")[:100]


@bp.get("/api/logic/decode/table")
def logic_decode_table():
    try:
        res = _decoded()
        rows, q = _table_args()
        offset = max(0, _int_arg("offset", 0))
        limit = min(2000, max(1, _int_arg("limit", 500)))
        around = request.args.get("around")
        around = int(float(around)) if around not in (None, "") else None
        return ok(table=res.table(rows, q, offset, limit, around), capture_id=res.capture_id)
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/logic/decode/export.csv")
def logic_decode_export():
    try:
        res = _decoded()
        rows, q = _table_args()
        tab = res.table(rows, q, 0, 1_000_000)
    except (InstrumentError, ValueError) as exc:
        return err(exc)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time_s", "start_sample", "end_sample", "decoder", "row", "text", "hex"])
    for r in tab["rows"]:
        w.writerow([f"{r['t']:.9f}", r["start"], r["end"], r["decoder"], r["row"], r["text"], r["hex"]])
    name = time.strftime("decode_%Y%m%d_%H%M%S.csv")
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@bp.get("/api/logic/measure")
def logic_measure():
    try:
        cap = _cap()
        a = request.args.get("start")
        b = request.args.get("end")
        if a is not None or b is not None:
            a = int(float(a or 0))
            b = int(float(b or cap.samples))
            chans = {str(c): {"name": cap.names[c], **lg.channel_stats(cap, c, a, b)} for c in range(cap.nch)}
        else:
            chans = dev().measure_all()
        return ok(channels=chans, capture_id=cap.id)
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/logic/import")
def logic_import():
    try:
        if request.content_length and request.content_length > MAX_UPLOAD + 4096:
            raise InstrumentError("文件太大（上限 50 MB）", "bad_request")
        f = request.files.get("file")
        if f is None:
            raise InstrumentError("请选择要导入的文件", "bad_request")
        data = f.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise InstrumentError("文件太大（上限 50 MB）", "bad_request")
        rate = request.form.get("samplerate")
        rate = float(rate) if rate not in (None, "") else None
        if rate is not None and not 1e3 <= rate <= 1e11:
            raise InstrumentError("采样率超出范围", "bad_request")
        return ok(capture=dev().import_file(f.filename or "import.csv", data, rate))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/logic/export.csv")
def logic_export():
    try:
        cap = _cap()
        start = max(0, _int_arg("start", 0))
        end = _int_arg("end", cap.samples)
        text = lg.export_csv(cap, start, end)
    except (InstrumentError, ValueError) as exc:
        return err(exc)
    name = time.strftime("logic_%Y%m%d_%H%M%S.csv")
    return Response("﻿" + text, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
