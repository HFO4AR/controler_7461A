"""NanoSDR 软件无线电与网页终端的 HTTP 接口。"""

from __future__ import annotations

import base64
import json
import queue

from flask import Blueprint, Response, request

from api_center import body, center, err, ok
from instruments import plutosdr
from instruments.base import InstrumentError
from instruments.sdrdsp import BW_LIMITS, DEFAULT_BW, FM_DEEMPH_US, FRAME_STAT, MODES, frame, max_bw
from instruments.termsession import manager as terms

bp = Blueprint("sdr", __name__)


def sdr() -> plutosdr.NanoSDR:
    return center().get("sdr")


@bp.get("/api/sdr/meta")
def sdr_meta():
    try:
        dev = sdr()
        m = dev.meta() if dev.online else {"info": dev.info, "settings": dev.rf}
        st = dev.streamer
        fs = (dev.rf or {}).get("fs") or 2.4e6
        return ok(**m, modes=[{"value": k, "label": v} for k, v in MODES.items()],
                  default_bw=DEFAULT_BW, bw_limits=BW_LIMITS, deemph_us=FM_DEEMPH_US,
                  bw_max={k: max_bw(fs, k) for k in BW_LIMITS},
                  dsp=dict(st.params) if st else None, watch=(st.watch_cfg if st else None))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/settings")
def sdr_settings():
    try:
        return ok(settings=sdr().read_settings())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/settings")
def sdr_apply():
    try:
        return ok(settings=sdr().apply(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/dsp")
def sdr_dsp():
    try:
        return ok(dsp=sdr().set_dsp(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/tx/enable")
def sdr_tx_enable():
    """允许 / 禁止发射（保存到 devices.json）。禁止时立即停止一切发射与扫频。"""
    d = body()
    try:
        on = bool(d.get("enable"))
        if on and not d.get("confirm"):
            raise InstrumentError("允许发射前请确认：遵守无线电管理规定，优先用馈线 / 衰减器连接", "bad_request")
        st = sdr().set_tx_enable(on)
        center()._save_config()
        center().broadcast("device", st)
        return ok(device=st, settings=sdr().rf)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/dds")
def sdr_dds():
    """DDS 单音 / 双音：{on, freq, scale_db, freq2?, scale2_db?}。须先允许发射。"""
    try:
        return ok(settings=sdr().set_dds(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/tx/wave")
def sdr_tx_wave():
    """循环缓冲区波形。preset 接受预设名和重复频率，pulse 接受频率和占空比，iq 接受 iq_b64。"""
    try:
        return ok(settings=sdr().tx_waveform(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/tx/generate")
def sdr_tx_generate():
    try:
        return ok(settings=sdr().generate_tx(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/tx/off")
def sdr_tx_off():
    try:
        dev = sdr()
        with dev.generator_lock:
            if dev.vna is not None and dev.vna.running:
                raise InstrumentError("矢量网络分析仪正在扫频，请先停止扫频", "busy")
            return ok(settings=dev.tx_off())
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 全景频谱扫描
# ---------------------------------------------------------------------------
def scanner():
    dev = sdr()
    dev._c()
    return dev.get_scan()


@bp.get("/api/sdr/scan")
def scan_status():
    try:
        return ok(**scanner().status())
    except InstrumentError as exc:
        return err(exc)


def _fnum(name):
    v = request.args.get(name)
    return float(v) if v not in (None, "") else None


@bp.get("/api/sdr/scan/view")
def scan_view():
    """?start&stop（Hz，省略为整个扫描范围）&cols&traces=cur,hold,avg,minh&overview=列数"""
    try:
        tr = [t for t in (request.args.get("traces") or "cur,hold").split(",") if t]
        return ok(**scanner().view(_fnum("start"), _fnum("stop"), int(request.args.get("cols") or 1000), tr,
                                   int(request.args.get("overview") or 0)))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/sdr/scan/waterfall")
def scan_waterfall():
    try:
        return ok(**scanner().waterfall(_fnum("start"), _fnum("stop"), int(request.args.get("cols") or 800),
                                        int(request.args.get("rows") or 200)))
    except (InstrumentError, ValueError) as exc:
        return err(exc)


@bp.get("/api/sdr/scan/export")
def scan_export():
    """全分辨率 CSV：?start&stop&name=频段名（只用于文件名）。"""
    try:
        name, text = scanner().export_csv(_fnum("start"), _fnum("stop"), request.args.get("name") or "")
    except (InstrumentError, ValueError) as exc:
        return err(exc)
    from urllib.parse import quote
    return Response(text, mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


@bp.post("/api/sdr/scan/reset")
def scan_reset():
    """{which: ["hold","minh","avg","wf"]}，省略为全部。"""
    try:
        return ok(**scanner().reset_traces(body().get("which") or None))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/scan/config")
def scan_config():
    """{start, stop, fft, gain, avg, avg_sweeps}；full=true 或 start / stop 传 null 表示全频段。"""
    d = body()
    try:
        sc = scanner()
        if sc.running:
            raise InstrumentError("扫描中不能改设置，先停止", "busy")
        if d.get("full"):
            d = dict(d, start=None, stop=None)
        st = sc.set_params(d)
        sc.emit_state()
        return ok(**st)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/scan/start")
def scan_start():
    try:
        return ok(**scanner().start(continuous=bool(body().get("continuous"))))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/scan/stop")
def scan_stop():
    try:
        return ok(**scanner().stop())
    except InstrumentError as exc:
        return err(exc)


# -- 收藏频段（data/sdr/bands.json，不需要连接设备） -------------------------
@bp.get("/api/sdr/bands")
def bands_list():
    return ok(bands=plutosdr.load_bands(sdr().data_dir))


@bp.post("/api/sdr/bands")
def bands_save():
    """{name, start, stop, note?}：同名覆盖。"""
    try:
        return ok(bands=plutosdr.save_band(sdr().data_dir, body()))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/bands/delete")
def bands_delete():
    try:
        return ok(bands=plutosdr.delete_band(sdr().data_dir, str(body().get("name") or "")))
    except InstrumentError as exc:
        return err(exc)


# ---------------------------------------------------------------------------
# 矢量网络分析仪
# ---------------------------------------------------------------------------
def vna():
    dev = sdr()
    dev._c()
    return dev.get_vna()


@bp.get("/api/sdr/vna")
def vna_status():
    try:
        v = vna()
        out = {**v.status(), "meta": v.meta()}
        if sdr().conn.get("type") == "sim":
            from instruments.sdrsim import SIM_DUTS
            out["sim_duts"] = SIM_DUTS
            out["sim_dut"] = sdr().sim.dut
        return ok(**out)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/vna/config")
def vna_config():
    d = body()
    try:
        v = vna()
        if d.get("sim_dut") and sdr().conn.get("type") == "sim":
            from instruments.sdrsim import SIM_DUTS
            if d["sim_dut"] not in SIM_DUTS:
                raise InstrumentError("模拟被测件无效", "bad_request")
            sdr().sim.dut = d["sim_dut"]
        if v.running and any(k in d for k in ("start", "stop", "points", "ifbw", "tx_atten", "scale_db", "rx_gain",
                                               "ref_gain", "mode", "ref", "avg")):
            raise InstrumentError("扫频中不能改设置，先停止", "busy")
        st = v.set_params({k: x for k, x in d.items() if k != "sim_dut"})
        v.emit_state()
        return ok(**st)
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/vna/start")
def vna_start():
    """{continuous?: bool, cal?: open|short|load|thru|isolation}：开始扫频（或测一个标准件）。"""
    d = body()
    try:
        return ok(**vna().start(continuous=bool(d.get("continuous")), cal=d.get("cal") or None))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/vna/stop")
def vna_stop():
    try:
        return ok(**vna().stop())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/vna/cal/clear")
def vna_cal_clear():
    d = body()
    try:
        return ok(**vna().clear_cal(d.get("mode") or None, d.get("name") or None))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/vna/trace")
def vna_trace():
    try:
        return ok(**vna().trace())
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/vna/export")
def vna_export():
    try:
        name, text = vna().export(request.args.get("fmt", "touchstone"))
    except InstrumentError as exc:
        return err(exc)
    return Response(text, mimetype="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@bp.post("/api/sdr/watch")
def sdr_watch():
    """双频守候：{on, a: {freq, mode, bw, squelch}, b: {…}, dwell, hang, priority: a|b|null}。"""
    try:
        return ok(**sdr().set_watch(body()))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/sensors")
def sdr_sensors():
    try:
        return ok(sensors=sdr().sensors())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/selftest")
def sdr_selftest():
    d = body()
    try:
        if d.get("loopback"):
            sdr().require_tx()
        return ok(**plutosdr.selftest(sdr(), loopback=bool(d.get("loopback"))))
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/tuning")
def sdr_tuning():
    try:
        return ok(**sdr().tuning_status())
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/tuning")
def sdr_set_tuning():
    d = body()
    try:
        if not d.get("confirm"):
            raise InstrumentError("修改调谐范围会写板子的 U-Boot 环境变量并重启，请确认", "bad_request")
        return ok(**sdr().set_tuning(str(d.get("mode") or "")))
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/sdr/stop")
def sdr_stop():
    try:
        dev = sdr()
        dev.stream_stop()
        return ok()
    except InstrumentError as exc:
        return err(exc)


@bp.get("/api/sdr/stream")
def sdr_stream():
    """连续二进制帧（格式见 instruments/sdrdsp.py）。网页关闭连接后 2 秒内停止接收。"""
    try:
        dev = sdr()
        q = dev.stream_subscribe()
    except InstrumentError as exc:
        return err(exc)

    def gen():
        try:
            while True:
                try:
                    item = q.get(timeout=1.0)
                except queue.Empty:
                    yield frame(FRAME_STAT, b'{"keepalive":1}')
                    continue
                if item is None:
                    yield frame(FRAME_STAT, json.dumps({"stopped": True}).encode())
                    return
                parts = [item]
                size = len(item)
                while size < 256 * 1024:              # 合并积压的帧，减少写次数
                    try:
                        nxt = q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        yield b"".join(parts)
                        return
                    parts.append(nxt)
                    size += len(nxt)
                yield b"".join(parts)
        finally:
            dev.stream_unsubscribe(q)

    return Response(gen(), mimetype="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@bp.get("/api/sdr/usb")
def sdr_usb():
    return ok(usb=plutosdr.find_usb(), console=plutosdr.find_console(), netif=plutosdr.find_netif(),
              disk=plutosdr.find_disk())


# ---------------------------------------------------------------------------
# 网页终端（SSH / 串口）
# ---------------------------------------------------------------------------
@bp.get("/api/term")
def term_list():
    return ok(sessions=terms.list(), console=plutosdr.find_console())


@bp.post("/api/term/open")
def term_open():
    d = body()
    try:
        kind = d.get("kind", "ssh")
        cols, rows = int(d.get("cols") or 100), int(d.get("rows") or 30)
        if kind == "ssh":
            c = sdr().conn
            host = str(d.get("host") or c.get("host") or plutosdr.DEFAULT_HOST).strip()
            if c.get("type") == "sim" and not d.get("host"):
                raise InstrumentError("模拟模式下没有真实设备可登录；可在上方填写其它主机地址", "bad_request")
            s = terms.open_ssh(host, str(d.get("user") or c.get("ssh_user") or "root").strip(),
                               str(d["password"] if d.get("password") is not None else c.get("ssh_password") or ""),
                               int(d.get("port") or 22), cols, rows)
        elif kind == "serial":
            path = str(d.get("path") or plutosdr.find_console() or "").strip()
            if not path:
                raise InstrumentError("没有发现 PlutoSDR 串口控制台（/dev/ttyACM*）", "not_found")
            s = terms.open_serial(path, int(d.get("baud") or 115200))
            s.write(b"\r")                                   # 指南：打开后按一次回车出现 login
        else:
            raise InstrumentError("终端类型只能是 ssh 或 serial", "bad_request")
        return ok(session=s.info())
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.get("/api/term/<sid>/stream")
def term_stream(sid):
    try:
        s = terms.get(sid)
        offset = int(request.args.get("offset", "0"))
    except (InstrumentError, ValueError) as exc:
        return err(exc)

    def gen():
        nonlocal offset
        while True:
            end, data, alive = s.read_since(offset, timeout=15.0)
            if data:
                offset = end
                yield f"event: data\ndata: {json.dumps({'o': end, 'd': base64.b64encode(data).decode()})}\n\n"
            elif not alive:
                yield f"event: exit\ndata: {json.dumps({'text': s.exit_text}, ensure_ascii=False)}\n\n"
                return
            else:
                yield ": ping\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.post("/api/term/<sid>/input")
def term_input(sid):
    try:
        data = body().get("data", "")
        terms.get(sid).write(str(data).encode("utf-8"))
        return ok()
    except InstrumentError as exc:
        return err(exc)


@bp.post("/api/term/<sid>/resize")
def term_resize(sid):
    d = body()
    try:
        terms.get(sid).resize(int(d.get("cols") or 80), int(d.get("rows") or 24))
        return ok()
    except (InstrumentError, ValueError, TypeError) as exc:
        return err(exc)


@bp.post("/api/term/<sid>/close")
def term_close(sid):
    try:
        terms.close(sid)
        return ok()
    except InstrumentError as exc:
        return err(exc)
