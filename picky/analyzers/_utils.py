"""Shared, conservative access and control-flow helpers for analyzers."""

from .. import values as V

INTRA = {"fall", "skip", "goto", "computed", "wrap", "callret"}


def file_addresses(prog, address, operand):
    state = prog.states.get(address)
    if operand == 0:
        values = V.values(state.r[4]) if state else range(1 << prog.dev.fsr_bits)
        targets = {v & ((1 << prog.dev.fsr_bits) - 1) for v in values}
    elif prog.dev.fsr_bits > 5 and operand >= 0x10:
        banks = V.flag_values(V.bit_possible(state.r[4], 5)) if state else (0, 1)
        targets = {operand | (b << 5) for b in banks}
    else:
        targets = {operand}
    if prog.dev.fsr_bits > 5:
        targets = {v & 31 if (v & 31) < 16 else v for v in targets}
    return targets


def straight(prog, start, size, skips=()):
    """A sequence has no external entry into its interior and only expected edges."""
    addresses = set(range(start, start + size))
    if not addresses <= prog.code:
        return False
    roots = {prog.entry, prog.reset_entry, *prog.extra_entries}
    if (addresses - {start}) & roots:
        return False
    for a in range(start + 1, start + size):
        allowed = {a - 1}
        if a - 2 in skips:
            allowed.add(a - 2)
        if any(s not in allowed or k not in ("fall", "skip") for s, k in prog.pred.get(a, ())):
            return False
    return True


def call_targets(prog, address):
    return {d for d, kind in prog.succ.get(address, ()) if kind == "call"}
