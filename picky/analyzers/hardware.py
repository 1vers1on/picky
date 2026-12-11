"""Effective pin functions, configured wake sources and static output intervals."""

from .. import values as V
from ._utils import call_targets, file_addresses

NAME = "hardware"
ORDER = 70


def pin_modes(prog, state, pin):
    config = prog.img.config
    oscillators = (config & 3,) if config is not None else range(4)
    resets = (bool(config & 16),) if config is not None else (False, True)
    tris = V.flag_values(V.bit_possible(state.tris, pin)) if state else (0, 1)
    t0 = V.flag_values(V.bit_possible(state.option, 5)) if state else (0, 1)
    modes = set()
    for osc in oscillators:
        for mclr in resets:
            if pin == 3:
                modes.add("mclr" if mclr else "input_only")
            elif (pin in (4, 5) and osc in (0, 1)) or (pin == 5 and osc == 3):
                modes.add("oscillator")
            elif pin == 2:
                for external in t0:
                    if external: modes.add("t0cki")
                    else: modes.update("gpio_input" if bit else "gpio_output" for bit in tris)
            else:
                modes.update("gpio_input" if bit else "gpio_output" for bit in tris)
    return modes


def _intervals(prog):
    result = []
    for start in sorted(prog.code):
        first = prog.insns[start]
        if first.mnem not in ("bcf", "bsf") or first.f != 6 or first.b >= 6: continue
        state = prog.states.get(start)
        pin, level = first.b, int(first.mnem == "bsf")
        if pin_modes(prog, state, pin) != {"gpio_output"}: continue
        cycles, pc = 1, start + 1
        for _ in range(64):
            if pc not in prog.code: break
            i = prog.insns[pc]
            if not i.valid: break
            if i.mnem in ("bcf", "bsf") and i.f == 6 and i.b == pin and int(i.mnem == "bsf") != level:
                if pin_modes(prog, prog.states.get(pc), pin) != {"gpio_output"}: break
                before = V.bit_possible(state.r[6], pin) if state else V.FT
                edge = before == (V.F0 if level else V.F1)
                result.append({"start": start, "end": pc, "pin": pin, "level": level, "cycles": cycles,
                               "microseconds": cycles * 4_000_000 / prog.clock_hz, "leading_edge_proven": edge,
                               "kind": "output_level_interval", "confidence": "static_cycle_proof",
                               "assumptions": ["fixed selected clock", "no asynchronous reset", "ideal digital pin model"]})
                break
            if i.mnem in ("sleep", "retlw", "tris", "option"): break
            if i.writes_f() and file_addresses(prog, pc, i.f) & {2, 3, 5, 6}: break
            if i.mnem == "call":
                targets = call_targets(prog, pc)
                fn = prog.functions.get(next(iter(targets))) if len(targets) == 1 else None
                fx = prog.facts.get(pc)
                if (not fn or not fn.cycles or not fn.contract.get("complete") or fn.contract.get("gpio_write_mask")
                        or (fx and fx.stack_overflow)):
                    break
                if set(fn.contract["may_write"]["registers"]) & {"TRIS", "OPTION", "OSCCAL", "PC"}: break
                w = V.single(prog.w_at(pc))
                if fn.cycles["per_count"] and w is None: break
                if (pc + 1, "callret") not in prog.succ.get(pc, ()): break
                cycles += 2 + fn.cycles["constant"] + fn.cycles["per_count"] * (w or 256)
                pc += 1
            elif i.is_skip:
                next_i = prog.insns.get(pc + 1)
                if (i.mnem not in ("btfsc", "btfss") or i.f == 0 or not next_i
                        or next_i.mnem != "clrf" or not prog.dev.is_gpr(next_i.f)):
                    break
                cycles += 2
                pc += 2
            elif i.mnem == "goto":
                if prog.succ.get(pc) != [(pc + 1, "goto")]: break
                cycles += 2
                pc += 1
            else:
                if i.cycles() != 1 or prog.succ.get(pc) != [(pc + 1, "fall")]: break
                cycles += 1
                pc += 1
    return result


def run(prog):
    pins = {b: {"pin": b, "package": prog.dev.pins.get(b, f"GP{b}"), "test_sites": [],
                "read_sites": [], "write_sites": [], "rmw_sites": []} for b in range(6)}
    configurations, sleeps = [], []
    for a in sorted(prog.code):
        i = prog.insns[a]
        state = prog.states.get(a)
        if i.f is not None and i.mnem != "tris" and 6 in file_addresses(prog, a, i.f):
            bit_test = i.mnem in ("btfsc", "btfss")
            for b in range(6):
                if bit_test and i.b != b: continue
                if bit_test: pins[b]["test_sites"].append(a)
                if i.reads_f(): pins[b]["read_sites"].append(a)
                if i.writes_f(): pins[b]["write_sites"].append(a)
                if i.writes_f() and i.reads_f(): pins[b]["rmw_sites"].append(a)
        if i.mnem == "option" or (i.mnem == "tris" and i.f == 6):
            after = state.copy() if state else None
            if after:
                if i.mnem == "option": after.option = after.w
                else: after.tris = V.map_unary(after.w, "and", 63)
            modes = {b: sorted(pin_modes(prog, after, b)) for b in range(6)}
            row = {"address": a, "register": "OPTION" if i.mnem == "option" else "TRIS",
                   "value": V.single(prog.w_at(a)), "pin_modes": modes,
                   "definite_outputs": [b for b, options in modes.items() if options == ["gpio_output"]],
                   "possible_outputs": [b for b, options in modes.items() if "gpio_output" in options]}
            if i.mnem == "option" and row["value"] is not None:
                option = row["value"]
                ratio = 1 << (option & 7) if option & 8 else 1
                row["nominal_watchdog_ms"] = prog.dev.wdt_period_us * ratio / 1000
                row["watchdog_enabled"] = bool(prog.img.config & 4) if prog.img.config is not None else None
            configurations.append(row)
        if i.mnem == "sleep":
            config = prog.img.config
            sources = []
            if config is None or config & 4:
                sources.append({"kind": "watchdog", "definite_configuration": config is not None})
            if config is None or config & 16:
                sources.append({"kind": "mclr", "definite_configuration": config is not None})
            wake = V.bit_possible(state.option, 7) if state else V.FT
            # TRIS also gates pin-change wake-up on the input-only GP3 pin.
            # Possible eligibility must not become a definite configuration.
            eligible, definite = [], []
            for b in (0, 1, 3):
                modes = pin_modes(prog, state, b)
                tris = V.bit_possible(state.tris, b) if state else V.FT
                if tris & V.F1 and modes & {"gpio_input", "input_only"}:
                    eligible.append(b)
                    if tris == V.F1 and modes <= {"gpio_input", "input_only"}:
                        definite.append(b)
            if wake & V.F0 and eligible:
                sources.append({"kind": "pin_change", "pins": eligible,
                                "definite_pins": definite if wake == V.F0 else [],
                                "definite_configuration": wake == V.F0 and bool(definite)})
            sleeps.append({"address": a, "sources": sources, "resume": "reset_vector"})
    intervals = _intervals(prog)
    prog.extra[NAME] = {"pins": pins, "configurations": configurations,
                        "sleep": sleeps, "output_intervals": intervals}
    if intervals:
        prog.ann.add_header(f"{len(intervals)} output-level interval(s) have a static cycle proof; "
                            "an initial edge is distinguished from an already-active level.", 50)
