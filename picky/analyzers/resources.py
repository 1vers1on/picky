"""Program/RAM usage, call graph depth and per-routine size summary."""

from __future__ import annotations

from ..loader import BLANK
from ._utils import call_targets, file_addresses

NAME = "resources"
ORDER = 85


def _ranges(addresses):
    out, start, prev = [], None, None
    for a in sorted(addresses):
        if start is None: start = prev = a
        elif a == prev + 1: prev = a
        else:
            out.append((start, prev)); start = prev = a
    if start is not None: out.append((start, prev))
    return out


def _deepest_chain(prog):
    """Deepest CALL nesting seen by the interpreter, from its per-context return stacks.

    Context keys are (address, (top, bottom) return addresses, live-slot mask). Live
    slots are outstanding CALLs, so their return addresses identify the call sites.
    """
    best = []
    engine = prog.engine
    if engine is None: return best
    mask = prog.dev.pc_mask
    for address, (top, bottom), live in engine.states:
        insn = prog.insns.get(address)
        if insn is None or insn.mnem != "call": continue
        sites = ([(bottom - 1) & mask] if live & 2 else []) + ([(top - 1) & mask] if live & 1 else []) + [address]
        if len(sites) > len(best) or (len(sites) == len(best) and sites < best):
            best = sites
    if not best: return []
    owners = prog.owner.get(best[0], [])
    roots = [e for e in owners if prog.functions[e].kind == "main"] or [
        e for e in owners if prog.functions[e].kind == "entry"]
    root = roots[0] if roots else prog.primary_owner(best[0])
    chain = [root] if root is not None else []
    for site in best:
        targets = sorted(call_targets(prog, site))
        if not targets: break
        chain.append(targets[0])
    return chain


def run(prog):
    dev = prog.dev
    programmed = [a for a, w in prog.img.words.items() if a < dev.rom_words and w != BLANK]
    calibration = (dev.osccal_at_reset and dev.reset_vector in programmed
                   and prog.insns[dev.reset_vector].mnem == "movlw")
    free = sorted(set(range(dev.rom_words)) - set(programmed))
    gprs = dev.gpr_addresses()
    unknown_indirect = any(len(file_addresses(prog, a, 0)) > 1 for a in prog.code | prog.spec_code
                           if prog.insns[a].f == 0 and prog.insns[a].mnem != "tris")
    accessed = sorted(f for f, v in prog.variables.items()
                      if v.reads or v.writes or any(v.bit_reads.values()) or any(v.bit_writes.values()) or v.indirect)
    unused = [f for f in gprs if f not in accessed]
    chain = _deepest_chain(prog)
    observed = max((max(fx.live_depths, default=0) for fx in prog.facts.values()), default=0)
    routines = [{"entry": e, "kind": fn.kind, "words": len(fn.addrs), "callers": len(fn.callers),
                 "callees": sorted(fn.callees)} for e, fn in sorted(prog.functions.items())]
    data = {
        "rom": {"size": dev.rom_words, "programmed": len(programmed), "reachable": len(prog.code),
                "speculative": len(prog.spec_code), "free": len(free), "free_ranges": _ranges(free),
                "reset_vector_calibration_word": bool(calibration)},
        "ram": {"general_purpose": len(gprs), "accessed": accessed, "unaccessed": unused,
                "unknown_indirect_access": unknown_indirect},
        "stack": {"hardware_levels": dev.stack_depth, "deepest_call_chain": chain,
                  "chain_depth": max(len(chain) - 1, 0), "observed_live_depth": observed,
                  "scope": "call contexts recovered by the abstract interpreter from known entries"},
        "routines": routines,
    }
    prog.extra[NAME] = data
    used = len(programmed)
    text = (f"Resources: {used}/{dev.rom_words} program words programmed ({100 * used / dev.rom_words:.0f}%), "
            f"{len(accessed)}/{len(gprs)} RAM bytes accessed")
    if unknown_indirect: text += " (plus unresolved INDF accesses)"
    if chain:
        names = " -> ".join(prog.label(e) or f"0x{e:03X}" for e in chain)
        text += f"; deepest call chain {len(chain) - 1}/{dev.stack_depth} levels: {names}"
    prog.ann.add_header(text + ".", 90)
