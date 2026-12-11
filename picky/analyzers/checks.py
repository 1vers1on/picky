"""Firmware checks: watchdog service, OSCCAL, uninitialized/write-only RAM, GPIO and PCL hazards."""

from __future__ import annotations

from .. import values as V
from ..fmt import reg
from ..loader import BLANK
from ._utils import INTRA, call_targets, file_addresses

NAME = "checks"
ORDER = 75

# STATUS reset-cause bits: (name, meaning of the tested level, the level that carries that meaning).
_CAUSES = {
    7: ("GPWUF", "reset was a pin-change wake-up from SLEEP", 1),
    4: ("NOT_TO", "a watchdog time-out caused this reset or wake-up", 0),
    3: ("NOT_PD", "SLEEP executed since the last power-up or CLRWDT", 0),
}
_CAUSE_LABELS = {"GPWUF": "on_pin_change_wake", "NOT_TO": "on_watchdog_timeout", "NOT_PD": "after_sleep"}


def _direct(prog, a, f):
    """The instruction at *a* addresses exactly register *f*."""
    i = prog.insns[a]
    return i.f is not None and i.mnem != "tris" and file_addresses(prog, a, i.f) == {f}


def _sccs(nodes, succ):
    """Iterative Tarjan SCC over *nodes*; *succ(n)* yields successors inside *nodes*."""
    index, low, on, stack, out, counter = {}, {}, set(), [], [], 0
    for root in sorted(nodes):
        if root in index: continue
        work = [(root, iter(succ(root)))]
        index[root] = low[root] = counter; counter += 1
        stack.append(root); on.add(root)
        while work:
            node, it = work[-1]
            advanced = False
            for d in it:
                if d not in index:
                    index[d] = low[d] = counter; counter += 1
                    stack.append(d); on.add(d)
                    work.append((d, iter(succ(d))))
                    advanced = True
                    break
                if d in on: low[node] = min(low[node], index[d])
            if advanced: continue
            work.pop()
            if work: low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = set()
                while True:
                    x = stack.pop(); on.discard(x); component.add(x)
                    if x == node: break
                out.append(component)
    return out


def _reset_causes(prog):
    sites = []
    for a in sorted(prog.code):
        i = prog.insns[a]
        if i.mnem not in ("btfsc", "btfss") or i.b not in _CAUSES or not _direct(prog, a, 3): continue
        name, meaning, level = _CAUSES[i.b]
        prog.ann.add_inline(a, f"{name}={level}: {meaning}", 55)
        # BTFSC executes the next instruction when the bit is 1; BTFSS when it is 0.
        next_runs_when = 1 if i.mnem == "btfsc" else 0
        item = {"address": a, "bit": name, "next_instruction_runs_when": next_runs_when,
                "meaning": f"{name}={level}: {meaning}"}
        nxt = prog.insns.get(a + 1)
        if next_runs_when == level and nxt and nxt.mnem == "goto" and a + 1 in prog.code:
            targets = [d for d, k in prog.succ.get(a + 1, ()) if k == "goto"]
            if len(targets) == 1:
                item["handler"] = targets[0]
                prog.suggest_name(targets[0], _CAUSE_LABELS[name], 30)
        sites.append(item)
    reads = [a for a in sorted(prog.code) if prog.insns[a].mnem not in ("btfsc", "btfss")
             and prog.insns[a].reads_f() and _direct(prog, a, 3)]
    if sites:
        names = sorted({s["bit"] for s in sites})
        prog.ann.add_header(f"Tests reset-cause flag(s) {', '.join(names)}; behavior after power-up, "
                            "watchdog time-out and wake-up may differ.", 45)
    return {"bit_tests": sites, "status_byte_reads": reads}


def _timeout_text(prog, addresses):
    """Nominal watchdog time-out for the OPTION values possible at *addresses*."""
    options = 0
    for a in addresses:
        state = prog.states.get(a)
        options |= state.option if state is not None else V.TOP
    base = prog.dev.wdt_period_us / 1000
    periods = sorted({base * ((1 << (o & 7)) if o & 8 else 1) for o in V.values(options)})
    if len(periods) == 1: return f"nominal {periods[0]:g} ms"
    return f"nominal {periods[0]:g}-{periods[-1]:g} ms depending on the OPTION prescaler"


def _watchdog(prog):
    config = prog.img.config
    clears = [a for a in sorted(prog.code) if prog.insns[a].mnem == "clrwdt"]
    sleeps = [a for a in sorted(prog.code) if prog.insns[a].mnem == "sleep"]
    result = {"enabled": None if config is None else bool(config & 4), "clrwdt_sites": clears,
              "sleep_sites": sleeps, "unserviced_loops": []}
    if config is None:
        return result
    if not config & 4:
        if clears:
            prog.add_finding(clears[0], "info", f"CLRWDT executes at {len(clears)} site(s) but the configuration "
                             "word disables the watchdog; it only resets TMR0/WDT prescaler and STATUS flags.", NAME)
        return result
    never_serviced = not clears and not sleeps
    if never_serviced:
        prog.add_finding(None, "warning", "The watchdog is enabled but no CLRWDT or SLEEP is reachable; the device "
                         f"resets after each watchdog time-out ({_timeout_text(prog, prog.code)}).", NAME)

    def succ(a):
        return [d for d, k in prog.succ.get(a, ()) if k in INTRA and d in prog.code]

    services = {}
    for a in prog.code:
        i = prog.insns[a]
        if i.mnem in ("clrwdt", "sleep"):
            services[a] = True
        elif i.mnem == "call":
            fns = [prog.functions.get(t) for t in call_targets(prog, a)]
            if not fns or any(f is None or not f.contract.get("complete") for f in fns):
                services[a] = None   # unknown: the callee cannot be summarized
            else:
                services[a] = any("WDT" in f.contract["may_write"]["registers"] for f in fns)
    for component in _sccs(prog.code, succ):
        if len(component) == 1:
            only = next(iter(component))
            if only not in succ(only): continue
        exits = any(d not in component for a in component for d, k in prog.succ.get(a, ()) if k in INTRA)
        if exits: continue
        unknown = any(prog.facts.get(a) and (prog.facts[a].ret_to_unknown or
                      prog.facts[a].notes & {"heuristic-table", "unresolved-computed-jump"}) for a in component)
        verdicts = [services.get(a, False) for a in component]
        if unknown or None in verdicts or True in verdicts: continue
        head, tail = min(component), max(component)
        idle = len(component) == 1 and prog.insns[head].mnem == "goto"
        where = f"Loop at 0x{head:03X}" if head == tail else f"Loop 0x{head:03X}..0x{tail:03X}"
        text = (f"{where} has no recovered exit and never executes CLRWDT; with the "
                f"watchdog enabled the device resets after the time-out ({_timeout_text(prog, component)})")
        text += ". Expected only if a watchdog reset is the intended exit." if idle else "."
        if not never_serviced:   # otherwise the program-wide warning already covers every loop
            prog.add_finding(head, "info" if idle else "warning", text, NAME)
        prog.ann.add_before(head, "No exit and no CLRWDT: the enabled watchdog ends this loop with a reset.", 50)
        result["unserviced_loops"].append({"head": head, "addresses": sorted(component), "idle": idle})
    return result


def _osccal(prog):
    dev, config = prog.dev, prog.img.config
    result = {"applicable": False}
    if not dev.osccal_at_reset:
        return result
    rv = dev.reset_vector
    word = prog.img.words.get(rv)
    if word is not None and word != BLANK:
        insn = prog.insns[rv]
        if insn.mnem == "movlw":
            result["reset_vector_calibration"] = insn.k
        else:
            prog.add_finding(rv, "info", f"The reset vector holds {insn.mnem.upper()} rather than the MOVLW "
                             "calibration constant normally programmed there.", NAME)
    if config is None or config & 3 != 2:
        return result
    result["applicable"] = True
    writes = [a for a in sorted(prog.code) if prog.insns[a].writes_f() and _direct(prog, a, 5)]
    result["write_sites"] = writes
    if not writes:
        prog.add_finding(None, "warning", "The internal RC oscillator is selected but OSCCAL is never written; "
                         "the factory calibration value supplied in W at reset is discarded, so the clock may "
                         "deviate from its calibrated frequency.", NAME)
        return result
    # Does W still hold the reset-vector MOVLW value when OSCCAL is written?
    reset_wraps = prog.reset_entry is None or (prog.insns[rv].mnem == "movlw" and (rv, 0, "wrap") in prog.all_edges)
    pc, from_reset = prog.entry, None
    for _ in range(16):
        if not reset_wraps or pc not in prog.code: break
        i = prog.insns[pc]
        if i.mnem == "movwf" and _direct(prog, pc, 5):
            from_reset = pc
            break
        if i.writes_w() or prog.succ.get(pc) != [(pc + 1, "fall")] or prog.pred.get(pc + 1) != [(pc, "fall")]:
            break
        pc += 1
    result["calibrated_from_reset_w"] = from_reset
    if from_reset is not None:
        prog.ann.add_inline(from_reset, "W is the reset-vector calibration value", 45)
    for a in writes:
        prev = prog.insns.get(a - 1)
        if (prog.insns[a].mnem == "movwf" and prev and prev.mnem == "movlw"
                and prog.pred.get(a) == [(a - 1, "fall")]):
            prog.add_finding(a, "info", f"OSCCAL is loaded with the constant 0x{prev.k:02X}, not the factory "
                             "calibration value supplied in W at reset.", NAME)
    return result


def _indirect_targets(prog, write):
    targets = set()
    for a in prog.code | prog.spec_code:
        i = prog.insns[a]
        if i.f == 0 and i.mnem != "tris" and (i.writes_f() if write else i.reads_f() or i.mnem in ("btfsc", "btfss")):
            targets |= file_addresses(prog, a, 0)
    return targets


def _bits_text(bits):
    return "" if bits == list(range(8)) else " bit" + ("s " if len(bits) > 1 else " ") + ",".join(map(str, bits))


def _leaf_reads(prog, entry, address, f, seen=None):
    """Instructions that perform the entry read of RAM *f* attributed to *address* (through calls)."""
    seen = set() if seen is None else seen
    if (entry, address) in seen: return set()
    seen.add((entry, address))
    if prog.insns[address].mnem != "call": return {address}
    leaves = set()
    for target in call_targets(prog, address):
        fn = prog.functions.get(target)
        if fn is None: continue
        for a, ram in fn.contract.get("entry_input_sites", {}).items():
            if f in ram: leaves |= _leaf_reads(prog, target, a, f, seen)
    return leaves or {address}


def _ram(prog, cause_tests):
    indirect_writes = _indirect_targets(prog, True)
    indirect_reads = _indirect_targets(prog, False)
    uninitialized = []
    mains = [fn for fn in prog.functions.values() if fn.kind == "main"]
    if mains and mains[0].contract.get("complete"):
        main, first = mains[0], {}
        for a, ram in sorted(main.contract.get("entry_input_sites", {}).items()):
            for f, bits in ram.items():
                if f in indirect_writes: continue
                entry = first.setdefault(f, {"register": f, "sites": [], "reads": set(), "bits": set()})
                entry["sites"].append(a)
                entry["reads"] |= _leaf_reads(prog, main.entry, a, f)
                entry["bits"] |= set(bits)
        for f, entry in sorted(first.items()):
            entry["bits"], entry["reads"] = sorted(entry["bits"]), sorted(entry["reads"])
            # Rotating an unwritten register through carry is the usual shift-in idiom: its
            # initial bits leave the register after enough rotations, so this is not flagged.
            entry["rotation_only"] = all(prog.insns[a].mnem in ("rrf", "rlf") and prog.insns[a].d == 1
                                         for a in entry["reads"])
            uninitialized.append(entry)
            if entry["rotation_only"]: continue
            name = reg(prog, f) + _bits_text(entry["bits"])
            read = entry["reads"][0]
            via = f" (via the call at 0x{entry['sites'][0]:03X})" if read != entry["sites"][0] else ""
            text = (f"{name} may be read before it is written: a recovered path from reset reaches 0x{read:03X}"
                    f"{via} with no write to it (branch correlations are not checked). RAM is undefined "
                    "after power-up")
            text += (" but retained across wake-up and watchdog resets, which this program distinguishes."
                     if cause_tests else ".")
            prog.add_finding(read, "info", text, NAME)
            var = prog.variables.get(f)
            if var is not None and "possibly read before initialization" not in var.notes:
                var.notes.append("possibly read before initialization")
    write_only = []
    for f, var in sorted(prog.variables.items()):
        read = var.reads or any(var.bit_reads.values())
        written = var.writes or any(var.bit_writes.values())
        if read or not written or f in indirect_reads: continue
        sites = sorted(var.writes | set().union(*var.bit_writes.values()))
        write_only.append({"register": f, "write_sites": sites})
        prog.add_finding(sites[0], "info", f"{reg(prog, f)} is written ({len(sites)} site(s)) but never read, "
                         "directly or through INDF.", NAME)
        if "write-only" not in var.roles: var.roles.append("write-only")
    return uninitialized, write_only


def _gpio_rmw(prog):
    sites = []
    for a in sorted(prog.code):
        i, b = prog.insns[a], a + 1
        nxt = prog.insns.get(b)
        if (not i.writes_f() or not _direct(prog, a, 6) or nxt is None or b not in prog.code
                or not (nxt.reads_f() and nxt.writes_f()) or not _direct(prog, b, 6)
                or (b, "fall") not in prog.succ.get(a, ())):
            continue
        sites.append(b)
        prog.ann.add_inline(b, "RMW one cycle after a GPIO write (pin may not have settled)", 65)
    if sites:
        listed = ", ".join(f"0x{a:03X}" for a in sites[:8]) + (", ..." if len(sites) > 8 else "")
        prog.add_finding(sites[0], "info", f"{len(sites)} GPIO read-modify-write(s) directly follow another GPIO "
                         f"write ({listed}); a slowly settling or loaded output can be read back at its old "
                         "level and rewritten.", NAME)
    return sites


def _pcl(prog):
    issues = []
    for a in sorted(prog.code):
        i = prog.insns[a]
        if i.mnem != "addwf" or i.d != 1 or not _direct(prog, a, 2): continue
        start = (a + 1) & prog.dev.pc_mask
        base = start & ~0x1FF
        if start & 0x100:
            text = (f"ADDWF PCL at 0x{a:03X} is followed by a table in the upper half of its page; a PCL write "
                    f"clears PC bit 8, so the jump lands in 0x{base:03X}..0x{base + 0xFF:03X}.")
            prog.add_finding(a, "warning", text, NAME)
            issues.append({"address": a, "kind": "upper_half_dispatch"})
            continue
        run = []
        for t in range(start, min(start + 256, prog.dev.rom_words)):
            ti = prog.insns.get(t)
            if ti is None or ti.mnem not in ("retlw", "goto"): break
            run.append(t)
        boundary = next((t for t in run if t & 0xFF == 0 and t != start), None)
        if boundary is None: continue
        limit = boundary - start
        table = prog.tables.get(a)
        index = table.index_set if table is not None else prog.w_at(a)
        values = V.values(index) if index != V.TOP else None
        if values is not None and max(values) < limit: continue
        wrapped = base | ((start + limit) & 0xFF)
        definite = values is not None and table is not None and table.method != "heuristic"
        text = (f"The RETLW/GOTO run after the computed jump at 0x{a:03X} crosses 0x{boundary:03X}; index {limit} "
                f"and above wrap to 0x{wrapped:03X} instead of reaching entries from 0x{boundary:03X}")
        text += " (the recovered index reaches them)." if definite else " (the index range is not proven)."
        prog.add_finding(a, "warning" if definite else "info", text, NAME)
        issues.append({"address": a, "kind": "table_crosses_256_word_boundary", "boundary": boundary,
                       "first_wrapped_index": limit, "index_proven": definite})
    return issues


def run(prog):
    causes = _reset_causes(prog)
    cause_tests = bool(causes["bit_tests"] or causes["status_byte_reads"])
    uninitialized, write_only = _ram(prog, cause_tests)
    prog.extra[NAME] = {
        "reset_causes": causes,
        "watchdog": _watchdog(prog),
        "osccal": _osccal(prog),
        "uninitialized_reads": uninitialized,
        "write_only_ram": write_only,
        "gpio_rmw_after_write": _gpio_rmw(prog),
        "computed_jump_hazards": _pcl(prog),
    }
