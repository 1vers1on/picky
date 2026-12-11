"""Evidence-based hardware, table and instruction idiom annotations."""

from __future__ import annotations

import json

from .. import values as V
from ..fmt import reg

NAME = "behavior"
ORDER = 20


def _role(prog, f, role, name=None):
    var = prog.variables.get(f)
    if var is not None:
        if role not in var.roles:
            var.roles.append(role)
        if name:
            prog.suggest_var_name(f, name, 30)


def run(prog):
    io = []
    counters = set()
    reads, writes = set(), set()
    for a in sorted(prog.code | prog.spec_code):
        ins = prog.insns[a]
        m = ins.mnem
        st = prog.states.get(a)
        w = V.single(prog.w_at(a))
        prev = prog.insns.get(a - 1)
        if m == "tris" and ins.f == 6:
            if w is not None:
                outputs = [f"GP{b}" for b in (0, 1, 2, 4, 5) if not w & (1 << b)]
                inputs = [f"GP{b}" for b in range(6) if w & (1 << b) or b == 3]
                text = f"TRIS=0x{w & 63:02X}: requested outputs {', '.join(outputs) or 'none'}; inputs {', '.join(inputs)}"
                prog.ann.add_before(a, text)
                prog.ann.add_before(a, "Pin availability also depends on oscillator, MCLR and T0CS settings.")
                io.append({"address": a, "register": "TRIS", "value": w & 63,
                           "requested_outputs": outputs, "inputs": inputs})
            if prev and prev.mnem == "movf" and prev.d == 0:
                _role(prog, prev.f, "TRIS direction shadow; possibly open-drain I/O", "tris_shadow")
            if prev and prev.mnem == "movlw":
                prog.literal_style[a - 1] = "bin"
        elif m == "option" and w is not None:
            psa = bool(w & 8)
            ratio = (1 << (w & 7)) if psa else (2 << (w & 7))
            source = "external T0CKI on GP2" if w & 32 else "instruction clock (Fosc/4)"
            text = (f"TMR0 source: {source}; prescaler 1:{ratio} assigned to {'WDT' if psa else 'TMR0'}; "
                    f"weak pull-ups {'off' if w & 64 else 'on (GP0/GP1/GP3)'}; "
                    f"pin-change wake {'off' if w & 128 else 'on (GP0/GP1/GP3)'}")
            prog.ann.add_before(a, text)
            io.append({"address": a, "register": "OPTION", "value": w, "description": text})
            if not w & 32:
                tick = 1 if psa else ratio
                prog.ann.add_before(a, f"TMR0 tick {prog.cycles_to_time(tick)}; overflow every "
                                      f"{prog.cycles_to_time(tick * 256)} after settling (no reload).")
            if prev and prev.mnem == "movlw":
                prog.literal_style[a - 1] = "bin"
        if ins.f == 6 and m != "tris":
            if ins.reads_f():
                reads.add(a)
            if ins.writes_f():
                writes.add(a)
                if ins.reads_f():
                    prog.ann.add_inline(a, "read-modify-write reads pin levels, then writes the entire latch", 60)
            if m == "movwf" and prev and prev.mnem == "movf" and prev.d == 0:
                _role(prog, prev.f, "GPIO output shadow/copy source", "gpio_shadow")
        if ins.f == 5 and ins.writes_f():
            prog.ann.add_inline(a, "load oscillator calibration register", 40)
        if ins.f == 0:
            fx = prog.facts.get(a)
            if fx and fx.indirect and V.count(fx.indirect) <= 12:
                names = ", ".join(reg(prog, f) for f in V.values(fx.indirect))
                prog.ann.add_inline(a, f"possible INDF targets: {names}", 40)
        if m in ("decfsz", "incfsz") and ins.d == 1 and prog.dev.is_gpr(ins.f):
            counters.add(ins.f)
            _role(prog, ins.f, "zero-terminating loop counter", f"counter_{ins.f:02X}")
        if m in ("rrf", "rlf") and prog.dev.is_gpr(ins.f):
            direction = "right" if m == "rrf" else "left"
            _role(prog, ins.f, f"rotated {direction} through carry")
        if m == "goto" and prog.succ.get(a) == [(a + 1, "goto")]:
            prog.ann.add_inline(a, "2-cycle timing pad (branch to next instruction)", 40)
        if m in ("btfsc", "btfss"):
            nxt = prog.insns.get(a + 1)
            if nxt and nxt.mnem == "goto" and (a + 1, a, "goto") in prog.all_edges:
                bit = prog.dev.bit_name(ins.f, ins.b) or str(ins.b)
                value = 0 if m == "btfsc" else 1
                prog.ann.add_before(a, f"Polling loop: wait until {reg(prog, ins.f)}.{bit} == {value}.")
                prog.suggest_name(a, f"wait_{reg(prog, ins.f)}_{bit}_{value}", 25)
    for loop in prog.loops:
        if not loop.get("natural", True):
            continue
        tail = loop["tail"]
        term = prog.insns.get(tail - 1)
        if term and term.mnem in ("decfsz", "incfsz") and term.d == 1:
            prog.ann.add_before(loop["head"], f"Counted loop: {reg(prog, term.f)} "
                                f"{'decrements' if term.mnem == 'decfsz' else 'increments'} to zero.", 40)
    table_info = []
    for a, tbl in sorted(prog.tables.items()):
        addresses = sorted(set(tbl.targets + tbl.padding), key=lambda t: (t - tbl.first) & 255)
        text = f"Computed dispatch: {len(tbl.targets)} possible target(s), {tbl.kind}; {tbl.method}"
        prog.ann.add_before(a, text)
        info = {"dispatch": a, "kind": tbl.kind, "method": tbl.method, "targets": tbl.targets}
        values = [prog.insns[t].k if t in prog.insns and prog.insns[t].mnem == "retlw" else None for t in addresses]
        contiguous = all(((t - tbl.first) & 255) == i for i, t in enumerate(addresses))
        if tbl.kind == "retlw" and contiguous and len(values) >= 3 and None not in values:
            body = values[:-1] if values[-1] == 0 else values
            if len(body) >= 3 and all(32 <= v < 127 or v in (9, 10, 13) for v in body):
                string = "".join(map(chr, body))
                prog.ann.add_before(a, f"Possible ASCII {'NUL-terminated ' if values[-1] == 0 else ''}string: "
                                          + json.dumps(string))
                info["possible_string"] = string
                owner = prog.primary_owner(a)
                if (owner is not None and prog.functions[owner].kind == "table"
                        and (values[-1] == 0 or len(body) >= 8)):
                    prog.suggest_name(owner, f"text_table_{owner:03X}", 35)
            for t, val in zip(addresses, values):
                prog.ann.add_inline(t, f"table[{(t - tbl.first) & 255}] = 0x{val:02X}", 35)
                if 32 <= val < 127:
                    prog.ann.add_inline(t, f"ASCII {json.dumps(chr(val))}", 40)
        table_info.append(info)
        for note in tbl.notes:
            prog.ann.add_before(a, note, 45)
    for fn in prog.functions.values():
        fn_reads, fn_writes = set(), set()
        for f, var in prog.variables.items():
            if (var.reads | set().union(*var.bit_reads.values())) & fn.addrs:
                fn_reads.add(f)
            if (var.writes | set().union(*var.bit_writes.values())) & fn.addrs:
                fn_writes.add(f)
        ops = [prog.insns[a] for a in sorted(fn.addrs) if a in prog.insns]
        if any(i.mnem in ("rrf", "rlf") for i in ops) and any(i.f == 6 for i in ops):
            fn.summary.append("Possible serial/bit-stream routine: rotates data through carry and accesses GPIO.")
    if io:
        prog.ann.add_header(f"{len(io)} decoded I/O configuration write(s); GPIO read at {len(reads)} "
                            f"site(s), written at {len(writes)} site(s).")
    if prog.tables:
        prog.ann.add_header(f"{len(prog.tables)} computed dispatch/lookup table(s) identified.")
    if any(prog.insns[a].mnem == "sleep" for a in prog.code):
        prog.ann.add_header("Enters SLEEP; enabled wake-up sources restart execution at the reset vector.")
    if prog.img.config is not None and not prog.img.config & 8:
        prog.add_finding(None, "warning", "Code protection is enabled; a programmer readback may not contain the original code.", NAME)
    prog.extra[NAME] = {"io_setup": io, "tables": table_info, "counters": sorted(counters),
                        "gpio_read_sites": sorted(reads), "gpio_write_sites": sorted(writes)}
