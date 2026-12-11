"""Operand rendering shared by the emitters and analyzers."""

from __future__ import annotations

from .isa import Fmt, Insn


def hex8(v: int) -> str:
    return f"0x{v:02X}"


def hex12(v: int) -> str:
    return f"0x{v:03X}"


def bin8(v: int, width: int = 8) -> str:
    return "b'" + format(v, f"0{width}b") + "'"


def literal(prog, addr: int, k: int) -> str:
    style = getattr(prog, "literal_style", {}).get(addr, "hex") if prog is not None else "hex"
    if style == "bin":
        return bin8(k)
    if style == "dec":
        return f"d'{k}'"
    if style == "char" and 0x20 <= k < 0x7F and chr(k) not in "'\\":
        return f"'{chr(k)}'"
    return hex8(k)


def reg(prog, f: int, addr: int | None = None) -> str:
    """Symbolic name for file register f."""
    dev = prog.dev
    n = dev.reg_name(f)
    if n is not None:
        return n
    v = prog.variables.get(f)
    if v is not None and v.name:
        return v.name
    return hex8(f)


def bit(prog, f: int, b: int) -> str:
    dev = prog.dev
    n = dev.bit_name(f, b)
    if n is not None:
        return n
    v = prog.variables.get(f)
    if v is not None and b in v.bit_names and getattr(prog, "bit_symbols_ok", True):
        return v.bit_names[b]
    return str(b)


def reg_bit_text(prog, f: int, b: int) -> str:
    """Readable 'reg.bit' for comments."""
    dev = prog.dev
    n = dev.bit_name(f, b)
    if n is not None:
        if f == 3 or f == 6:
            return n
        return f"{reg(prog, f)}.{n}"
    v = prog.variables.get(f)
    if v is not None and b in v.bit_names:
        return v.bit_names[b]
    return f"{reg(prog, f)}.{b}"


def target(prog, t: int) -> str:
    lab = prog.labels.get(t) if prog.labels else None
    if lab and t in prog.img.words:
        return lab
    return hex12(t)


def operands(prog, addr: int, ins: Insn) -> str:
    if not ins.valid:
        return hex12(ins.word)
    fm = ins.fmt
    if fm == Fmt.NONE:
        return ""
    if fm == Fmt.TRIS:
        return prog.dev.tris_ports.get(ins.f, str(ins.f))
    if fm == Fmt.F:
        return reg(prog, ins.f, addr)
    if fm == Fmt.FD:
        return f"{reg(prog, ins.f, addr)}, {'F' if ins.d else 'W'}"
    if fm == Fmt.FB:
        return f"{reg(prog, ins.f, addr)}, {bit(prog, ins.f, ins.b)}"
    if fm == Fmt.K:
        return literal(prog, addr, ins.k)
    if fm in (Fmt.CALL, Fmt.GOTO):
        tgts = [d for d, k in prog.succ.get(addr, ()) if k in ("call", "goto")]
        if len(tgts) == 1:
            return target(prog, tgts[0])
        # unreachable or multi-page: show the encoded target in this page
        t = (addr & ~0x1FF & prog.dev.pc_mask) | ins.k
        if fm == Fmt.CALL:
            t = (addr & ~0x1FF & prog.dev.pc_mask) | (ins.k & 0xFF)
        lab = prog.labels.get(t)
        if lab and t in prog.img.words and (t & 0x1FF) == ins.k:
            return lab
        return hex12(ins.k)
    return ""
