"""CAN 分析仪 HTTP 接口（CANable slcan / candleLight、SocketCAN、模拟器）。"""

from __future__ import annotations

import time

from flask import Blueprint, Response, request, send_file

from api_center import body, center, err, ok
from instruments import canbus
from instruments.base import InstrumentError

bp = Blueprint("can", __name__)


def can() -> canbus.CanAnalyzer:
    return center().get("can")


@bp.get("/api/can/scan")
def can_scan():
    return ok(devices=canbus.scan_can())


@bp.get("/api/can/status")
def can_status():
    dev = can()
    return ok(device=dev.status(), stats=dev.stats(), caps=dev.capabilities(), detected=dev.detected,
              bitrates=list(canbus.ALL_BITRATES), dbitrates=list(canbus.SOCKETCAN_DBITRATES))


@bp.get("/api/can/frames")
def can_frames():
    try:
        since = int(request.args.get("since", "0"))
        limit = max(1, min(int(request.args.get("limit", "5000")), 50000))
    except ValueError as exc:
        return err(exc)
    dev = can()
    return ok(frames=dev.frames_since(since, limit), seq=dev.seq)


@bp.get("/api/can/ids")
def can_ids():
    return ok(ids=can().id_table(), now=time.time())


@bp.post("/api/can/clear")
def can_clear():
    can().clear()
    return ok()


@bp.post("/api/can/bus")
def can_bus():
    """修改比特率 / 数据段速率 / CAN FD / 只听模式，并重新打开接口。"""
    try:
        c = center()
        st = can().reconfigure_bus(body())
        c._save_config()
        return ok(device=st, caps=can().capabilities())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/can/use")
def can_use():
    """使用扫描到的某个设备：{kind: slcan, path} 或 {kind: socketcan, iface}。"""
    d = body()
    kind = d.get("kind")
    if kind == "slcan":
        conn = {"type": "serial", "serial_path": d.get("path", "")}
    elif kind == "socketcan":
        conn = {"type": "socketcan", "iface": d.get("iface", "")}
    elif kind in ("auto", "sim"):
        conn = {"type": kind}
    else:
        return err(InstrumentError("kind 应为 slcan、socketcan、auto 或 sim", "bad_request"))
    try:
        c = center()
        c.configure("can", conn)
        return ok(device=c.connect("can"))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/can/send")
def can_send():
    """发送一帧：{id: "123", ext, rtr, dlc, fd, brs, data: "11 22 33"} 或 {frame: "123#112233"}。"""
    try:
        d = body()
        f = canbus.parse_cansend(d["frame"]) if d.get("frame") else canbus.make_frame(d)
        repeat = int(d.get("repeat", 1) or 1)
        if not 1 <= repeat <= 1000:
            raise InstrumentError("repeat 范围 1–1000", "bad_request")
        dev = can()
        r = None
        for _ in range(repeat):
            r = dev.send(canbus.Frame(f.id, f.data, ext=f.ext, rtr=f.rtr, fd=f.fd, brs=f.brs, dlc=f.dlc))
        return ok(**r, count=repeat)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/can/periodic")
def can_periodic():
    """周期发送：{action: add|update|remove|clear, pid, id, data, period_ms, enabled, counter}。"""
    try:
        d, dev = body(), can()
        act = d.get("action", "add")
        if act == "add":
            item = dev.periodic_add(d)
        elif act == "update":
            item = dev.periodic_update(int(d.get("pid", 0)), d)
        elif act == "remove":
            dev.periodic_remove(int(d.get("pid", 0)))
            item = None
        elif act == "clear":
            dev.periodic_remove(None)
            item = None
        else:
            raise InstrumentError("action 应为 add、update、remove 或 clear", "bad_request")
        return ok(item=item, periodic=[dev._per_view(p) for p in dev.periodic])
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.get("/api/can/export.csv")
def can_export():
    data = can().export_csv()
    name = time.strftime("can_%Y%m%d_%H%M%S.csv")
    return Response("﻿" + data, mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ---------------------------------------------------------------------------
# 记录（candump -l 格式）与回放
# ---------------------------------------------------------------------------
@bp.post("/api/can/record/start")
def can_record_start():
    try:
        return ok(recording=can().start_record(), logs=can().list_logs())
    except OSError as exc:
        return err(InstrumentError(f"无法创建记录文件：{exc}", "io_error"))


@bp.post("/api/can/record/stop")
def can_record_stop():
    return ok(recording=can().stop_record(), logs=can().list_logs())


@bp.get("/api/can/logs")
def can_logs():
    return ok(logs=can().list_logs(), recording=can().record_state())


@bp.get("/api/can/logs/<name>/download")
def can_log_download(name):
    try:
        return send_file(can().log_path(name), as_attachment=True, download_name=name, mimetype="text/plain")
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/can/logs/<name>/delete")
def can_log_delete(name):
    try:
        can().delete_log(name)
        return ok(logs=can().list_logs())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/can/replay/start")
def can_replay_start():
    d = body()
    try:
        return ok(replay=can().start_replay(str(d.get("name", "")), bool(d.get("loop")), float(d.get("speed", 1) or 1),
                                            str(d.get("dir", ""))))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/can/replay/stop")
def can_replay_stop():
    return ok(replay=can().stop_replay())
