"""晶体管 / 二极管直流特性测试（联合测量任务 transistor），只用调试中心现有仪器。

典型接线（NPN，共发射极，发射极接地；PNP / P 沟道把电源反接、信号源输出负电压）：

    基极驱动源（信号源 CHx 直流 / 电源）──Rb──┬── B          集电极电源（电源 / 信号源）──Rc──┬── C
                                              └─ 示波器 C1（基极电压）                     └─ 示波器 C2（集电极电压）
                                                     E ──┬── Re（取样电阻，可为 0）── GND（所有仪器共地）
                                                         └─ 示波器 C3（发射极电压 = Ie·Re）
    集电极电流：电源回读 / 万用表电流档串在集电极 / 取样电阻电压（示波器或万用表）÷ Re

计算：Ib = (驱动源开路电压 − Vb) / (Rb + 源内阻)，信号源内阻 50 Ω，电源 0 Ω
      Vbe = Vb − Ve，Vce = Vc − Ve，Ic 按所选来源，hFE = Ic / Ib
MOSFET 栅极不取电流：Vgs = 栅极驱动电压 − Ve。二极管：阳极接 Rb 后的“基极”节点，阴极接地。

测试：
    output    输出特性：每条曲线固定 Ib（MOSFET 为 Vgs），逐点升高集电极电源，得到 Ic–Vce 曲线族
    transfer  转移特性：集电极电源固定，扫描 Ib（或 Vgs），得到 Ic–Vbe（Id–Vgs）、hFE、gm
    diode     二极管正向特性：驱动源经 Rb 扫描电流，得到 I–V、Vf、理想因子
"""

from __future__ import annotations

import math
import threading
import time

from .base import InstrumentError

DUTS = {"npn": "NPN 三极管", "pnp": "PNP 三极管", "nmos": "N 沟道 MOSFET", "pmos": "P 沟道 MOSFET",
        "diode": "二极管 / PN 结"}
TESTS = {"output": "输出特性", "transfer": "转移特性", "diode": "正向特性"}
AWG_R = 50.0
VT = 0.025852


# ---------------------------------------------------------------------------
# 器件模型与虚拟夹具（模拟模式）
# ---------------------------------------------------------------------------
class DeviceModel:
    """镜像到 N 型后的直流模型。返回 (控制极电流, 输出极电流)。"""

    def __init__(self, dut: str):
        self.dut = dut
        if dut in ("npn", "pnp"):
            self.beta, self.Is, self.va = (180.0, 1e-14, 80.0) if dut == "npn" else (150.0, 2e-14, 60.0)
        elif dut in ("nmos", "pmos"):
            self.vth, self.k, self.lam = (2.1, 0.25, 0.02) if dut == "nmos" else (2.0, 0.15, 0.03)
        else:
            self.Is, self.n = 2e-9, 1.9

    @staticmethod
    def _exp(x):
        return math.exp(min(x, 60.0))

    def currents(self, vc: float, vo: float):
        if self.dut in ("npn", "pnp"):
            ib = self.Is / self.beta * (self._exp(vc / VT) - 1)
            if vo <= 0 or ib <= 0:
                return ib, 0.0
            return ib, self.beta * ib * (1 + vo / self.va) * math.tanh(vo / 0.12)
        if self.dut in ("nmos", "pmos"):
            vov = vc - self.vth
            if vo <= 0:
                return 0.0, 0.0
            if vov <= 0:
                idd = 1e-7 * self._exp(vov / (1.5 * VT)) * (1 - math.exp(-vo / VT))
            elif vo < vov:
                idd = self.k * (vov * vo - vo * vo / 2) * (1 + self.lam * vo)
            else:
                idd = self.k / 2 * vov * vov * (1 + self.lam * vo)
            return 0.0, idd
        return self.Is * (self._exp(vc / (self.n * VT)) - 1), 0.0


def _bisect(f, lo, hi, it=60):
    """f 单调递减，求 f(x)=0。"""
    flo = f(lo)
    if flo <= 0:
        return lo
    if f(hi) >= 0:
        return hi
    for _ in range(it):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


class Fixture:
    """虚拟测试夹具：根据模拟信号源 / 电源的输出求解电路，供模拟示波器、电源、万用表读数。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.model = DeviceModel(cfg["dut"])
        self.sign = -1.0 if cfg["dut"] in ("pnp", "pmos") else 1.0
        self.psu = {"on": False, "vset": 0.0, "iset": 1.0}
        self._cache: dict = {}
        self.lock = threading.Lock()

    def _solve_frame(self, vg, rg, vs, rs):
        m, re, rc = self.model, self.cfg["re"], self.cfg["rc"]
        out = {}

        def inner(vctrl):
            ictl, _ = m.currents(vctrl, 0.0)
            if vs <= 0 or m.dut == "diode":
                return ictl, 0.0, 0.0
            r = rs + rc

            def g(vo):
                _, io = m.currents(vctrl, vo)
                return vs - io * r - vo - (ictl + io) * re
            vo = _bisect(g, 0.0, vs, 50)
            return ictl, m.currents(vctrl, vo)[1], vo

        def f(vctrl):
            ictl, io, _ = inner(vctrl)
            return vg - ictl * rg - vctrl - (ictl + io) * re
        vctrl = _bisect(f, min(vg, 0.0) - 0.2, max(vg, 0.0) + 0.2, 60)
        ictl, io, vo = inner(vctrl)
        ve = (ictl + io) * re
        out.update(vctrl=vctrl, ictl=ictl, io=io, vo=vo, ve=ve, vb=vctrl + ve, vc=vo + ve)
        return out

    def state(self, awg: dict) -> dict:
        """awg：{ch: 通道状态}。返回物理节点电压与电源读数。"""
        c = self.cfg
        s = self.sign

        def src_value(kind):
            if kind == "psu":
                return (self.psu["vset"] if self.psu["on"] else 0.0), 0.0
            st = awg.get(int(kind[-1])) or {}
            v = float(st.get("offset", 0.0)) if st.get("output") else 0.0
            return s * v, AWG_R
        vg, rgs = src_value(c["base_src"])
        vs, rss = src_value(c["coll_src"]) if c["dut"] != "diode" else (0.0, 0.0)
        key = (round(vg, 5), round(vs, 5), round(self.psu["iset"], 5), self.psu["on"])
        with self.lock:
            if key in self._cache:
                return self._cache[key]
        rg = c["rb"] + rgs
        sol = self._solve_frame(vg, rg, vs, rss)
        cc = False
        ilim = self.psu["iset"]
        if self.psu["on"]:                      # 电源限流：降低电源电压直到电流等于限流值
            if c["coll_src"] == "psu" and sol["io"] > ilim:
                vs2 = _bisect(lambda v: ilim - self._solve_frame(vg, rg, v, 0.0)["io"], 0.0, vs, 40)
                sol, vs, cc = self._solve_frame(vg, rg, vs2, 0.0), vs2, True
            elif c["base_src"] == "psu" and sol["ictl"] > ilim:
                vg2 = _bisect(lambda v: ilim - self._solve_frame(v, rg, vs, rss)["ictl"], 0.0, vg, 40)
                sol, vg, cc = self._solve_frame(vg2, rg, vs, rss), vg2, True
        psu_i = sol["io"] if c["coll_src"] == "psu" else sol["ictl"] if c["base_src"] == "psu" else 0.0
        psu_v = vs if c["coll_src"] == "psu" else vg if c["base_src"] == "psu" else 0.0
        res = {"base": s * sol["vb"], "coll": s * sol["vc"], "emit": s * sol["ve"],
               "ic": sol["io"], "ib": sol["ictl"], "psu_v": psu_v, "psu_i": psu_i, "cc": cc}
        with self.lock:
            if len(self._cache) > 256:
                self._cache.clear()
            self._cache[key] = res
        return res

    def scope_node(self, ch: int, awg: dict):
        node = self.cfg.get("scope_map", {}).get(ch)
        return None if node is None else self.state(awg)[node]

    def dmm_value(self, fn: str, awg: dict):
        role = self.cfg.get("dmm_role")
        if not role:
            return None
        st = self.state(awg)
        if role == "ic" and fn == "DCI":
            return st["ic"]
        if role == "shunt" and fn == "DCV":
            return st["emit"]
        if role == "base" and fn == "DCV":
            return st["base"]
        return None


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------
def _f(p, key, default, lo=None, hi=None, name=None):
    v = p.get(key, default)
    try:
        v = float(v)
    except (TypeError, ValueError) as exc:
        raise InstrumentError(f"{name or key}必须是数字", "bad_request") from exc
    if not math.isfinite(v) or (lo is not None and v < lo) or (hi is not None and v > hi):
        raise InstrumentError(f"{name or key}超出范围（{lo:g} ~ {hi:g}）", "bad_request")
    return v


def _pts(a, b, n, log):
    n = int(n)
    if n <= 1:
        return [a]
    if log:
        if a <= 0 or b <= 0:
            raise InstrumentError("对数扫描的起止值必须大于 0", "bad_request")
        return [a * (b / a) ** (i / (n - 1)) for i in range(n)]
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def parse(p: dict) -> dict:
    dut = p.get("dut", "npn")
    if dut not in DUTS:
        raise InstrumentError("器件类型无效", "bad_request")
    test = "diode" if dut == "diode" else p.get("test", "output")
    if test not in ("output", "transfer"):
        if dut != "diode":
            raise InstrumentError("测试类型无效", "bad_request")
    mos = dut in ("nmos", "pmos")
    bjt = dut in ("npn", "pnp")
    srcs = ("awg1", "awg2", "psu")
    base_src = p.get("base_src", "awg1")
    coll_src = p.get("coll_src", "psu")
    if base_src not in srcs or coll_src not in srcs:
        raise InstrumentError("驱动源只能是 信号源 CH1 / CH2 或 电源", "bad_request")
    if dut != "diode" and base_src == coll_src:
        raise InstrumentError("基极（栅极）驱动与集电极（漏极）电源不能是同一台仪器的同一通道", "bad_request")
    c = {
        "dut": dut, "test": test, "base_src": base_src, "coll_src": coll_src,
        "rb": _f(p, "rb", 10e3 if not mos else 100.0, 0, 10e6, "基极电阻 Rb"),
        "re": _f(p, "re", 0.0, 0, 10e3, "取样电阻 Re"),
        "rc": _f(p, "rc", 0.0, 0, 100e3, "集电极电阻 Rc"),
        "ch_base": int(_f(p, "ch_base", 1, 0, 4, "基极示波器通道")),
        "ch_coll": int(_f(p, "ch_coll", 2, 0, 4, "集电极示波器通道")),
        "ch_emit": int(_f(p, "ch_emit", 0, 0, 4, "发射极示波器通道")),
        "vb_src": p.get("vb_src", "scope"),
        "ic_src": p.get("ic_src", "psu"),
        "i_max": _f(p, "i_max", 0.1, 1e-4, 6.0, "最大电流"),
        "p_max": _f(p, "p_max", 0.5, 0.001, 120.0, "最大功耗"),
        "settle": _f(p, "settle", 0.4, 0.05, 30.0, "稳定时间"),
        "output_off": bool(p.get("output_off", True)),
        "id_th": _f(p, "id_th", 1e-3, 1e-7, 1.0, "阈值电流"),
        "vf_max": _f(p, "vf_max", 2.0, 0.3, 10.0, "最大正向压降"),
    }
    if dut == "diode":                        # 二极管只用驱动源 + 电压测量
        c.update(ic_src="none", ch_coll=0, coll_src="none")
    if bjt and c["rb"] < 100:
        raise InstrumentError("三极管基极电阻 Rb 至少 100 Ω（用来算基极电流并限流）", "bad_request")
    if dut == "diode" and c["rb"] < 10:
        raise InstrumentError("二极管串联电阻 Rb 至少 10 Ω", "bad_request")
    if c["vb_src"] not in ("scope", "dmm"):
        raise InstrumentError("基极电压来源无效", "bad_request")
    if c["ic_src"] not in ("psu", "dmm", "scope_shunt", "dmm_shunt", "none"):
        raise InstrumentError("集电极电流来源无效", "bad_request")
    if c["ic_src"] == "psu" and coll_src != "psu" and dut != "diode":
        raise InstrumentError("集电极电流用电源回读时，集电极必须由电源供电", "bad_request")
    if c["ic_src"] in ("scope_shunt", "dmm_shunt") and c["re"] <= 0:
        raise InstrumentError("用取样电阻测电流时 Re 必须大于 0", "bad_request")
    if c["ic_src"] == "scope_shunt" and not c["ch_emit"]:
        raise InstrumentError("用示波器测取样电阻电压时，请选择发射极通道", "bad_request")
    if (bjt or dut == "diode") and c["vb_src"] == "scope" and not c["ch_base"]:
        raise InstrumentError("请选择测基极（阳极）电压的示波器通道", "bad_request")
    chs = [x for x in (c["ch_base"] if c["vb_src"] == "scope" else 0, c["ch_coll"], c["ch_emit"]) if x]
    if len(set(chs)) != len(chs):
        raise InstrumentError("示波器通道不能重复", "bad_request")
    dmm_roles = [r for r, used in (("base", c["vb_src"] == "dmm"), ("ic", c["ic_src"] == "dmm"),
                                   ("shunt", c["ic_src"] == "dmm_shunt")) if used]
    if len(dmm_roles) > 1:
        raise InstrumentError("万用表只能测一个量", "bad_request")
    c["dmm_role"] = dmm_roles[0] if dmm_roles else None
    vmax_src = lambda s: 10.0 if s.startswith("awg") else 36.0 if s == "psu" else 0.0   # noqa: E731
    if test == "output":
        c["sweep"] = _pts(_f(p, "v_start", 0.0, 0, vmax_src(coll_src), "起始电压"),
                          _f(p, "v_stop", 10.0, 0, vmax_src(coll_src), "终止电压"),
                          _f(p, "v_points", 21, 2, 200, "电压点数"), False)
        if bjt:
            c["steps"] = _pts(_f(p, "s_start", 10e-6, 1e-9, 0.1, "起始 Ib"), _f(p, "s_stop", 50e-6, 1e-9, 0.1, "终止 Ib"),
                              _f(p, "s_count", 5, 1, 12, "曲线条数"), False)
        else:
            c["steps"] = _pts(_f(p, "s_start", 2.5, 0, 10, "起始 Vgs"), _f(p, "s_stop", 4.0, 0, 10, "终止 Vgs"),
                              _f(p, "s_count", 5, 1, 12, "曲线条数"), False)
    else:
        log = p.get("spacing", "log" if not mos else "lin") == "log"
        if bjt or dut == "diode":
            c["sweep"] = _pts(_f(p, "x_start", 1e-6, 1e-9, 1.0, "起始电流"), _f(p, "x_stop", 500e-6, 1e-9, 1.0, "终止电流"),
                              _f(p, "x_points", 21, 2, 200, "点数"), log)
        else:
            c["sweep"] = _pts(_f(p, "x_start", 0.0, 0, 10, "起始 Vgs"), _f(p, "x_stop", 5.0, 0, 10, "终止 Vgs"),
                              _f(p, "x_points", 26, 2, 200, "点数"), log)
        c["v_fixed"] = _f(p, "v_fixed", 5.0, 0, vmax_src(coll_src), "固定集电极电压") if dut != "diode" else 0.0
    if base_src.startswith("awg"):
        vmax_b = 10.0
        if bjt and c["test"] == "output" and max(c["steps"]) * (c["rb"] + AWG_R) + 0.8 > vmax_b:
            raise InstrumentError(f"Ib 最大 {max(c['steps']) * 1e6:g} µA 时信号源需要输出超过 10 V，请减小 Rb 或 Ib", "bad_request")
    c["scope_map"] = {k: v for k, v in ((c["ch_base"] if c["vb_src"] == "scope" else 0, "base"),
                                        (c["ch_coll"], "coll"), (c["ch_emit"], "emit")) if k}
    return c


def devices_for(c: dict) -> list:
    devs = set()
    for s in (c["base_src"], c["coll_src"] if c["dut"] != "diode" else None):
        if s:
            devs.add("psu" if s == "psu" else "awg")
    if c["scope_map"]:
        devs.add("scope")
    if c["dmm_role"]:
        devs.add("dmm")
    if c["ic_src"] == "psu" and c["dut"] != "diode":
        devs.add("psu")
    return sorted(devs)


def columns_for(c: dict) -> tuple[list, str, dict, str]:
    mos = c["dut"] in ("nmos", "pmos")
    pfx = "|" if c["dut"] in ("pnp", "pmos") else ""
    sfx = "|" if pfx else ""
    if c["dut"] == "diode":
        cols = [{"key": "vd", "label": "Vf", "unit": "V"}, {"key": "id", "label": "If", "unit": "A"},
                {"key": "vg", "label": "驱动电压", "unit": "V"}]
        return cols, "vd", {"y": ["id"], "ylog": True}, "二极管正向特性"
    vb, vo, io, ic = ("Vgs", "Vds", "Id", "id") if mos else ("Vbe", "Vce", "Ic", "ic")
    cols = [{"key": "step", "label": "阶梯（Vgs）" if mos else "阶梯（Ib）", "unit": "V" if mos else "A"},
            {"key": "vce", "label": f"{pfx}{vo}{sfx}", "unit": "V"},
            {"key": "ic", "label": f"{pfx}{io}{sfx}", "unit": "A"},
            {"key": "vbe", "label": f"{pfx}{vb}{sfx}", "unit": "V"}]
    if not mos:
        cols += [{"key": "ib", "label": f"{pfx}Ib{sfx}", "unit": "A"}, {"key": "hfe", "label": "hFE", "unit": ""}]
    else:
        cols += [{"key": "gm", "label": "gm", "unit": "S"}]
    cols += [{"key": "p", "label": "耗散功率", "unit": "W"}, {"key": "vs", "label": "电源电压", "unit": "V"}]
    if c["test"] == "output":
        return cols, "vce", {"y": ["ic"], "group": "step"}, f"{DUTS[c['dut']]} 输出特性"
    plot = {"y": ["ic"], "ylog": not mos, "y2": [] if mos else ["hfe"]}
    return cols, "vbe", plot, f"{DUTS[c['dut']]} 转移特性"


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------
class Session:
    """一次测试中对仪器的操作。runner 提供 _need / _sleep / _msg / _add_point / _stop。"""

    def __init__(self, runner, c: dict):
        self.r, self.c = runner, c
        self.s = -1.0 if c["dut"] in ("pnp", "pmos") else 1.0
        self.sets = {"base": 0.0, "coll": 0.0}
        self.psu_status = None

    # -- 驱动源 -------------------------------------------------------------
    def _src(self, which):
        return self.c["base_src"] if which == "base" else self.c["coll_src"]

    def set_src(self, which: str, v: float):
        """v 为镜像到 N 型后的正值。信号源输出 s·v，电源（P 型时反接）输出 v。"""
        src = self._src(which)
        if src == "psu":
            v = min(max(v, 0.0), 36.0)
            self.r._need("psu").write_setpoints(v, None)
        else:
            v = min(max(v, -10.0 if self.s > 0 else 0.0), 10.0)
            self.r._need("awg").set_param_fast(int(src[-1]), "offset", round(self.s * v, 4))
        self.sets[which] = v

    def src_r(self, which):
        return 0.0 if self._src(which) == "psu" else AWG_R

    def setup(self):
        c = self.c
        used = {self.c["base_src"]} | ({c["coll_src"]} if c["dut"] != "diode" else set())
        if "psu" in used:
            psu = self.r._need("psu")
            psu.set_output(False)
            limit = c["i_max"] if c["coll_src"] == "psu" and c["dut"] != "diode" else \
                min(c["i_max"], 0.1 if c["dut"] != "diode" else c["i_max"])
            psu.write_setpoints(0.0, limit)
            psu.set_output(True)
        for src in used:
            if src.startswith("awg"):
                self.r._need("awg").set_channel(int(src[-1]), {"func": "DC", "load": "INF", "offset": 0.0, "output": True})
        if c["scope_map"]:
            scope = self.r._need("scope")
            from .sds800x import VDIV_STEPS
            from .joint import step_at_least
            ch_cfg = {}
            bmax = {"npn": 1.0, "pnp": 1.0, "diode": c["vf_max"]}.get(c["dut"], max(c.get("steps") or c["sweep"]) + 0.5)
            emax = c["i_max"] * c["re"] * 1.1
            vmax = {"base": bmax + emax,
                    "coll": (max(c["sweep"]) if c["test"] == "output" else c.get("v_fixed", 0.0)) + emax + 0.5,
                    "emit": max(emax, 0.01)}
            for ch, node in c["scope_map"].items():
                vdiv = step_at_least(vmax[node] / 6.5, VDIV_STEPS)
                ch_cfg[str(ch)] = {"on": True, "coupling": "DC", "scale": vdiv, "offset": -3 * vdiv * self.s}
            scope.apply({"channels": ch_cfg, "timebase": {"scale": 1e-3}, "trigger": {"mode": "AUTO"}})
        if c["dmm_role"]:
            self.r._need("dmm").set_function("DCI" if c["dmm_role"] == "ic" else "DCV")

    def teardown(self):
        c = self.c
        used = {c["base_src"]} | ({c["coll_src"]} if c["dut"] != "diode" else set())
        for src in used:
            try:
                if src == "psu":
                    psu = self.r.center.get("psu")
                    if psu.online:
                        psu.write_setpoints(0.0, None)
                        if c["output_off"]:
                            psu.set_output(False)
                else:
                    awg = self.r.center.get("awg")
                    if awg.online:
                        awg.set_channel(int(src[-1]), {"offset": 0.0, **({"output": False} if c["output_off"] else {})})
            except InstrumentError:
                pass

    # -- 测量 -------------------------------------------------------------
    def measure(self) -> dict:
        c, s = self.c, self.s
        nodes = {}
        if c["scope_map"]:
            wave = self.r._need("scope").fetch_waveforms(sorted(c["scope_map"]), 2000)
            for ch, node in c["scope_map"].items():
                e = wave["channels"].get(str(ch))
                if not e or e.get("measure", {}).get("mean") is None:
                    raise InstrumentError(f"示波器 C{ch} 没有读到波形", "io_error")
                nodes[node] = s * e["measure"]["mean"]
        dmm_v = None
        if c["dmm_role"]:
            dmm_v = abs(self.r._need("dmm").measure(count=2, timeout=10.0)["value"])
        st = None
        if "psu" in (c["base_src"], c["coll_src"]):
            st = self.r._need("psu").read_status()
        vb = nodes.get("base") if c["vb_src"] == "scope" else dmm_v
        mos = c["dut"] in ("nmos", "pmos")
        rg = c["rb"] + self.src_r("base")
        vg = self.sets["base"]
        if c["base_src"] == "psu" and st:
            vg = st["vout"]
        ib = 0.0 if mos else ((vg - vb) / rg if vb is not None else None)
        if c["ic_src"] == "none":
            ic = 0.0
        elif c["ic_src"] == "psu":
            ic = st["iout"] if st and c["dut"] != "diode" else None
        elif c["ic_src"] == "dmm":
            ic = dmm_v
        elif c["ic_src"] == "scope_shunt":
            ic = nodes["emit"] / c["re"] - (ib or 0.0)
        else:
            ic = dmm_v / c["re"] - (ib or 0.0)
        ve = nodes.get("emit")
        if ve is None:
            ve = ((ib or 0.0) + (ic or 0.0)) * c["re"]
        if "coll" in nodes:
            vce = nodes["coll"] - ve
        elif c["dut"] != "diode":
            vs = st["vout"] if c["coll_src"] == "psu" and st else self.sets["coll"] - (ic or 0) * AWG_R
            vce = vs - (ic or 0.0) * c["rc"] - ve
        else:
            vce = None
        if mos:
            vbe = (nodes["base"] if "base" in nodes else vg) - ve
        else:
            vbe = vb - ve if vb is not None else None
        out = {"vbe": vbe, "ib": ib, "ic": ic, "vce": vce, "ve": ve, "vb": vb,
               "vs": (st["vout"] if st and c["coll_src"] == "psu" else self.sets["coll"]),
               "cc": bool(st and st.get("mode") == "CC"), "protect": st.get("protect") if st else 0}
        if ic is not None and vce is not None:
            out["p"] = max(0.0, ic * vce)
        if not mos and ib and ib > 1e-9 and ic is not None and ic > 0 and vce is not None and vce > 0.05:
            out["hfe"] = ic / ib
        return out

    def settle(self) -> bool:
        return self.r._sleep(self.c["settle"])

    def drive_ib(self, target: float, est_vbe: float, est_ic: float, tries: int = 3) -> dict | None:
        """调节基极驱动电压使 Ib ≈ target（每次按测得的 Vb 修正）。"""
        c = self.c
        rg = c["rb"] + self.src_r("base")
        vg = est_vbe + target * rg + (target + est_ic) * c["re"]
        m = None
        for k in range(tries):
            self.set_src("base", vg)
            if not self.settle():
                return None
            m = self.measure()
            if m["ib"] is None or abs(m["ib"] - target) <= max(0.02 * target, 2e-9) or k == tries - 1:
                break
            ib = max(m["ib"], 1e-9)
            r_in = rg + VT / ib + (1 + (m.get("hfe") or 0)) * c["re"]      # Rb + rπ + (β+1)·Re
            vg += (target - m["ib"]) * r_in
        return m


def run(runner, c: dict):
    ses = Session(runner, c)
    mos = c["dut"] in ("nmos", "pmos")
    try:
        runner._msg("配置仪器…")
        ses.setup()
        if c["test"] == "output":
            _run_output(runner, ses, c, mos)
        elif c["test"] == "transfer":
            _run_transfer(runner, ses, c, mos)
        else:
            _run_diode(runner, ses, c)
    finally:
        ses.teardown()
    runner.task["summary"] = summarize(c, runner.task["points"])


def _limit_note(c, m) -> str | None:
    if m.get("protect"):
        return "电源进入保护"
    if m.get("cc"):
        return "电源限流（达到最大电流）"
    if m.get("ic") is not None and m["ic"] > c["i_max"] * 1.02:
        return "超过最大电流"
    if m.get("p") is not None and m["p"] > c["p_max"]:
        return "超过最大功耗"
    return None


def _run_output(runner, ses, c, mos):
    est_vbe, est_ic = 0.65, 0.0
    for si, step in enumerate(c["steps"]):
        if runner._stop.is_set():
            return
        ses.set_src("coll", c["sweep"][0])
        label = f"{step:.3g} V" if mos else f"{step * 1e6:.3g} µA"
        runner._msg(f"曲线 {si + 1}/{len(c['steps'])}：{'Vgs' if mos else 'Ib'} = {label}")
        if mos:
            ses.set_src("base", step)
        for vi, v in enumerate(c["sweep"]):
            if runner._stop.is_set():
                return
            ses.set_src("coll", v)
            if mos or (c["re"] == 0 and vi > 0):
                if not ses.settle():
                    return
                m = ses.measure()
                if not mos and m["ib"] and abs(m["ib"] - step) > 0.05 * step:
                    m = ses.drive_ib(step, m["vbe"] or est_vbe, m["ic"] or est_ic, 2)
            else:
                m = ses.drive_ib(step, est_vbe, est_ic)
            if m is None:
                return
            if mos and c["re"] and m["vbe"] is not None and abs(m["vbe"] - step) > 0.02:
                ses.set_src("base", ses.sets["base"] + (step - m["vbe"]))          # 补偿源极取样电阻压降
                if not ses.settle():
                    return
                m = ses.measure()
            est_vbe, est_ic = (m["vbe"] or est_vbe), (m["ic"] or 0.0)
            note = _limit_note(c, m)
            runner._add_point(_point(m, step, note))
            if note:
                runner._msg(f"曲线 {si + 1}：{note}，本条提前结束")
                break
        ses.set_src("coll", c["sweep"][0])
    _fill_total(runner)


def _run_transfer(runner, ses, c, mos):
    ses.set_src("coll", c["v_fixed"])
    est_vbe, est_ic = 0.6, 0.0
    prev = None
    for i, x in enumerate(c["sweep"]):
        if runner._stop.is_set():
            return
        runner._msg(f"{i + 1}/{len(c['sweep'])}：{'Vgs' if mos else 'Ib'} = {x:.3g}{' V' if mos else ' A'}")
        if mos:
            ses.set_src("base", x)
            if not ses.settle():
                return
            m = ses.measure()
            if c["re"] and m["vbe"] is not None and abs(m["vbe"] - x) > 0.02:
                ses.set_src("base", ses.sets["base"] + (x - m["vbe"]))
                if not ses.settle():
                    return
                m = ses.measure()
            if prev and m["ic"] is not None and m["vbe"] is not None and abs(m["vbe"] - prev["vbe"]) > 1e-4:
                m["gm"] = (m["ic"] - prev["ic"]) / (m["vbe"] - prev["vbe"])
        else:
            m = ses.drive_ib(x, est_vbe, est_ic)
            if m is None:
                return
            est_vbe, est_ic = (m["vbe"] or est_vbe), (m["ic"] or 0.0)
        prev = m
        note = _limit_note(c, m)
        runner._add_point(_point(m, x, note))
        if note:
            runner._msg(f"{note}，提前结束")
            break
    _fill_total(runner)


def _run_diode(runner, ses, c):
    rg = c["rb"] + ses.src_r("base")
    vmax = 10.0 if c["base_src"].startswith("awg") else 36.0
    est_vd = 0.6
    for i, target in enumerate(c["sweep"]):
        if runner._stop.is_set():
            return
        vg = est_vd + target * rg
        if vg > vmax:
            runner._msg(f"驱动电压需超过 {vmax:g} V，扫描到 {target:.3g} A 为止")
            break
        runner._msg(f"{i + 1}/{len(c['sweep'])}：If ≈ {target:.3g} A")
        m = None
        for _ in range(4):
            ses.set_src("base", vg)
            if not ses.settle():
                return
            m = ses.measure()
            if m["ib"] is None or abs(m["ib"] - target) < 0.03 * target:
                break
            i = max(m["ib"], 1e-9)
            vg = min(vmax, max(0.0, vg + (target - m["ib"]) * (rg + 0.045 / i)))   # Rb + 二极管动态电阻
        est_vd = m["vbe"] if m["vbe"] is not None else est_vd
        note = _limit_note(c, {"ic": m["ib"], "p": (m["ib"] or 0) * (m["vbe"] or 0), "cc": m["cc"],
                               "protect": m["protect"]})
        runner._add_point({"vd": _r(m["vbe"]), "id": _r(m["ib"]), "vg": _r(ses.sets["base"]), **({"note": note} if note else {})})
        if note:
            break
    _fill_total(runner)


def _r(v, n=7):
    return None if v is None else float(f"{v:.{n}g}")


def _point(m, step, note):
    p = {"step": _r(step, 5), "vce": _r(m["vce"]), "ic": _r(m["ic"]), "vbe": _r(m["vbe"]), "ib": _r(m["ib"]),
         "hfe": _r(m.get("hfe"), 5), "gm": _r(m.get("gm"), 5), "p": _r(m.get("p"), 5), "vs": _r(m["vs"], 5)}
    p = {k: v for k, v in p.items() if v is not None}
    if note:
        p["note"] = note
    return p


def _fill_total(runner):
    with runner.lock:
        runner.task["total"] = max(runner.task["done"], 1)


# ---------------------------------------------------------------------------
# 参数提取
# ---------------------------------------------------------------------------
def _interp_x(pts, ykey, xkey, level, log=False):
    """在 y 穿过 level 处线性（或对数）插值 x。"""
    for a, b in zip(pts, pts[1:]):
        ya, yb = a.get(ykey), b.get(ykey)
        if ya is None or yb is None or a.get(xkey) is None or b.get(xkey) is None:
            continue
        if (ya - level) * (yb - level) <= 0 and ya != yb:
            if log and ya > 0 and yb > 0 and level > 0:
                t = (math.log(level) - math.log(ya)) / (math.log(yb) - math.log(ya))
            else:
                t = (level - ya) / (yb - ya)
            return a[xkey] + t * (b[xkey] - a[xkey])
    return None


def _linfit(xs, ys):
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    k = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return k, my - k * mx


def summarize(c: dict, pts: list) -> list:
    out = []

    def add(label, v, unit="", fmt=None):
        if v is not None and math.isfinite(v):
            out.append({"label": label, "value": v, "unit": unit, "text": fmt(v) if fmt else None})

    mos = c["dut"] in ("nmos", "pmos")
    good = [p for p in pts if not p.get("note")]
    if c["dut"] == "diode":
        for lvl in (100e-6, 1e-3, 10e-3):
            add(f"Vf @ {lvl * 1e3:g} mA", _interp_x(pts, "id", "vd", lvl, True), "V")
        fit = [(p["vd"], math.log(p["id"])) for p in good if p.get("id", 0) > 1e-6 and p.get("vd") is not None]
        fit = fit[: max(2, len(fit) * 2 // 3)]               # 取中低电流段，避开串联电阻影响
        r = _linfit([a for a, _ in fit], [b for _, b in fit])
        if r and r[0] > 0:
            add("理想因子 n", 1 / (r[0] * VT))
            add("饱和电流 Is", math.exp(r[1]), "A")
        hi = [p for p in good if p.get("id")][-3:]
        r2 = _linfit([p["id"] for p in hi], [p["vd"] for p in hi]) if len(hi) >= 2 else None
        if r2 and r2[0] > 0:
            add("大电流段动态电阻", r2[0], "Ω")
        return out
    if c["test"] == "output":
        steps = sorted({p["step"] for p in pts if "step" in p})
        vas, ron = [], None
        for st in steps:
            curve = [p for p in good if p.get("step") == st and p.get("vce") is not None and p.get("ic") is not None]
            act = [p for p in curve if p["vce"] > max(1.0, 0.3 * max(q["vce"] for q in curve))] if curve else []
            if len(act) >= 3:
                r = _linfit([p["vce"] for p in act], [p["ic"] for p in act])
                if r and r[0] > 0 and r[1] > 0:
                    vas.append(r[1] / r[0])
            if mos and st == steps[-1]:
                low = [p for p in curve if 0 < p["vce"] < 0.3 * max(q["vce"] for q in curve)][:4]
                r = _linfit([p["ic"] for p in low], [p["vce"] for p in low]) if len(low) >= 2 else None
                ron = r[0] if r and r[0] > 0 else None
            if not mos and curve:
                mid = [p for p in curve if p.get("hfe")]
                if mid:
                    p = mid[len(mid) // 2]
                    add(f"hFE（Ib={st * 1e6:.3g} µA, Vce={p['vce']:.2f} V）", p["hfe"])
        if vas:
            add("厄利电压 VA（平均）", sum(vas) / len(vas), "V")
        if mos:
            add(f"导通电阻 Rds(on)（Vgs={steps[-1]:.3g} V，线性区）" if steps else "导通电阻", ron, "Ω")
            if steps:
                last = [p for p in good if p.get("step") == steps[-1] and p.get("ic") is not None]
                if last:
                    add(f"最大 Id（Vgs={steps[-1]:.3g} V）", max(p["ic"] for p in last), "A")
        else:
            knees = []
            for st in steps:
                curve = sorted((p for p in good if p.get("step") == st and p.get("vce") is not None
                                and p.get("ic") is not None), key=lambda p: p["vce"])
                if len(curve) >= 3:
                    k = _interp_x(curve, "ic", "vce", 0.9 * curve[-1]["ic"])
                    if k is not None:
                        knees.append(k)
            if knees:
                add("临界饱和 Vce（Ic 达到放大区 90%，取各曲线最大）", max(knees), "V")
        return out
    # transfer
    if mos:
        add(f"阈值电压 Vth（Id = {c['id_th'] * 1e3:g} mA）", _interp_x(pts, "ic", "vbe", c["id_th"], True), "V")
        gms = [p["gm"] for p in good if p.get("gm") is not None]
        if gms:
            add("最大跨导 gm", max(gms), "S")
        ids = [p for p in good if p.get("ic") is not None and p.get("vbe") is not None]
        hi = [p for p in ids if p["ic"] > 2 * c["id_th"]]
        if len(hi) >= 3:                           # 平方律拟合：√Id = √(k/2)(Vgs − Vth)
            r = _linfit([p["vbe"] for p in hi], [math.sqrt(p["ic"]) for p in hi])
            if r and r[0] > 0:
                add("平方律拟合 Vth", -r[1] / r[0], "V")
                add("平方律拟合 k（= μCox·W/L）", 2 * r[0] ** 2, "A/V²")
    else:
        for lvl in (100e-6, 1e-3, 10e-3):
            add(f"Vbe @ Ic = {lvl * 1e3:g} mA", _interp_x(pts, "ic", "vbe", lvl, True), "V")
        h = [p for p in good if p.get("hfe")]
        if h:
            best = max(h, key=lambda p: p["hfe"])
            add(f"最大 hFE（Ic = {best['ic'] * 1e3:.3g} mA）", best["hfe"])
            for lvl in (1e-3, 10e-3):
                add(f"hFE @ Ic = {lvl * 1e3:g} mA", _interp_y_at(h, "ic", "hfe", lvl))
        fit = [(p["vbe"], math.log(p["ic"])) for p in good if p.get("ic", 0) > 1e-6 and p.get("vbe") is not None][:8]
        r = _linfit([a for a, _ in fit], [b for _, b in fit])
        if r and r[0] > 0:
            add("Vbe 斜率（每十倍 Ic）", math.log(10) / r[0] * 1e3, "mV")
    return out


def _interp_y_at(pts, xkey, ykey, x):
    s = sorted((p for p in pts if p.get(xkey) is not None and p.get(ykey) is not None), key=lambda p: p[xkey])
    for a, b in zip(s, s[1:]):
        if a[xkey] <= x <= b[xkey] and b[xkey] != a[xkey]:
            return a[ykey] + (x - a[xkey]) / (b[xkey] - a[xkey]) * (b[ykey] - a[ykey])
    return None
