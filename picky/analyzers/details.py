"""Render structural and semantic evidence after inferred names are finalized."""

from .. import values as V
from ..fmt import reg, reg_bit_text
from ._utils import file_addresses

NAME = "details"
ORDER = 80


def _trip_bounds(prog, loop):
    if len(loop["tails"]) != 1: return None
    tail, head = loop["tails"][0], loop["head"]
    if set(loop["body"]) & {prog.entry, prog.reset_entry, *prog.extra_entries}: return None
    last, branch = prog.insns.get(tail - 1), prog.insns.get(tail)
    if (not last or not branch or last.mnem not in ("decfsz", "incfsz") or last.d != 1
            or not prog.dev.is_gpr(last.f) or branch.mnem != "goto"):
        return None
    f, body = last.f, set(loop["body"])
    if file_addresses(prog, tail - 1, f) != {f}: return None
    for a in body - {tail - 1}:
        i = prog.insns[a]
        if i.writes_f() and f in file_addresses(prog, a, i.f): return None
        if i.mnem == "call":
            targets = [d for d, k in prog.succ.get(a, ()) if k == "call"]
            for t in targets:
                fn = prog.functions.get(t)
                if not fn or not fn.contract.get("complete") or f in fn.contract["may_write"]["ram"]:
                    return None
            if not targets: return None
    initial = set()
    for p, kind in prog.pred.get(head, ()):
        if p in body: continue
        st, i = prog.states.get(p), prog.insns.get(p)
        if st is None or i is None: return None
        if i.mnem == "call":
            targets = [d for d, k in prog.succ.get(p, ()) if k == "call"]
            if not targets: return None
            for target in targets:
                fn = prog.functions.get(target)
                if not fn or not fn.contract.get("complete") or f in fn.contract["may_write"]["ram"]:
                    return None
        if i.writes_f() and f in file_addresses(prog, p, i.f):
            if i.mnem == "movwf": value = V.single(st.w)
            elif i.mnem == "clrf": value = 0
            else: return None
        else: value = V.single(st.r[f])
        if value is None: return None
        initial.add(value)
    if len(initial) != 1: return None
    value = next(iter(initial))
    count = (value if last.mnem == "decfsz" else (-value) & 255) or 256
    return {"counter": f, "initial_value": value, "max_counted_iterations": count,
            "scope": "completed passes before the zero-count exit; early exits/stalls may occur"}


def run(prog):
    structure = prog.extra.get("structure", {})
    for loop in structure.get("natural_loops", []):
        text = f"Natural loop: {len(loop['body'])} instruction(s), nesting depth {loop['depth']}"
        if loop["parent"] is not None: text += f", outer header 0x{loop['parent']:03X}"
        prog.ann.add_before(loop["head"], text + ".", 60)
        bound = _trip_bounds(prog, loop)
        if bound:
            loop["counter_bound"] = bound
            prog.ann.add_before(loop["head"], f"{reg(prog, bound['counter'])} enters as 0x{bound['initial_value']:02X}; "
                                f"at most {bound['max_counted_iterations']} counted passes before its zero exit "
                                "(an early exit or stall remains possible).", 61)
    ops = {"eq": "==", "ne": "!=", "lt": "<", "ge": ">="}
    for condition in structure.get("conditions", []):
        if "operator" in condition:
            test = f"{reg(prog, condition['comparison_register'])} {ops[condition['operator']]} 0x{condition['literal']:02X}"
            condition["text"] = test
            prog.ann.add_inline(condition["branch"], f"branch if {test} (unsigned byte comparison)", 45)
        else:
            condition["text"] = f"{reg_bit_text(prog, condition['register'], condition['bit'])} == {condition['branch_bit_value']}"
    for transfer in structure.get("shared_tails", []):
        text = f"Continue at shared entry {prog.label(transfer['target']) or hex(transfer['target'])}; no return address is pushed."
        prog.ann.add_inline(transfer["source"], text, 50)
    patterns = prog.extra.get("patterns", {})
    for item in patterns.get("arithmetic", []):
        word = f"{reg(prog, item['high'])}:{reg(prog, item['low'])}"
        kind = item["kind"]
        if kind == "increment16": text = f"16-bit increment: {word} += 1 (mod 65536)."
        elif kind in ("shift16_left", "shift16_right"):
            text = f"16-bit zero-fill shift {word} {'left' if kind.endswith('left') else 'right'} by one."
        elif kind in ("add16", "subtract16"):
            other = f"{reg(prog, item['source_high'])}:{reg(prog, item['source_low'])}"
            text = f"16-bit {'addition' if kind == 'add16' else 'subtraction'}: {word} "
            text += ("+=" if kind == "add16" else "-=") + f" {other} (mod 65536)."
        else:
            text = f"16-bit right-shifting Galois feedback: {word}; XOR mask 0x{item['feedback_mask']:04X} when old bit 0 is 1."
            if item["nonzero_seed1_period"] == 65535:
                text += " All nonzero states have period 65535; zero is a fixed point."
        prog.ann.add_before(item["address"], text, 50)
    for latch in patterns.get("input_latches", []):
        name = reg(prog, latch["register"])
        for a in latch["clear_sites"]:
            test = prog.insns[a - 1]
            prog.ann.add_inline(a, f"record a low GP{test.b} sample; {name} stays zero until reinitialized", 45)
        for a in latch["reset_sites"]:
            prog.ann.add_inline(a, f"arm {name}: 0xFF means no low sample recorded since this reset", 45)
    for sample in patterns.get("serial_samples", []):
        prog.ann.add_before(sample["address"], f"Sample GP{sample['pin']} through C into bit {sample['insert_bit']} "
                            f"of {reg(prog, sample['register'])}; pin level is not inverted.", 50)
    hardware = prog.extra.get("hardware", {})
    for config in hardware.get("configurations", []):
        outputs = ", ".join(f"GP{b}" for b in config["definite_outputs"]) or "none"
        forced = [f"GP{b}={','.join(modes)}" for b, modes in config["pin_modes"].items()
                  if any(m in ("mclr", "oscillator", "t0cki", "input_only") for m in modes)]
        text = f"Effective outputs after {config['register']}: {outputs}."
        if forced: text += " Pin overrides: " + "; ".join(forced) + "."
        prog.ann.add_before(config["address"], text, 55)
        if config.get("watchdog_enabled"):
            prog.ann.add_before(config["address"], f"Nominal watchdog timeout {config['nominal_watchdog_ms']:g} ms "
                                "from its separate RC oscillator (not cycle-exact).", 56)
    for sleep in hardware.get("sleep", []):
        sources = [s["kind"] + (" (possible)" if not s["definite_configuration"] else "") for s in sleep["sources"]]
        prog.ann.add_before(sleep["address"], "Configured wake/reset sources: " + (", ".join(sources) or "none detected") +
                            "; a wake-up restarts at the reset vector.", 55)
    for interval in hardware.get("output_intervals", []):
        text = f"GP{interval['pin']} {'high' if interval['level'] else 'low'} for "
        if not interval["leading_edge_proven"]: text += "at least "
        text += f"{interval['cycles']} cycles ({prog.cycles_to_time(interval['cycles'])}) until 0x{interval['end']:03X}."
        prog.ann.add_before(interval["start"], text, 55)
    for a, table in prog.tables.items():
        prog.ann.add_before(a, f"Index W on recovered paths: {V.describe(table.index_set)}.", 46)
