"""Human-readable analysis report."""

from .asm import header_lines
from ..fmt import reg


def render(prog):
    lines = header_lines(prog)
    lines += ["", f"Structure: {len(prog.code)} reachable words, {len(prog.spec_code)} speculative words, "
              f"{len(prog.blocks)} basic blocks, {len(prog.loops)} back-edge loop candidates."]
    for entry, fn in sorted(prog.functions.items()):
        lines += ["", f"0x{entry:03X} {prog.labels.get(entry, '')}: {fn.role or fn.kind}"]
        lines += ["  " + s for s in fn.summary]
    for a, tbl in sorted(prog.tables.items()):
        lines += ["", f"Table dispatch 0x{a:03X}: {tbl.kind}, {tbl.method}, "
                  f"{len(tbl.targets)} target(s), {len(tbl.padding)} unused entry/entries"]
        lines += ["  " + s for s in prog.ann.get_before(a)]
    for setup in prog.extra.get("behavior", {}).get("io_setup", []):
        a = setup["address"]
        lines += ["", f"I/O configuration at 0x{a:03X}:"]
        lines += ["  " + s for s in prog.ann.get_before(a)]
    for loop in prog.loops:
        if loop.get("timing_exact"):
            cycles = loop["cycles"]
            lines += ["", f"Fixed loop 0x{loop['head']:03X}..0x{loop['tail']:03X}: "
                      f"{cycles} cycles = {prog.cycles_to_time(cycles)} per pass (assuming no reset)."]
    structure = prog.extra.get("structure", {})
    if structure.get("natural_loops"):
        lines += ["", "Natural loops (recovered CFG):"]
        for loop in structure["natural_loops"]:
            text = f"  0x{loop['head']:03X}: {len(loop['body'])} instructions, depth {loop['depth']}, "
            text += "latch(es) " + ", ".join(f"0x{a:03X}" for a in loop["tails"])
            bound = loop.get("counter_bound")
            if bound:
                text += f"; counter 0x{bound['counter']:02X} permits at most {bound['max_counted_iterations']} completed passes"
            lines.append(text)
    comparisons = [c for c in structure.get("conditions", []) if "operator" in c]
    if comparisons:
        lines += ["", "Recovered branch comparisons:"]
        lines += [f"  0x{c['branch']:03X} -> 0x{c['target']:03X} when {c['text']}" for c in comparisons]
    patterns = prog.extra.get("patterns", {})
    for item in patterns.get("arithmetic", []):
        lines += ["", f"Arithmetic at 0x{item['address']:03X}:"]
        lines += ["  " + text for text in prog.ann.get_before(item["address"]) if "16-bit" in text]
    for latch in patterns.get("input_latches", []):
        lines += ["", f"Sticky input latch RAM 0x{latch['register']:02X}: "
                  + ", ".join(f"GP{b} low clears it" for b in latch["pins"])
                  + "; 0xFF rearms it, 0 records a low sample."]
    for block in prog.extra.get("literal_blocks", []):
        import json
        lines += ["", f"Unreferenced literal data at 0x{block['start']:03X}: " + json.dumps(block["text"])]
    hardware = prog.extra.get("hardware", {})
    if hardware.get("pins"):
        lines += ["", "GPIO access profile (instruction sites):"]
        for pin, item in sorted(hardware["pins"].items()):
            if item["read_sites"] or item["write_sites"]:
                lines.append(f"  GP{pin}: {len(item['test_sites'])} bit-test, {len(item['write_sites'])} latch-write, "
                             f"{len(item['rmw_sites'])} read-modify-write; {item['package']}")
    for config in hardware.get("configurations", []):
        outputs = ", ".join(f"GP{b}" for b in config["definite_outputs"]) or "none"
        lines.append(f"  After {config['register']} at 0x{config['address']:03X}, definite GPIO outputs: {outputs}")
    for interval in hardware.get("output_intervals", []):
        prefix = "" if interval["leading_edge_proven"] else "at least "
        lines += ["", f"GP{interval['pin']} {'high' if interval['level'] else 'low'} interval "
                  f"0x{interval['start']:03X}..0x{interval['end']:03X}: {prefix}{interval['cycles']} cycles "
                  f"({prog.cycles_to_time(interval['cycles'])}); assumes fixed clock and no asynchronous reset."]
    resources = prog.extra.get("resources")
    if resources:
        rom, ram, stack = resources["rom"], resources["ram"], resources["stack"]
        lines += ["", "Resources:",
                  f"  Program memory: {rom['programmed']}/{rom['size']} words programmed, {rom['reachable']} reachable, "
                  f"{rom['speculative']} speculative, {rom['free']} erased"]
        if rom["free_ranges"]:
            lines.append("  Erased ranges: " + ", ".join(f"0x{a:03X}-0x{b:03X}" if a != b else f"0x{a:03X}"
                                                         for a, b in rom["free_ranges"][:8])
                         + (" ..." if len(rom["free_ranges"]) > 8 else ""))
        lines.append(f"  RAM: {len(ram['accessed'])}/{ram['general_purpose']} general-purpose bytes accessed"
                     + ("; unresolved INDF accesses may reach others" if ram["unknown_indirect_access"] else ""))
        if ram["unaccessed"]:
            from ..analyzers.resources import _ranges
            lines.append("  Never accessed: " + ", ".join(f"0x{a:02X}-0x{b:02X}" if a != b else f"0x{a:02X}"
                                                          for a, b in _ranges(ram["unaccessed"])))
        chain = " -> ".join(prog.labels.get(e) or f"0x{e:03X}" for e in stack["deepest_call_chain"]) or "no calls"
        lines.append(f"  Call depth: {stack['chain_depth']}/{stack['hardware_levels']} levels ({chain})")
    checks = prog.extra.get("checks")
    if checks:
        lines += ["", "Firmware checks:"]
        wdt = checks["watchdog"]
        state = {None: "unknown (no configuration word)", True: "enabled", False: "disabled"}[wdt["enabled"]]
        lines.append(f"  Watchdog: {state}; CLRWDT at {len(wdt['clrwdt_sites'])} site(s), SLEEP at "
                     f"{len(wdt['sleep_sites'])} site(s); {len(wdt['unserviced_loops'])} inescapable loop(s) without CLRWDT")
        osc = checks["osccal"]
        if osc.get("applicable"):
            source = ("factory value from the reset vector" if osc.get("calibrated_from_reset_w") is not None
                      else "not proved to be the factory value")
            lines.append(f"  OSCCAL: written at {len(osc['write_sites'])} site(s); {source}")
        for test in checks["reset_causes"]["bit_tests"]:
            handler = test.get("handler")
            target = f" -> {prog.labels.get(handler) or hex(handler)}" if handler is not None else ""
            lines.append(f"  Reset cause test at 0x{test['address']:03X}{target}: {test['meaning']}")
        for item in checks["uninitialized_reads"]:
            if item["rotation_only"]: continue
            lines.append(f"  Possibly read before written: {reg(prog, item['register'])} at "
                         + ", ".join(f"0x{a:03X}" for a in item["reads"]))
        for item in checks["write_only_ram"]:
            lines.append(f"  Written but never read: {reg(prog, item['register'])}")
    lines += ["", "Speculative code, loop candidates and inferred intent require review; "
              "unknown computed jumps can leave discovery incomplete.",
              "Timing uses the selected clock; peripheral resets and oscillator tolerances can change observed behavior."]
    return "\n".join(lines) + "\n"
