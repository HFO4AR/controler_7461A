#!/usr/bin/env python3
"""从 DSView 的中文翻译（DSView/lang/cn/dec/*.json，GPLv3）生成 instruments/srd/zh.json。

解码器的通道、选项带有 'idn' 字段（例如 dec_1uart_opt_format），翻译文件里按这个 id 给出中文。
用法：python3 tools/gen_srd_zh.py <DSView 源码目录>
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

src = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "third_party" / "DSView")
trans = {}
for f in sorted((src / "lang" / "cn" / "dec").glob("*.json")):
    for e in json.loads(f.read_text(encoding="utf-8")):
        trans[e["id"]] = e["text"]

from instruments.srd import loader  # noqa: E402

out = {}
for dec_id, ent in loader.load().items():
    cls = ent["cls"]
    item = {"channels": {}, "options": {}}
    for attr in ("channels", "optional_channels"):
        for ch in getattr(cls, attr, ()) or ():
            if isinstance(ch, dict) and ch.get("idn") in trans:
                item["channels"][ch["id"]] = trans[ch["idn"]]
    for opt in getattr(cls, "options", ()) or ():
        if isinstance(opt, dict) and opt.get("idn") in trans:
            item["options"][opt["id"]] = trans[opt["idn"]]
    if item["channels"] or item["options"]:
        out[dec_id] = item
data = {"source": "DSView lang/cn/dec（GPLv3，DreamSourceLab）", "decoders": out}
dst = ROOT / "instruments" / "srd" / "zh.json"
dst.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
n = sum(len(v["channels"]) + len(v["options"]) for v in out.values())
print(f"已写入 {dst}：{len(out)} 个解码器，{n} 条中文名（翻译文件共 {len(trans)} 条）")
