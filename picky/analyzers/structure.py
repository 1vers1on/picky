"""Dominators, natural loops, shared tails and proven branch comparisons."""

from .. import values as V
from ._utils import INTRA, straight, file_addresses

NAME = "structure"
ORDER = 15


def dominators(nodes, successors, entry):
    order, seen, stack = [], set(), [(entry, False)]
    while stack:
        a, closing = stack.pop()
        if closing:
            order.append(a)
        elif a not in seen:
            seen.add(a)
            stack.append((a, True))
            stack.extend((d, False) for d in sorted(successors.get(a, ()), reverse=True) if d not in seen)
    order.reverse()
    bits = {a: 1 << i for i, a in enumerate(order)}
    all_bits = (1 << len(order)) - 1
    pred = {a: set() for a in order}
    for a in order:
        for d in successors.get(a, ()):
            if d in pred: pred[d].add(a)
    dom = {a: all_bits for a in order}
    dom[entry] = bits[entry]
    changed = True
    while changed:
        changed = False
        for a in order[1:]:
            incoming = all_bits
            for s in pred[a]: incoming &= dom[s]
            updated = incoming | bits[a]
            if updated != dom[a]:
                dom[a], changed = updated, True
    return dom, bits, pred


def _conditions(prog):
    results = []
    for a in sorted(prog.code):
        test = prog.insns[a]
        branch = prog.insns.get(a + 1)
        if test.mnem not in ("btfsc", "btfss") or not branch or branch.mnem != "goto":
            continue
        targets = [d for d, k in prog.succ.get(a + 1, ()) if k == "goto"]
        if len(targets) != 1: continue
        value = 1 if test.mnem == "btfsc" else 0  # value that executes the GOTO
        row = {"test": a, "branch": a + 1, "target": targets[0], "fallthrough": (a + 2) & prog.dev.pc_mask,
               "register": test.f, "bit": test.b, "branch_bit_value": value,
               "confidence": "instruction_semantics"}
        producer = prog.insns.get(a - 1)
        if test.f == 3 and test.b in (0, 2) and producer and straight(prog, a - 1, 2):
            register, literal = None, None
            if producer.mnem in ("subwf", "xorwf") and producer.d == 0 and prog.dev.is_gpr(producer.f):
                register, literal = producer.f, V.single(prog.w_at(a - 1))
            elif producer.mnem == "movf" and prog.dev.is_gpr(producer.f) and test.b == 2:
                register, literal = producer.f, 0
            elif producer.mnem == "xorlw" and test.b == 2:
                load = prog.insns.get(a - 2)
                if load and load.mnem == "movf" and load.d == 0 and prog.dev.is_gpr(load.f) and straight(prog, a - 2, 3):
                    register, literal = load.f, producer.k
            if register is not None and literal is not None:
                if test.b == 0 and producer.mnem == "subwf":
                    operator = "ge" if value else "lt"
                elif test.b == 2:
                    operator = "eq" if value else "ne"
                else:
                    operator = None
                if operator:
                    targets_for_register = file_addresses(prog, a - 1, register)
                    if len(targets_for_register) == 1:
                        row.update({"comparison_register": next(iter(targets_for_register)), "literal": literal,
                                    "operator": operator, "producer": a - 1})
        results.append(row)
    return results


def run(prog):
    loops, back_edges, shared = {}, set(), []
    dom_info = {}
    for entry, fn in sorted(prog.functions.items()):
        nodes = fn.addrs & set(prog.insns)
        if entry not in nodes: continue
        succ = {a: {d for d, k in prog.succ.get(a, ()) if k in INTRA and d in nodes} for a in nodes}
        dom, bits, pred = dominators(nodes, succ, entry)
        dom_info[entry] = {a: sorted(d for d in dom if dom[a] & bits[d]) for a in sorted(dom)}
        by_head = {}
        for tail in sorted(dom):
            for head in sorted(succ.get(tail, ())):
                if head not in bits or not dom[tail] & bits[head]: continue
                body, todo = {head, tail}, [tail] if head != tail else []
                while todo:
                    current = todo.pop()
                    for parent in pred[current]:
                        if parent not in body:
                            body.add(parent)
                            if parent != head: todo.append(parent)
                item = by_head.setdefault(head, {"body": set(), "tails": set()})
                item["body"] |= body
                item["tails"].add(tail)
                back_edges.add((tail, head))
        for head, item in by_head.items():
            body, tails = item["body"], item["tails"]
            key = (head, tuple(sorted(body)))
            record = loops.setdefault(key, {"head": head, "body": sorted(body), "tails": [], "owners": [],
                                           "exits": [], "speculative": bool(body & prog.spec_code)})
            record["tails"] = sorted(set(record["tails"]) | tails)
            record["owners"].append(entry)
            record["exits"] = sorted({(a, d) for a in body for d in succ.get(a, ()) if d not in body})
        for a in sorted(nodes):
            for target, kind in prog.succ.get(a, ()):
                if (kind in ("goto", "fall") and target in prog.functions and target != entry
                        and a not in prog.functions[target].addrs and fn.callers):
                    shared.append({"source": a, "target": target, "owner": entry, "kind": kind})
    records = sorted(loops.values(), key=lambda r: (r["head"], len(r["body"])))
    parents = {}
    for record in records:
        containers = [r for r in records if set(record["body"]) < set(r["body"])]
        parent = min(containers, key=lambda r: len(r["body"])) if containers else None
        parents[id(record)] = parent
        record["parent"] = parent["head"] if parent else None
        if record["head"] not in prog.functions:
            prog.suggest_name(record["head"], f"loop_{record['head']:03X}", 8)
    for record in sorted(records, key=lambda r: len(r["body"]), reverse=True):
        parent = parents[id(record)]
        record["depth"] = parent["depth"] + 1 if parent else 1
    for old in prog.loops:
        old["natural"] = (old["tail"], old["head"]) in back_edges
    prog.extra[NAME] = {"natural_loops": records, "shared_tails": shared,
                        "conditions": _conditions(prog), "dominators": dom_info}
    if records:
        prog.ann.add_header(f"{len(records)} natural loop(s) verified by dominance in the recovered control-flow graph.", 30)
