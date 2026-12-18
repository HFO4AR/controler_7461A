"""联合测量 HTTP 接口。"""

from __future__ import annotations

from flask import Blueprint, send_file

from api_center import body, center, err, ok
from instruments import joint
from instruments import waveform as wf
from instruments.base import InstrumentError

bp = Blueprint("joint", __name__)


@bp.get("/api/joint/meta")
def joint_meta():
    return ok(
        tasks=[{"type": k, "title": v} for k, v in joint.TASK_TITLES.items()],
        sweep_params=[{"key": k, "label": v[0], "unit": v[1]} for k, v in joint.SWEEP_PARAMS.items()]
        + [{"key": k, "label": v[0], "unit": v[1], "device": "psu"} for k, v in joint.PSU_PARAMS.items()],
        psu_items=[{"key": k, "label": v[0], "unit": v[1]} for k, v in joint.PSU_ITEMS.items()],
        scope_items=[{"key": k, "label": label, "unit": u} for k, label, u in wf.MEASURE_ITEMS],
        logic_items=[{"key": k, "label": v[0], "unit": v[1]} for k, v in joint.LOGIC_ITEMS.items()],
        max_points=joint.MAX_POINTS,
    )


@bp.get("/api/joint/state")
def joint_state():
    return ok(state=center().joint.state(with_points=True))


@bp.post("/api/joint/start")
def joint_start():
    d = body()
    try:
        return ok(state=center().joint.start(str(d.get("type", "")), d.get("params") or {}))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/joint/stop")
def joint_stop():
    return ok(state=center().joint.stop(wait=3.0))


@bp.get("/api/joint/files")
def joint_files():
    return ok(files=center().joint.files())


@bp.get("/api/joint/files/<name>")
def joint_file(name):
    try:
        return ok(result=center().joint.file_data(name))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/joint/files/<name>/download")
def joint_download(name):
    try:
        path = center().joint.file_path(name)
    except InstrumentError as exc:
        return err(exc)
    return send_file(path, mimetype="text/csv", as_attachment=True, download_name=name)
