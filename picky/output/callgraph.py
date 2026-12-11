"""Graphviz call graph: one node per recovered routine, one edge per caller/callee pair."""

import json
from collections import Counter


def render(prog):
    lines = ["digraph calls {", f'  graph [label={json.dumps(prog.dev.name + " call graph")}, labelloc=t, rankdir=LR];',
             '  node [shape=box, style=rounded, fontname="monospace"];']
    overflow = {a for a, fx in prog.facts.items() if fx.stack_overflow}
    chain = prog.extra.get("resources", {}).get("stack", {}).get("deepest_call_chain", [])
    chain_edges = set(zip(chain, chain[1:]))
    for entry, fn in sorted(prog.functions.items()):
        name = prog.labels.get(entry) or f"0x{entry:03X}"
        detail = [f"0x{entry:03X} {fn.role or fn.kind}", f"{len(fn.addrs)} words"]
        if fn.cycles.get("exact"):
            per, const = fn.cycles.get("per_count", 0), fn.cycles.get("constant", 0)
            detail.append(f"{per}*N+{const} cycles" if per else f"{const} cycles")
        attrs = [f"label={json.dumps(name + chr(10) + chr(10).join(detail))}"]
        if fn.kind == "main": attrs.append("penwidth=2")
        if fn.kind in ("unreferenced", "entry"): attrs.append('style="rounded,dashed"')
        if fn.kind == "table": attrs.append("shape=note")
        lines.append(f"  f{entry} [{', '.join(attrs)}];")
    edges = Counter()
    for entry, fn in prog.functions.items():
        for site in fn.callers:
            for caller in prog.owner.get(site, []):
                # Overlapping routine bodies share call sites; attribute a site to its primary owner only.
                if caller == prog.primary_owner(site): edges[(caller, entry, site in overflow)] += 1
    for (caller, callee, lost), count in sorted(edges.items()):
        attrs = [f'label="{count}x"' if count > 1 else 'label=""']
        if lost: attrs.append('color="red", fontcolor="red", xlabel="stack overflow"')
        elif (caller, callee) in chain_edges: attrs.append('color="blue", penwidth=2')
        lines.append(f"  f{caller} -> f{callee} [{', '.join(attrs)}];")
    return "\n".join(lines + ["}", ""])
