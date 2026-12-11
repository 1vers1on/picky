"""Cross-reference listing: where each RAM variable, SFR bit and code label is used."""

from ..fmt import reg


def _plain(addresses):
    return ", ".join(f"0x{a:03X}" for a in sorted(addresses)) or "-"


def render(prog):
    out = [f"; Cross-reference for {prog.img.source} ({prog.dev.name})", ";", "; RAM variables"]
    for f, var in sorted(prog.variables.items()):
        out.append(f"{reg(prog, f):<20} 0x{f:02X}  {'; '.join(var.roles)}".rstrip())
        out.append(f"    read     {_plain(var.reads)}")
        out.append(f"    written  {_plain(var.writes)}")
        for b in sorted(set(var.bit_reads) | set(var.bit_writes)):
            if not var.bit_reads.get(b) and not var.bit_writes.get(b): continue
            label = var.bit_names.get(b, str(b))
            out.append(f"    bit {label:<8} tested {_plain(var.bit_reads.get(b, ()))}; set/cleared {_plain(var.bit_writes.get(b, ()))}")
        if var.indirect: out.append(f"    via INDF {_plain(var.indirect)}")
        for note in var.notes: out.append(f"    note     {note}")
    out += [";", "; Special function registers"]
    for f, name in sorted(prog.dev.sfr.items()):
        reads, writes = set(), set()
        for a in sorted(prog.code | prog.spec_code):
            i = prog.insns[a]
            if i.f != f or i.mnem == "tris": continue
            if i.reads_f() or i.mnem in ("btfsc", "btfss"): reads.add(a)
            if i.writes_f() or i.mnem in ("bcf", "bsf"): writes.add(a)
        if f == 6:
            writes |= {a for a in prog.code if prog.insns[a].mnem == "tris" and prog.insns[a].f == 6}
        if reads or writes:
            out.append(f"{name:<20} 0x{f:02X}")
            out.append(f"    read     {_plain(reads)}")
            out.append(f"    written  {_plain(writes)}{'  (includes TRIS)' if f == 6 and writes else ''}")
    out += [";", "; Code labels"]
    for a, name in sorted(prog.labels.items()):
        refs = prog.label_refs.get(a, set())
        fn = prog.functions.get(a)
        kind = f"  ({fn.role or fn.kind})" if fn else ""
        out.append(f"{name:<28} 0x{a:03X}{kind}")
        out.append(f"    referenced from {_plain(refs)}")
    return "\n".join(out) + "\n"
