"""查找并加载 sigrok / DSView 协议解码器包。

每个解码器目录（含 __init__.py，导出 Decoder 类）以独立包名 `_srdpd.<目录名>` 导入，
包内的相对导入（from .pd import Decoder、from .lists import *）正常工作；
`common` 辅助包注册为顶层模块 `common`，满足 `from common.srdhelper import ...`。
任何一个解码器导入失败只会被跳过并记录原因，不影响其它解码器。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import re
import sys
import threading
import types
from pathlib import Path

from . import sigrokdecode as _srd

LOG = logging.getLogger("srd")

PROJECT_DIR = Path(__file__).resolve().parents[2]
CANDIDATE_DIRS = [
    PROJECT_DIR / "third_party" / "DSView" / "libsigrokdecode4DSL" / "decoders",
    Path("/usr/share/libsigrokdecode/decoders"),
    Path("/usr/local/share/libsigrokdecode/decoders"),
]

_lock = threading.Lock()
_registry: dict | None = None     # id → entry
_failed: dict = {}                # 目录名 → 原因
_source_dir: Path | None = None


def decoders_dir() -> Path | None:
    env = os.environ.get("SRD_DECODERS_DIR", "").strip()
    dirs = ([Path(env)] if env else []) + CANDIDATE_DIRS
    for d in dirs:
        if d.is_dir() and any((d / x / "__init__.py").exists() for x in ("uart", "1-uart", "0-uart", "i2c")):
            return d
    return None


def _tuple(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def _channels(cls, attr):
    out = []
    for ch in _tuple(getattr(cls, attr, ())):
        if isinstance(ch, dict):
            out.append({"id": str(ch.get("id", "")), "name": str(ch.get("name", ch.get("id", ""))),
                        "desc": str(ch.get("desc", ""))})
    return out


def _jsonable(v):
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, bytes):
        return v.hex()
    return str(v)


def _annotations(cls):
    """支持标准 (id, desc) 与 DSView 的 (类型码, id, desc) 两种写法。"""
    out = []
    for a in _tuple(getattr(cls, "annotations", ())):
        a = list(a)
        if len(a) == 3:
            out.append({"type": str(a[0]), "id": str(a[1]), "desc": str(a[2])})
        elif len(a) == 2:
            out.append({"type": "", "id": str(a[0]), "desc": str(a[1])})
    return out


def _rows(cls, anns):
    rows = []
    used = set()
    for r in _tuple(getattr(cls, "annotation_rows", ())):
        r = list(r)
        if len(r) >= 3:
            idx = [int(i) for i in _tuple(r[2]) if isinstance(i, int) and 0 <= i < len(anns)]
            used.update(idx)
            rows.append({"id": str(r[0]), "desc": str(r[1]), "anns": idx})
    # 没有归入任何行的注解类：每类单独一行（与 DSView 行为一致）
    for i, a in enumerate(anns):
        if i not in used:
            rows.append({"id": a["id"], "desc": a["desc"], "anns": [i]})
    return rows


def _meta(cls, dirname: str) -> dict:
    anns = _annotations(cls)
    opts = []
    for o in _tuple(getattr(cls, "options", ())):
        if isinstance(o, dict) and "id" in o:
            opts.append({"id": str(o["id"]), "desc": str(o.get("desc", o["id"])),
                         "default": _jsonable(o.get("default")),
                         "values": _jsonable(list(o["values"])) if o.get("values") else None})
    return {
        "id": str(getattr(cls, "id", dirname)),
        "dir": dirname,
        "name": str(getattr(cls, "name", dirname)),
        "longname": str(getattr(cls, "longname", "")),
        "desc": str(getattr(cls, "desc", "")),
        "license": str(getattr(cls, "license", "")),
        "inputs": [str(x) for x in _tuple(getattr(cls, "inputs", ["logic"]))],
        "outputs": [str(x) for x in _tuple(getattr(cls, "outputs", []))],
        "tags": [str(x) for x in _tuple(getattr(cls, "tags", []))],
        "channels": _channels(cls, "channels"),
        "optional_channels": _channels(cls, "optional_channels"),
        "options": opts,
        "annotations": [[a["id"], a["desc"]] for a in anns],
        "annotation_types": [a["type"] for a in anns],
        "annotation_rows": [[r["id"], r["desc"], r["anns"]] for r in _rows(cls, anns)],
        "binary": [[str(b[0]), str(b[1])] for b in _tuple(getattr(cls, "binary", ())) if len(b) >= 2],
    }


def _install_runtime(src: Path):
    """注册 sigrokdecode 与 common 模块、解码器包的父包。"""
    sys.modules["sigrokdecode"] = _srd
    if "_srdpd" not in sys.modules:
        parent = types.ModuleType("_srdpd")
        parent.__path__ = []
        sys.modules["_srdpd"] = parent
    common = src / "common"
    if (common / "__init__.py").exists():
        cur = sys.modules.get("common")
        if cur is None or getattr(cur, "__file__", "") != str(common / "__init__.py"):
            spec = importlib.util.spec_from_file_location(
                "common", common / "__init__.py", submodule_search_locations=[str(common)])
            mod = importlib.util.module_from_spec(spec)
            sys.modules["common"] = mod
            spec.loader.exec_module(mod)


def _load_one(src: Path, dirname: str):
    safe = re.sub(r"\W", "_", dirname)
    name = f"_srdpd.p_{safe}"
    path = src / dirname
    spec = importlib.util.spec_from_file_location(name, path / "__init__.py",
                                                  submodule_search_locations=[str(path)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    cls = getattr(mod, "Decoder", None)
    if cls is None or not isinstance(cls, type) or not issubclass(cls, _srd.Decoder):
        raise ImportError("包内没有 Decoder 类")
    if int(getattr(cls, "api_version", 3)) != 3:
        raise ImportError(f"不支持的 api_version {getattr(cls, 'api_version', '?')}")
    return cls


def load(force: bool = False) -> dict:
    """加载（或返回已加载的）全部解码器。"""
    global _registry, _source_dir
    with _lock:
        if _registry is not None and not force:
            return _registry
        reg: dict = {}
        _failed.clear()
        src = decoders_dir()
        _source_dir = src
        if src is None:
            _registry = reg
            return reg
        _install_runtime(src)
        for entry in sorted(os.listdir(src)):
            p = src / entry
            if entry == "common" or entry.startswith((".", "_")) or not (p / "__init__.py").exists():
                continue
            try:
                cls = _load_one(src, entry)
                meta = _meta(cls, entry)
            except BaseException as exc:  # noqa: BLE001 —— 任何导入错误都只跳过这一个
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                _failed[entry] = f"{type(exc).__name__}: {exc}"
                continue
            if meta["id"] in reg:
                _failed[entry] = f"id 重复：{meta['id']}"
                continue
            reg[meta["id"]] = {"cls": cls, "meta": meta}
        _registry = reg
        LOG.info("协议解码器：从 %s 加载 %d 个，跳过 %d 个", src, len(reg), len(_failed))
        return reg


def failed() -> dict:
    load()
    return dict(_failed)


def source_dir() -> Path | None:
    load()
    return _source_dir
