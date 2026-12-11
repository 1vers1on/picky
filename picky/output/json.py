"""Versioned, deterministic analysis database export."""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass

from .. import __version__, values as V
from ..fmt import operands


def _plain(value):
    if is_dataclass(value):
        return _plain(asdict(value))
    if isinstance(value, dict):
        return {str(k): V.values(v) if k in ("ret_values", "index_set", "pcl_result", "indirect")
                and isinstance(v, int) else _plain(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return [_plain(v) for v in sorted(value)]
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def database(prog):
    instructions = []
    for a, ins in sorted(prog.insns.items()):
        st = prog.states.get(a)
        fx = prog.facts.get(a)
        instructions.append({
            "address": a, "word": ins.word, "mnemonic": ins.mnem, "operands": operands(prog, a, ins),
            "valid": ins.valid, "classification": "reachable" if a in prog.code else
            "speculative" if a in prog.spec_code else "table_padding" if a in prog.table_padding else "data_or_unreached",
            "label": prog.labels.get(a), "comments": prog.ann.get_inline(a),
            "before": prog.ann.get_before(a), "successors": prog.succ.get(a, []),
            "w_values": V.values(st.w) if st else None,
            "registers": {str(f): V.describe(st.r[f]) for f in sorted(prog.variables)} if st else {},
            "facts": fx,
        })
    return _plain({
        "schema_version": 1, "tool_version": __version__, "device": prog.dev.name,
        "source": prog.img.source, "input_format": prog.img.fmt, "clock_hz": prog.clock_hz,
        "config": prog.img.config, "config_fields": [
            {"field": f.name, "symbol": s, "description": d}
            for f, s, d in prog.dev.decode_config(prog.img.config)
        ] if prog.img.config is not None else [],
        "idlocs": prog.img.idlocs, "input_notes": prog.img.notes,
        "overview": prog.ann.get_header(), "functions": prog.functions,
        "tables": prog.tables, "variables": prog.variables, "blocks": prog.blocks,
        "edges": sorted(prog.all_edges), "loops": prog.loops, "instructions": instructions,
        "findings": prog.findings, "analysis": prog.extra, "analyzer_errors": prog.analyzer_errors,
    })


def render(prog):
    return json.dumps(database(prog), indent=2, ensure_ascii=True) + "\n"
