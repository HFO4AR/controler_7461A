"""调试中心 HTTP 接口：设备管理、SCPI 终端、示波器、信号源、事件流。

逻辑分析仪见 api_logic.py，联合测量见 api_joint.py。
"""

from __future__ import annotations

import json
import queue
import time

from flask import Blueprint, Response, jsonify, request

from instruments import dg1022u, sds800x
from instruments import waveform as wf
from instruments.base import InstrumentError
from instruments.transport import BAUD_RATES, scan_serial, scan_usbtmc

bp = Blueprint("center", __name__)

_center = None

STATUS_BY_CODE = {"bad_request": 400, "not_found": 404, "offline": 409, "busy": 409,
                  "local_mode": 409, "connect_failed": 502, "io_error": 502, "timeout": 504,
                  "bad_reply": 502, "unsupported": 400}


def set_center(c):
    global _center
    _center = c


def center():
    if _center is None:
        raise RuntimeError("调试中心尚未初始化")
    return _center


def err(exc: Exception):
    """把 InstrumentError 转成统一的 JSON 错误应答。"""
    if isinstance(exc, InstrumentError):
        code = exc.code
        msg = str(exc)
    elif isinstance(exc, (ValueError, TypeError, KeyError)):
        code, msg = "bad_request", f"参数无效：{exc}"
    else:
        raise exc
    return jsonify({"ok": False, "error": msg, "code": code}), STATUS_BY_CODE.get(code, 400)


def body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def ok(**kw):
    return jsonify({"ok": True, **kw})


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _ensure_free(dev_id: str):
    c = center()
    if dev_id in c.busy:
        raise InstrumentError(f"设备正被联合测量使用（{c.busy[dev_id]}），请先停止任务", "busy")


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------
@bp.get("/api/center/devices")
def devices():
    c = center()
    return ok(devices=c.device_list(), lab_sim=c.lab_sim, joint=c.joint.state())


@bp.post("/api/center/devices/<dev_id>/config")
def device_config(dev_id):
    try:
        return ok(device=center().configure(dev_id, body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/center/devices/<dev_id>/connect")
def device_connect(dev_id):
    try:
        c = center()
        if dev_id == "dmm":
            return ok(device=c.dmm.reconnect())
        return ok(device=c.connect(dev_id))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/center/devices/<dev_id>/disconnect")
def device_disconnect(dev_id):
    try:
        return ok(device=center().disconnect(dev_id))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/center/devices/<dev_id>/scpi")
def device_scpi(dev_id):
    try:
        _ensure_free(dev_id)
        return ok(**center().get(dev_id).scpi(str(body().get("command", ""))))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/center/devices/<dev_id>/console")
def device_console(dev_id):
    try:
        since = int(request.args.get("since", "0"))
        return ok(entries=center().get(dev_id).console_since(since))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/center/usb")
def usb_scan():
    return ok(devices=scan_usbtmc())


@bp.get("/api/center/serial")
def serial_scan():
    return ok(ports=scan_serial(), baud_rates=list(BAUD_RATES))


@bp.get("/api/center/stream")
def stream():
    c = center()

    def gen():
        q = c.add_client()
        try:
            yield _sse("devices", {"devices": c.device_list(), "lab_sim": c.lab_sim,
                                   "joint": c.joint.state()})
            last_dmm = 0.0
            while True:
                try:
                    event, data = q.get(timeout=2.0)
                    yield _sse(event, data)
                except queue.Empty:
                    yield ": ping\n\n"
                now = time.monotonic()
                if c.dmm is not None and now - last_dmm > 2.0:
                    last_dmm = now
                    yield _sse("device", c.dmm.status())
        except GeneratorExit:
            return
        finally:
            c.remove_client(q)

    return Response(gen(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


# ---------------------------------------------------------------------------
# 示波器
# ---------------------------------------------------------------------------
def scope() -> sds800x.SDS800XHD:
    return center().get("scope")


@bp.get("/api/scope/fft/meta")
def scope_fft_meta():
    from instruments import scopefft
    return ok(windows={k: v[0] for k, v in scopefft.WINDOWS.items()}, units=scopefft.UNITS, points=scopefft.FFT_POINTS)


@bp.get("/api/scope/meta")
def scope_meta():
    return ok(
        channels=sds800x.N_CH, colors=sds800x.CH_COLORS,
        couplings=sds800x.COUPLINGS, bwlimits=sds800x.BWLIMITS,
        trig_modes=sds800x.TRIG_MODES, trig_slopes=sds800x.TRIG_SLOPES,
        trig_couplings=sds800x.TRIG_COUPLINGS, trig_sources=sds800x.TRIG_SOURCES,
        mdepths=sds800x.MDEPTHS, acq_types=sds800x.ACQ_TYPES, avg_times=sds800x.AVG_TIMES,
        tdiv_steps=sds800x.TDIV_STEPS, vdiv_steps=sds800x.VDIV_STEPS,
        measure_items=[{"key": k, "label": label, "unit": u} for k, label, u in wf.MEASURE_ITEMS],
        grid={"x": sds800x.GRID_X, "y": sds800x.GRID_Y},
    )


@bp.get("/api/scope/settings")
def scope_settings():
    try:
        dev = scope()
        if request.args.get("refresh") == "1" or not dev.settings:
            _ensure_free("scope")
            return ok(settings=dev.read_settings())
        dev._require()
        return ok(settings=dev.settings)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/scope/settings")
def scope_apply():
    try:
        _ensure_free("scope")
        return ok(settings=scope().apply(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/scope/action")
def scope_action():
    try:
        _ensure_free("scope")
        return ok(settings=scope().action(str(body().get("name", ""))))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/scope/waveform")
def scope_waveform():
    try:
        chs = [int(x) for x in request.args.get("channels", "1,2,3,4").split(",") if x.strip()]
        points = int(request.args.get("points", "2000"))
        if center().busy.get("scope"):
            # 联合测量进行中：返回任务最近一次采到的波形，避免打断任务
            last = center().joint.last_waveform
            if last:
                return ok(waveform=last, from_joint=True)
            raise InstrumentError("示波器正被联合测量使用", "busy")
        fft = None
        if request.args.get("fft") == "1":                 # 同一次读取里附带 FFT（连续原始采样）
            from instruments import scopefft
            win, unit = request.args.get("fft_win", "hann"), request.args.get("fft_unit", "dbv")
            if win not in scopefft.WINDOWS or unit not in scopefft.UNITS:
                raise InstrumentError("FFT 窗函数或单位无效", "bad_request")
            fft = {"channels": [int(x) for x in request.args.get("fft_ch", "1").split(",") if x.strip()],
                   "points": int(request.args.get("fft_points", "0")), "window": win, "unit": unit,
                   "bins": min(16384, max(256, int(request.args.get("fft_bins", "4096"))))}
        return ok(waveform=scope().fetch_waveforms(chs, points, live=request.args.get("live") == "1", fft=fft))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/scope/measure_hw")
def scope_measure_hw():
    try:
        _ensure_free("scope")
        d = body()
        return ok(value=scope().measure_hw(int(d.get("channel", 1)), str(d.get("item", "pkpk"))))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/scope/screenshot")
def scope_screenshot():
    try:
        _ensure_free("scope")
        data = scope().screenshot()
    except InstrumentError as exc:
        return err(exc)
    mime = "image/png" if data.startswith(b"\x89PNG") else "image/bmp"
    ext = "png" if mime == "image/png" else "bmp"
    name = time.strftime(f"SDS824XHD_%Y%m%d_%H%M%S.{ext}")
    disp = "attachment" if request.args.get("download") == "1" else "inline"
    return Response(data, mimetype=mime, headers={
        "Content-Disposition": f'{disp}; filename="{name}"', "Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 示波器屏幕镜像：直接用示波器自带网页里的 noVNC 客户端（版本与示波器的 VNC 服务匹配），
# 浏览器直连 ws://<示波器IP>:5900/websockify。不经过 SCPI 连接，所以不会让示波器暂停或卡住。
# ---------------------------------------------------------------------------
MIRROR_SCRIPTS = ["webutil.js", "base64.js", "websock.js", "des.js", "keysymdef.js", "keyboard.js",
                  "input.js", "display.js", "jsunzip.js", "rfb.js", "keysym.js"]

MIRROR_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>示波器屏幕</title>
<style>
html,body{margin:0;height:100%;background:#000;overflow:hidden;font:13px system-ui,"Noto Sans CJK SC",sans-serif}
#wrap{position:absolute;overflow:hidden;left:0;top:0}
#noVNC_canvas{display:block;outline:none;transform:none!important}
#msg{position:absolute;left:0;right:0;top:45%;text-align:center;color:#9a9a96;pointer-events:none}
#msg.err{color:#e06a6a}
</style></head>
<body>
<div id="wrap"><canvas id="noVNC_canvas" width="1024" height="600" tabindex="0"></canvas></div>
<div id="msg">正在连接示波器屏幕（__HOST__）…</div>
<script>var INCLUDE_URI = "http://__HOST__/Instrument/novnc/include/";</script>
<script src="http://__HOST__/Instrument/novnc/include/util.js"
        onerror="document.getElementById('msg').className='err';document.getElementById('msg').textContent='无法从示波器加载屏幕镜像程序（http://__HOST__/Instrument/novnc/），请确认示波器网页可以打开';"></script>
<script>
"use strict";
var rfb = null, fbW = 1024, fbH = 600;
function msg(t, err) { var m = document.getElementById('msg'); m.textContent = t || ''; m.className = err ? 'err' : ''; }
// 等比缩放到填满窗口（可放大）。noVNC 自带的缩放最大只到 1 倍，这里改用 CSS 尺寸缩放画布，
// 并替换坐标换算（原实现把坐标限制在画布原始宽高内，放大后点击位置会错）。
function fit() {
  var s = Math.min(window.innerWidth / fbW, window.innerHeight / fbH);
  var w = Math.round(fbW * s), h = Math.round(fbH * s);
  var c = document.getElementById('noVNC_canvas'), wrap = document.getElementById('wrap');
  c.style.width = w + 'px';
  c.style.height = h + 'px';
  wrap.style.width = w + 'px';
  wrap.style.height = h + 'px';
  wrap.style.left = Math.floor((window.innerWidth - w) / 2) + 'px';
  wrap.style.top = Math.floor((window.innerHeight - h) / 2) + 'px';
}
function fixMouse() {
  Util.getEventPosition = function (e, obj) {
    var evt = e || window.event;
    evt = evt.changedTouches ? evt.changedTouches[0] : (evt.touches ? evt.touches[0] : evt);
    var r = obj.getBoundingClientRect();
    var sx = r.width ? obj.width / r.width : 1, sy = r.height ? obj.height / r.height : 1;
    var realx = (evt.clientX - r.left) * sx, realy = (evt.clientY - r.top) * sy;
    return {x: Math.max(Math.min(realx, obj.width - 1), 0), y: Math.max(Math.min(realy, obj.height - 1), 0),
            realx: realx, realy: realy};
  };
}
function state(r, st, old, text) {
  var names = {normal: '', connected: '', disconnected: '已断开', failed: '连接失败', fatal: '连接失败',
               loaded: '正在连接…', connect: '正在连接…', ProtocolVersion: '正在握手…', Authentication: '正在认证…'};
  if (st === 'normal') { msg(''); window.parent.postMessage({mirror: 'connected'}, '*'); setTimeout(fit, 0); return; }
  if (st === 'failed' || st === 'fatal' || st === 'disconnected') {
    msg((names[st] || st) + (text ? '：' + text : ''), true);
    window.parent.postMessage({mirror: st, text: text || ''}, '*');
    return;
  }
  if (names[st]) msg(names[st]);
}
if (window.Util) {
  Util.load_scripts(__SCRIPTS__);
  window.onscriptsload = function () {
    fixMouse();
    try {
      rfb = new RFB({target: document.getElementById('noVNC_canvas'), encrypt: false, true_color: true,
                     local_cursor: true, shared: true, view_only: __VIEW_ONLY__, onUpdateState: state,
                     onFBResize: function (r, w, h) { fbW = w; fbH = h; setTimeout(fit, 0); },
                     onPasswordRequired: function () { msg('示波器屏幕需要密码，暂不支持', true); }});
      rfb.connect("__HOST__", __PORT__, "", "websockify");
    } catch (e) { msg('屏幕镜像启动失败：' + e, true); }
  };
  window.addEventListener('resize', fit);
  fit();
}
</script>
</body></html>"""


@bp.get("/scope/mirror")
def scope_mirror():
    dev = scope()
    host = dev.conn.get("host") if dev.conn.get("type") == "lan" else ""
    if not host:
        body_ = "<p style='color:#aaa;font:14px sans-serif;padding:20px'>屏幕镜像需要示波器使用 LAN 连接（填写 IP）。</p>"
        return Response(body_, mimetype="text/html")
    view_only = "true" if request.args.get("view_only") == "1" else "false"
    page = (MIRROR_PAGE.replace("__HOST__", host)
            .replace("__PORT__", str(int(request.args.get("port", "5900"))))
            .replace("__VIEW_ONLY__", view_only)
            .replace("__SCRIPTS__", json.dumps(MIRROR_SCRIPTS)))
    return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 示波器协议解码：读高分辨率波形 → 按阈值数字化 → 与逻辑分析仪共用的解码引擎
# ---------------------------------------------------------------------------
SCOPE_DECODE_MAX_ANN = 50_000


def _engine():
    try:
        from instruments.srd import engine
    except ImportError as exc:  # 解码引擎缺失
        raise InstrumentError(f"协议解码引擎不可用：{exc}", "unsupported") from exc
    ok_, reason = engine.available()
    if not ok_:
        raise InstrumentError(f"协议解码引擎不可用：{reason}", "unsupported")
    return engine


@bp.get("/api/scope/decoders")
def scope_decoders():
    try:
        eng = _engine()
        return ok(decoders=eng.list_decoders())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/scope/decode")
def scope_decode():
    """body: {stack: [{id, channels: {pd_ch: 1..4}, options}], thresholds: {"1": "auto"|伏特},
    hysteresis: {"1": 伏特}, points: 500000, freeze: true}"""
    from instruments import digitize
    try:
        _ensure_free("scope")
        d = body()
        stack = d.get("stack") or []
        if not isinstance(stack, list) or not stack:
            raise InstrumentError("请选择要解码的协议", "bad_request")
        used = set()
        for entry in stack[:1]:
            for pd_ch, sc in (entry.get("channels") or {}).items():
                if sc in (None, "", -1):
                    continue
                n = int(sc)
                if not 1 <= n <= sds800x.N_CH:
                    raise InstrumentError(f"通道 {pd_ch} 映射到了无效的示波器通道 {sc}", "bad_request")
                used.add(n)
        if not used:
            raise InstrumentError("请至少把一个解码通道接到示波器通道", "bad_request")
        eng = _engine()
        points = int(d.get("points") or 500_000)
        t_start = time.monotonic()
        raw = scope().fetch_for_decode(sorted(used), points, freeze=bool(d.get("freeze", True)),
                                       resume=bool(d.get("resume", False)))
        t_fetch = time.monotonic() - t_start
        thresholds = d.get("thresholds") or {}
        hyst_in = d.get("hysteresis") or {}
        chans, used_th = {}, {}
        for n, c in raw["channels"].items():
            vals = c["values"][:raw["n"]]
            th = thresholds.get(str(n), "auto")
            if th in (None, "", "auto"):
                level, hyst = digitize.auto_threshold(vals)
            else:
                level = float(th)
                hyst = float(hyst_in.get(str(n), 0.1 * c["vdiv"]))
            init, edges = digitize.to_edges(vals, level, hyst)
            chans[n] = (init, edges)
            used_th[str(n)] = {"threshold": level, "hysteresis": hyst, "edges": len(edges), "init": init}
        result = eng.run(1.0 / raw["dt"], raw["n"], chans, stack, max_annotations=SCOPE_DECODE_MAX_ANN)
        return ok(result=result, t0=raw["t0"], dt=raw["dt"], n=raw["n"], sparse=raw["sparse"],
                  total_points=raw["total_points"], thresholds=used_th,
                  digital={str(k): {"init": v[0], "edges": v[1][:20000]} for k, v in chans.items()},
                  fetch_s=round(t_fetch, 3), elapsed_s=round(time.monotonic() - t_start, 3))
    except InstrumentError as exc:
        return err(exc)
    except (ValueError, TypeError) as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 信号源
# ---------------------------------------------------------------------------
def awg() -> dg1022u.DG1022U:
    return center().get("awg")


@bp.get("/api/awg/meta")
def awg_meta():
    return ok(funcs=[{"code": k, "label": v} for k, v in dg1022u.FUNCS.items()],
              limits=dg1022u.LIMITS, amp_min=dg1022u.AMP_MIN, freq_min=dg1022u.FREQ_MIN)


@bp.get("/api/awg/settings")
def awg_settings():
    try:
        dev = awg()
        if request.args.get("refresh") == "1" or not dev.settings:
            _ensure_free("awg")
            return ok(settings=dev.read_settings())
        dev._require()
        return ok(settings=dev.settings)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/awg/channel/<int:ch>")
def awg_channel(ch):
    try:
        _ensure_free("awg")
        return ok(settings=awg().set_channel(ch, body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/awg/sweep")
def awg_sweep():
    try:
        _ensure_free("awg")
        return ok(settings=awg().set_sweep(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/awg/burst")
def awg_burst():
    try:
        _ensure_free("awg")
        return ok(settings=awg().set_burst(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/awg/action")
def awg_action():
    try:
        name = str(body().get("name", ""))
        if name != "all_off":          # 紧急关闭输出始终允许
            _ensure_free("awg")
        return ok(settings=awg().action(name))
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 信号源任意波：导入文件 / 公式 / 内置波形 / 示波器波形 / 逻辑分析仪通道 → 下载
# ---------------------------------------------------------------------------
ARB_TRANSFER_MAX = 16384        # 返回给页面的最多点数（下载时再重采样到 ≤ 4096）


def _arb_result(samples: list, note: str = "", **extra):
    from instruments import arbwave
    if len(samples) > ARB_TRANSFER_MAX:
        note = "；".join(filter(None, [note, f"原始 {len(samples)} 点，已重采样为 {ARB_TRANSFER_MAX} 点"]))
        samples = arbwave.resample(samples, ARB_TRANSFER_MAX)
    lo, hi = (min(samples), max(samples)) if samples else (0, 0)
    return ok(samples=samples, count=len(samples), min=lo, max=hi, note=note, **extra)


@bp.get("/api/awg/arb")
def awg_arb_info():
    from instruments import arbwave
    dev = awg()
    catalog = None
    if dev.online and "awg" not in center().busy:
        try:
            catalog = dev.arb_catalog()
        except InstrumentError:
            catalog = None
    return ok(catalog=catalog, current=dev.arb, max_points=dg1022u.ARB_MAX_POINTS,
              min_points=dg1022u.ARB_MIN_POINTS, slots=dg1022u.ARB_SLOTS,
              presets=[{"key": k, "label": v[0], "formula": v[1], "group": v[2]} for k, v in arbwave.PRESETS.items()],
              preset_groups=list(arbwave.PRESET_GROUPS), max_sines=arbwave.MAX_SINES)


@bp.post("/api/awg/arb/parse")
def awg_arb_parse():
    from instruments import arbwave
    f = request.files.get("file")
    if f is None:
        return err(InstrumentError("请选择文件", "bad_request"))
    try:
        r = arbwave.parse_file(f.filename or "", f.read())
    except InstrumentError as exc:
        return err(exc)
    return _arb_result(r["samples"], source=r["source"], dt=r["dt"], freq=r["freq"])


@bp.post("/api/awg/arb/generate")
def awg_arb_generate():
    from instruments import arbwave
    d = body()
    try:
        pts = int(d.get("points") or 4096)
        if d.get("sines") is not None:
            r = arbwave.from_sines(d["sines"], pts, str(d.get("mode") or "hz"))
            return _arb_result(r["samples"], note=r["note"], freq=r["freq"], harmonics=r["harmonics"])
        if d.get("preset"):
            samples = arbwave.from_preset(str(d["preset"]), pts)
        else:
            samples = arbwave.from_formula(str(d.get("formula") or ""), pts)
    except InstrumentError as exc:
        return err(exc)
    except (TypeError, ValueError) as exc:
        return err(exc)
    return _arb_result(samples)


@bp.post("/api/awg/arb/from_scope")
def awg_arb_from_scope():
    """把示波器当前屏幕上的一个通道（10 格 = 一个周期）作为任意波。"""
    d = body()
    try:
        _ensure_free("scope")
        ch = int(d.get("channel") or 1)
        pts = int(d.get("points") or 4096)
        w = scope().fetch_waveforms([ch], max(1000, min(pts, 10000)))
        c = w["channels"].get(str(ch))
        if not c or c.get("pending") or not c.get("values"):
            raise InstrumentError(f"示波器 C{ch} 没有波形（通道未打开或采集未完成）", "bad_request")
        v = c["values"]
        return _arb_result(v, freq=1.0 / (len(v) * c["dt"]) if c.get("dt") else None,
                           amp=max(v) - min(v), offset=(max(v) + min(v)) / 2, source=f"示波器 C{ch}")
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/awg/arb/from_logic")
def awg_arb_from_logic():
    """把逻辑分析仪某通道的一段数据（默认整段）作为任意波（0/1 电平）。"""
    d = body()
    try:
        la = center().get("logic")
        cap = la.capture
        if cap is None:
            raise InstrumentError("逻辑分析仪还没有采集数据", "bad_request")
        hw = int(d.get("channel") or 0)
        if hw not in cap.indices:
            raise InstrumentError(f"采集数据里没有 D{hw}", "bad_request")
        k = cap.indices.index(hw)
        start = max(0, int(d.get("start") or 0))
        end = min(cap.samples, int(d.get("end") or cap.samples))
        if end - start < 2:
            raise InstrumentError("区间太短", "bad_request")
        pts = max(8, min(int(d.get("points") or 4096), 4096))
        samples = [float(cap.level_at(k, start + (end - start) * i // pts)) for i in range(pts)]
        return _arb_result(samples, freq=cap.samplerate / (end - start), source=f"逻辑分析仪 D{hw}")
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/awg/arb/upload")
def awg_arb_upload():
    d = body()
    try:
        _ensure_free("awg")
        r = awg().upload_arb(int(d.get("ch") or 1), d.get("samples") or [], d.get("points"),
                             d.get("freq"), d.get("amp"), d.get("offset"), d.get("slot") or None,
                             d.get("output"))
        return ok(**r)
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.post("/api/awg/arb/select")
def awg_arb_select():
    d = body()
    try:
        _ensure_free("awg")
        return ok(settings=awg().select_arb(int(d.get("ch") or 1), str(d.get("name") or "")))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.post("/api/awg/arb/delete")
def awg_arb_delete():
    try:
        _ensure_free("awg")
        return ok(catalog=awg().delete_arb(str(body().get("name") or "")))
    except InstrumentError as exc:
        return err(exc)
