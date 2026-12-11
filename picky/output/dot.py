"""Graphviz control-flow graph, grouped into basic blocks."""

import json

from ..fmt import operands


def render(prog):
    lines = ["digraph firmware {", '  graph [label="' + prog.dev.name + ' control flow", labelloc=t];',
             '  node [shape=box, fontname="monospace"];']
    for start, addrs in sorted(prog.blocks.items()):
        body = []
        for a in addrs:
            if a in prog.labels:
                body.append(prog.labels[a] + ":")
            i = prog.insns[a]
            body.append(f"{a:03X}  {i.mnem} {operands(prog, a, i)}")
        label = json.dumps("\n".join(body) + "\n")
        style = ', style="dashed"' if start not in prog.code else ""
        lines.append(f"  n{start} [label={label}{style}];")
    emitted = set()
    for s, d, kind in sorted(prog.all_edges):
        src, dst = prog.block_of.get(s, s), prog.block_of.get(d, d)
        if src == dst and kind == "fall":
            continue
        key = src, dst, kind
        if key in emitted:
            continue
        emitted.add(key)
        color = {"call": "blue", "ret": "gray", "skip": "darkgreen", "computed": "purple"}.get(kind, "black")
        lines.append(f'  n{src} -> n{dst} [label="{kind}", color="{color}"];')
    return "\n".join(lines + ["}", ""])
