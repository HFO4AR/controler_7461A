"""逻辑分析仪：查询、文件格式、配置文件、解码器中文名接口。

- GET  /api/logic/pulse?ch=&sample=            鼠标处脉冲（脉宽 / 周期 / 频率 / 占空比）
- GET  /api/logic/edges?start=&end=            两点之间每通道上升 / 下降 / 总边沿数
- GET  /api/logic/search?pattern=&from=&dir=   按通道模式（X 0 1 R F C）找上一个 / 下一个位置
- GET  /api/logic/export?format=csv|vcd|sr|dsl|gnuplot&start=&end=
- POST /api/logic/import_dsl                   打开 DSView .dsl（原 /api/logic/import 也已能打开 .dsl）
- GET  /api/logic/profile[?name=]              列出 / 读取配置
- POST /api/logic/profile                      {action: save|load|delete, name, stacks, ui}
- POST /api/logic/profile/default              恢复默认设置
- GET  /api/logic/decoders_zh                  解码器通道 / 选项的中文名（来自 DSView 的中文翻译）
通道一律用硬件编号（D0=0）。
"""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path

from flask import Blueprint, Response, request

from api_center import body, center, err, ok
from instruments import logic as lg
from instruments import logic_files as lf
from instruments import logic_query as lq
from instruments.base import InstrumentError

bp = Blueprint("logic_query", __name__)

lf.install_import_hook()

MAX_UPLOAD = 64 * 1024 * 1024        # 与 app.config["MAX_CONTENT_LENGTH"] 一致
PROFILE_RE = re.compile(r"^[\w\-一-鿿]{1,40}$")
ZH_FILE = Path(__file__).resolve().parent / "instruments" / "srd" / "zh.json"
_zh_cache = None


def _dev():
    return center().get("logic")


def _cap():
    cap = _dev().capture
    if cap is None:
        raise InstrumentError("还没有采集数据", "bad_request")
    return cap


def _int(name, default=None):
    v = request.args.get(name)
    if v in (None, ""):
        if default is None:
            raise InstrumentError(f"缺少参数 {name}", "bad_request")
        return default
    try:
        return int(float(v))
    except ValueError as exc:
        raise InstrumentError(f"参数 {name} 必须是数字", "bad_request") from exc


@bp.get("/api/logic/pulse")
def logic_pulse():
    try:
        return ok(pulse=lq.pulse(_cap(), _int("ch"), _int("sample")))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/logic/edges")
def logic_edges():
    try:
        cap = _cap()
        return ok(**lq.edges(cap, _int("start", 0), _int("end", cap.samples)))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/logic/search")
def logic_search():
    try:
        cap = _cap()
        d = request.args.get("dir", "next")
        start = _int("from", -1 if d != "prev" else cap.samples)
        return ok(**lq.search(cap, request.args.get("pattern", ""), start, d))
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 导出 / 导入
# ---------------------------------------------------------------------------
EXPORT_TYPES = {
    "csv": ("text/csv", "csv"), "vcd": ("text/plain", "vcd"), "gnuplot": ("text/plain", "dat"),
    "sr": ("application/zip", "sr"), "dsl": ("application/zip", "dsl"),
}


@bp.get("/api/logic/export")
def logic_export_any():
    try:
        cap = _cap()
        fmt = request.args.get("format", "csv").lower()
        if fmt not in EXPORT_TYPES:
            raise InstrumentError("导出格式只能是 csv / vcd / sr / dsl / gnuplot", "bad_request")
        start = max(0, _int("start", 0))
        end = min(cap.samples, _int("end", cap.samples))
        if end - start < 2:
            raise InstrumentError("导出区间太短", "bad_request")
        part = cap if (start, end) == (0, cap.samples) else cap.crop(start, end,
                                                                   (cap.trigger_pos - start) if cap.trigger_pos
                                                                   and start <= cap.trigger_pos < end else None)
        mime, ext = EXPORT_TYPES[fmt]
        name = time.strftime(f"logic_%Y%m%d_%H%M%S.{ext}")
        headers = {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}
        if fmt == "csv":
            return Response("﻿" + lg.export_csv(part), mimetype=mime, headers=headers)
        if fmt == "vcd":
            return Response(lf.iter_vcd(part), mimetype=mime, headers=headers)
        if fmt == "gnuplot":
            return Response(lf.iter_gnuplot(part), mimetype=mime, headers=headers)
        if fmt == "sr":
            return Response(lf.write_sr(part), mimetype=mime, headers=headers)
        decoders = []
        try:
            decoders = json.loads(request.args.get("decoders") or "[]")
        except ValueError:
            pass
        return Response(lf.write_dsl(part, decoders if isinstance(decoders, list) else []),
                        mimetype=mime, headers=headers)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/logic/import_dsl")
def logic_import_dsl():
    try:
        f = request.files.get("file")
        if f is None:
            raise InstrumentError("请选择要打开的 .dsl 文件", "bad_request")
        data = f.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise InstrumentError("文件太大（上限 64 MB）", "bad_request")
        dev = _dev()
        cap = lf.read_dsl(data, f.filename or "DSView.dsl")
        if cap.nch == 0 or cap.samples <= 0:
            raise InstrumentError("文件中没有通道数据", "bad_request")
        with dev.lock:
            dev.capture = cap
        summ = cap.summary()
        summ["note"] = f"已打开 {f.filename}"
        dev.emit("logic_capture", summ)
        return ok(capture=summ)
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 配置文件（设备设置 + 解码器 + 界面）
# ---------------------------------------------------------------------------
def _profile_dir() -> Path:
    d = Path(center().data_dir) / "logic_profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _profile_path(name: str) -> Path:
    name = (name or "").strip()
    if not PROFILE_RE.match(name):
        raise InstrumentError("配置名只能包含中文、字母、数字、- 和 _，最长 40 个字符", "bad_request")
    return _profile_dir() / f"{name}.json"


def _apply_settings(dev, settings: dict) -> dict:
    """把保存的设置应用到设备；只读字段与当前设备不支持的选项会被跳过。"""
    s = dict(settings or {})
    s.pop("device_options", None)            # 设备专属选项单独处理（换了设备时可能不适用）
    applied = dev.update_settings({k: v for k, v in s.items()
                                   if k in ("samplerate", "samples", "pretrigger", "trigger", "channels",
                                            "capture_mode", "repeat_interval", "instant")})
    opts = {o["key"]: o.get("value") for o in (settings or {}).get("device_options") or [] if "key" in o}
    if opts:
        try:
            known = {o["key"] for o in dev.device_options()}
            use = {k: v for k, v in opts.items() if k in known}
            if use:
                applied = dev.update_settings({"device_options": use})
        except InstrumentError:
            pass
    return applied


@bp.get("/api/logic/profile")
def logic_profile_get():
    try:
        name = request.args.get("name")
        if name:
            p = _profile_path(name)
            if not p.exists():
                raise InstrumentError("配置不存在", "not_found")
            return ok(profile=json.loads(p.read_text(encoding="utf-8")))
        items = [{"name": p.stem, "mtime": p.stat().st_mtime}
                 for p in sorted(_profile_dir().glob("*.json"), key=lambda x: -x.stat().st_mtime)]
        return ok(profiles=items)
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/logic/profile")
def logic_profile_post():
    try:
        d = body()
        action = d.get("action", "save")
        dev = _dev()
        p = _profile_path(d.get("name", ""))
        if action == "save":
            prof = {"name": p.stem, "saved_at": time.time(), "settings": dev.get_settings(),
                    "stacks": d.get("stacks") or [], "ui": d.get("ui") or {},
                    "conn": {k: v for k, v in dev.conn.items() if k != "autoconnect"}}
            p.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
            return ok(profile=prof)
        if action == "load":
            if not p.exists():
                raise InstrumentError("配置不存在", "not_found")
            prof = json.loads(p.read_text(encoding="utf-8"))
            settings = _apply_settings(dev, prof.get("settings") or {})
            return ok(profile=prof, settings=settings)
        if action == "delete":
            if p.exists():
                p.unlink()
            return ok(deleted=p.stem)
        raise InstrumentError("action 只能是 save / load / delete", "bad_request")
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.post("/api/logic/profile/default")
def logic_profile_default():
    try:
        dev = _dev()
        chans = dev._default_channels() if hasattr(dev, "_default_channels") else dev.settings["channels"]
        if dev.online and getattr(dev, "hw_channels", None):
            chans = [{"index": i, "name": f"D{i}" if (n.isdigit() or not n) else n, "enabled": True}
                     for i, n in enumerate(dev.hw_channels)]
        defaults = {"samples": 200000, "pretrigger": 10, "trigger": {"type": "none", "channel": 0},
                    "channels": [{"index": c["index"], "name": c["name"], "enabled": True} for c in chans]}
        rates = []
        try:
            rates = [o for o in dev.device_options() if o.get("key") == "samplerate"]
        except InstrumentError:
            pass
        values = [float(o["value"]) for o in (rates[0].get("options") or [])] if rates else []
        defaults["samplerate"] = 10e6 if not values or 10e6 in values else \
            min(values, key=lambda v: abs(math.log(v / 10e6)))
        settings = dev.update_settings(defaults)
        return ok(settings=settings, stacks=[])
    except (InstrumentError, ValueError, KeyError, IndexError) as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 解码器中文名
# ---------------------------------------------------------------------------
@bp.get("/api/logic/decoders_zh")
def logic_decoders_zh():
    global _zh_cache
    if _zh_cache is None:
        try:
            _zh_cache = json.loads(ZH_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _zh_cache = {}
    return ok(decoders=_zh_cache.get("decoders", {}), source=_zh_cache.get("source", ""))
