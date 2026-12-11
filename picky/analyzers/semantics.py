"""Per-instruction pseudo-C comments plus known values from the dataflow engine."""

from __future__ import annotations

from .. import values as V
from ..fmt import hex8, reg, reg_bit_text
from ..isa import Fmt

NAME = "semantics"
ORDER = 90


def _known(m: int) -> str | None:
    s = V.single(m)
    return hex8(s) if s is not None else None


def describe_insn(prog, a: int) -> str:
    ins = prog.insns[a]
    m = ins.mnem
    st = prog.states.get(a)
    if not ins.valid:
        return f"invalid opcode ({ins.note})"
    if m == "nop":
        return "no operation (1 cycle)"
    if m == "clrw":
        return "W = 0"
    if m == "option":
        return "OPTION = W"
    if m == "sleep":
        return "power down; wake-up (WDT time-out or pin change) resets the chip"
    if m == "clrwdt":
        return "reset watchdog timer"
    if m == "tris":
        return f"TRIS {ins.f} = W" if ins.f != 6 else "TRISGPIO = W"
    if ins.fmt == Fmt.K:
        k = ins.k
        if m == "movlw":
            return f"W = {hex8(k)}"
        if m == "retlw":
            return f"return {hex8(k)} (in W)"
        op = {"andlw": "&", "iorlw": "|", "xorlw": "^"}[m]
        return f"W {op}= {hex8(k)}"
    if m == "call":
        return ""
    if m == "goto":
        return ""
    f = ins.f
    r = reg(prog, f)
    if f == 0 and st is not None:
        fsr = V.single(st.r[4])
        if fsr is not None:
            r = f"*FSR ({reg(prog, fsr)})" if fsr else "*FSR"
        else:
            r = "*FSR"
    if m == "movwf":
        if f == 2:
            return "PC = page_base | W; PC<8> cleared (computed jump)"
        return f"{r} = W"
    if m == "clrf":
        return f"{r} = 0"
    if ins.fmt == Fmt.FB:
        bt = reg_bit_text(prog, f, ins.b)
        if f == 0:
            bt = f"{r}.{ins.b}"
        if m == "bcf":
            return f"{bt} = 0"
        if m == "bsf":
            return f"{bt} = 1"
        if m == "btfsc":
            return f"skip next if {bt} == 0"
        return f"skip next if {bt} == 1"
    d = ins.d
    dst = "W" if d == 0 else r
    if m == "movf":
        return f"W = {r}" if d == 0 else f"test {r} (Z = {r} == 0)"
    if m == "addwf":
        if f == 2 and d:
            return "PC = page_base | ((PC + 1 + W) & 0xFF); PC<8> cleared"
        return f"{r} += W" if d else f"W = {r} + W"
    if m == "subwf":
        return (f"{r} -= W" if d else f"W = {r} - W") + " (C = no borrow)"
    if m in ("andwf", "iorwf", "xorwf"):
        op = {"andwf": "&", "iorwf": "|", "xorwf": "^"}[m]
        return f"{r} {op}= W" if d else f"W = {r} {op} W"
    if m == "comf":
        return f"{dst} = ~{r}"
    if m == "incf":
        return f"{r}++" if d else f"W = {r} + 1"
    if m == "decf":
        return f"{r}--" if d else f"W = {r} - 1"
    if m == "decfsz":
        return f"if (--{r} == 0) skip next" if d else f"W = {r} - 1; skip next if 0"
    if m == "incfsz":
        return f"if (++{r} == 0) skip next" if d else f"W = {r} + 1; skip next if 0"
    if m == "rlf":
        return f"{dst} = {r} << 1 | C; C = bit 7"
    if m == "rrf":
        return f"{dst} = {r} >> 1 | C << 7; C = bit 0"
    if m == "swapf":
        return f"{dst} = swap nibbles of {r}"
    return ""


def run(prog) -> None:
    for a in sorted(prog.code | prog.spec_code):
        ins = prog.insns[a]
        text = describe_insn(prog, a)
        if not text:
            continue
        # append the known resulting value where useful
        if ins.valid and ins.mnem not in ("movlw", "retlw", "clrw", "clrf", "goto", "call") and a in prog.code:
            post = prog.post_state(a)
            if post is not None:
                if ins.writes_w():
                    kv = _known(post.w)
                    if kv is not None:
                        text += f"  -> W = {kv}"
                elif ins.writes_f() and ins.f is not None and ins.f >= 7 and ins.fmt != Fmt.FB:
                    kv = _known(post.r[ins.f]) if ins.f < len(post.r) else None
                    if kv is not None:
                        text += f"  -> {kv}"
            pre = prog.states.get(a)
            if pre is not None and ins.mnem == "movwf" and ins.f != 2 and "->" not in text:
                kv = _known(pre.w)
                if kv is not None:
                    text += f"  -> {kv}"
        prog.ann.add_inline(a, text, prio=10)
