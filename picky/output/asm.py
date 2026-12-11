"""gpasm-compatible assembly output that re-assembles to the identical image."""

from __future__ import annotations

from .. import __version__
from ..fmt import hex12, operands
from ..isa import Fmt
from ..loader import BLANK

COL_MNEM = 8
COL_OPS = 16
COL_COMMENT = 40


def _pad(s: str, col: int) -> str:
    return s + " " * (col - len(s)) if len(s) < col else s + " "


class AsmOptions:
    def __init__(self, addresses: bool = True, comments: bool = True, header: bool = True,
                 uppercase: bool = False, banners: bool = True, max_comment: int = 0):
        self.addresses = addresses
        self.comments = comments
        self.header = header
        self.uppercase = uppercase
        self.banners = banners
        self.max_comment = max_comment


def _box(lines: list[str], width: int = 78, ch: str = "-") -> list[str]:
    out = [";" + ch * (width - 1)]
    for ln in lines:
        out.append(("; " + ln).rstrip())
    out.append(";" + ch * (width - 1))
    return out


def header_lines(prog) -> list[str]:
    dev = prog.dev
    img = prog.img
    L: list[str] = []
    L.append(f"Disassembly of {img.source}  --  PICky {__version__}")
    L.append(f"Device : {dev.name}  ({dev.rom_words} words program memory, "
             f"{sum(h - l + 1 for l, h in dev.ram_ranges)} bytes RAM, {dev.stack_depth}-level stack)")
    L.append(f"Clock  : {prog.clock_hz / 1e6:g} MHz ({4e6 / prog.clock_hz:g} us per instruction cycle)")
    if img.fmt:
        L.append(f"Input  : {img.fmt}; {len(img.programmed())} programmed words")
    for n in img.notes:
        L.append(f"Note   : {n}")
    L.append("")
    if img.config is not None:
        L.append(f"Configuration word 0x{img.config:03X}:")
        for fld, sym, desc in dev.decode_config(img.config):
            L.append(f"  {fld.name:<6} {sym:<12} {desc}")
        unimpl = img.config & ~dev.config_implemented & 0xFFF
        if unimpl != (~dev.config_implemented & 0xFFF):
            L.append(f"  (unimplemented config bits are not all 1: 0x{img.config:03X})")
    else:
        L.append("Configuration word: not present in the input file")
    if img.idlocs:
        ids = " ".join(f"0x{img.idlocs.get(i, BLANK):03X}" for i in range(dev.idloc_count))
        L.append(f"ID locations: {ids}")
    hdr = prog.ann.get_header()
    if hdr:
        L.append("")
        L.append("Program overview:")
        for h in hdr:
            L.append(f"  {h}" if not h.startswith(" ") else h)
    # functions
    if prog.functions:
        L.append("")
        L.append("Routines:")
        for e in sorted(prog.functions):
            fn = prog.functions[e]
            name = prog.labels.get(e, hex12(e))
            desc = fn.role or fn.kind
            extra = ""
            if fn.callers:
                extra = f"; called from {len(fn.callers)} site(s)"
            if fn.kind not in ("main",) and not fn.returns:
                extra += "; no return discovered"
            L.append(f"  0x{e:03X} {name:<22} {desc}{extra}")
    if prog.variables:
        L.append("")
        L.append("RAM variables:")
        for a in sorted(prog.variables):
            v = prog.variables[a]
            roles = ", ".join(v.roles) if v.roles else ""
            L.append(f"  0x{a:02X} {v.name:<22} {roles}".rstrip())
    if prog.findings or prog.analyzer_errors:
        L.append("")
        L.append("Findings:")
        order = {"error": 0, "warning": 1, "info": 2}
        for fd in sorted(prog.findings, key=lambda f: (order.get(f.severity, 3), f.addr if f.addr is not None else -1)):
            where = f"0x{fd.addr:03X}: " if fd.addr is not None else ""
            L.append(f"  [{fd.severity}] {where}{fd.text}")
        for e in prog.analyzer_errors:
            L.append(f"  [internal] analyzer failed: {e.splitlines()[0]}")
    return L


def render(prog, opts: AsmOptions | None = None) -> str:
    opts = opts or AsmOptions()
    dev = prog.dev
    img = prog.img
    out: list[str] = []
    if opts.header:
        out.extend(_box(header_lines(prog), ch="="))
        out.append("")
    out.append(_pad("", COL_MNEM) + _pad("list", COL_OPS - COL_MNEM) + f"p={dev.gpasm_name}")
    out.append(_pad("", COL_MNEM) + f"#include <{dev.include}>")
    if img.config is not None:
        expr = dev.config_expression(img.config)
        line = _pad("", COL_MNEM) + _pad("__config", COL_OPS - COL_MNEM)
        if expr:
            out.append(_pad(line + expr, COL_COMMENT) + f"; 0x{img.config:03X}")
        else:
            out.append(_pad(line + f"0x{img.config:03X}", COL_COMMENT) + "; raw value (nonstandard bits)")
    # __idlocs can only express 4-bit ID words; anything else is written with ORG/DW at the end
    raw_ids = bool(img.idlocs) and (len(img.idlocs) != dev.idloc_count or
                                    any(w > 0xF for w in img.idlocs.values()))
    if img.idlocs and not raw_ids:
        val = 0
        for i in range(dev.idloc_count):
            val = (val << 4) | (img.idlocs[i] & 0xF)
        out.append(_pad("", COL_MNEM) + _pad("__idlocs", COL_OPS - COL_MNEM) + f"0x{val:04X}")
    out.append("")

    # RAM symbols
    if prog.variables:
        out.append("; ---- RAM variables " + "-" * 58)
        for a in sorted(prog.variables):
            v = prog.variables[a]
            c = ", ".join(v.roles) if v.roles and opts.comments else ""
            line = _pad(v.name, COL_OPS + 8) + _pad("equ", 8) + f"0x{a:02X}"
            out.append((_pad(line, COL_COMMENT) + "; " + c) if c else line)
            for b in sorted(v.bit_names):
                bl = _pad(v.bit_names[b], COL_OPS + 8) + _pad("equ", 8) + f"{b}"
                out.append(_pad(bl, COL_COMMENT) + f"; bit {b} of {v.name}" if opts.comments else bl)
        out.append("")

    words = img.words
    emit_addrs = sorted(a for a, w in words.items() if w != BLANK or prog.is_code(a))
    prev = None
    prev_owner = None
    for a in emit_addrs:
        ins = prog.insns[a]
        if prev is None or a != prev + 1:
            out.append("")
            out.append(_pad("", COL_MNEM) + _pad("org", COL_OPS - COL_MNEM) + hex12(a))
        prev = a
        fn = prog.functions.get(a)
        owner = prog.primary_owner(a)
        if (opts.banners and fn is None and owner is not None and prev_owner is not None
                and owner != prev_owner and owner in prog.functions):
            out.append("")
            out.append(f"; ---- {prog.labels.get(owner, hex12(owner))} (continued) " + "-" * 40)
        if owner is not None:
            prev_owner = owner
        if fn is not None and opts.banners:
            out.append("")
            name = prog.labels.get(a, hex12(a))
            bl = [f"{name}  ({fn.role or fn.kind})"]
            if opts.comments:
                bl.extend(fn.summary)
                if fn.callers:
                    cs = ", ".join(f"0x{c:03X}" for c in sorted(fn.callers))
                    bl.append(f"called from: {cs}")
                if fn.callees:
                    cl = ", ".join(prog.labels.get(c, hex12(c)) for c in sorted(fn.callees))
                    bl.append(f"calls: {cl}")
            out.extend(_box(bl))
        if opts.comments:
            for ln in prog.ann.get_before(a):
                out.append(("; " + ln).rstrip() if ln else ";")
        lab = prog.labels.get(a)
        if lab:
            out.append(lab + ":")
        code = prog.is_code(a)
        if ins.valid and (code or opts_emit_unreached_as_insn(prog, a)):
            mnem = ins.mnem.upper() if opts.uppercase else ins.mnem
            ops = operands(prog, a, ins)
            body = _pad("", COL_MNEM) + (_pad(mnem, COL_OPS - COL_MNEM) + ops if ops else mnem)
        else:
            body = _pad("", COL_MNEM) + _pad("dw", COL_OPS - COL_MNEM) + hex12(ins.word)
        parts: list[str] = []
        if opts.comments:
            if a in prog.spec_code:
                parts.append("[speculative code; not reached from known entries]")
            if not code:
                if a in prog.table_padding:
                    disp, idx = prog.table_entries.get(a, (None, -1))
                    parts.append(f"[table entry {idx}, never selected]")
                elif ins.valid:
                    parts.append("[unreached]")
                else:
                    parts.append(f"[data] {ins.note}" if ins.note else "[data]")
            parts.extend(prog.ann.get_inline(a))
        text = "; ".join(parts)
        if opts.max_comment and len(text) > opts.max_comment:
            text = text[: opts.max_comment - 3] + "..."
        if opts.addresses:
            text = f"{a:03X}:{ins.word:03X}" + ("  " + text if text else "")
        out.append(_pad(body, COL_COMMENT) + "; " + text if text else body)

    if raw_ids:
        out.append("")
        out.append("; ---- ID locations " + "-" * 59)
        out.append(_pad("", COL_MNEM) + _pad("errorlevel", COL_OPS - COL_MNEM) + "-220"
                   + "             ; ID words lie outside program memory")
        for i, value in sorted(img.idlocs.items()):
            out.append(_pad("", COL_MNEM) + _pad("org", COL_OPS - COL_MNEM) + hex12(dev.idloc_addr + i))
            out.append(_pad("", COL_MNEM) + _pad("dw", COL_OPS - COL_MNEM) + hex12(value))
    out.append("")
    out.append(_pad("", COL_MNEM) + "end")
    return "\n".join(out) + "\n"


def opts_emit_unreached_as_insn(prog, a: int) -> bool:
    """Unreached but valid words are printed as instructions unless they look like data."""
    looks_data = getattr(prog, "data_words", None)
    if looks_data is not None and a in looks_data:
        return False
    return True
