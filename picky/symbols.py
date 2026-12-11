"""User symbol files: name what you have figured out, re-run, and the whole
disassembly (labels, operands, comments, pseudo-C) picks the names up.

Format, one directive per line ('#' or ';' starts a comment):

    label   0x00A  delay_ms            ; optional comment shown above the routine
    var     0x07   tx_byte             ; optional role text
    bit     0x0A   3  FLAG_READY
    comment 0x012  text shown above the instruction at 0x012
    entry   0x100                      ; extra code entry point (e.g. reached only via a computed jump)
    clock   4MHz
"""

from __future__ import annotations

from dataclasses import dataclass, field
import argparse


@dataclass
class Symbols:
    labels: dict[int, tuple[str, str]] = field(default_factory=dict)
    vars: dict[int, tuple[str, str]] = field(default_factory=dict)
    bits: dict[tuple[int, int], str] = field(default_factory=dict)
    comments: dict[int, list[str]] = field(default_factory=dict)
    entries: list[int] = field(default_factory=list)
    clock_hz: int | None = None


class SymbolError(Exception):
    pass


def parse(text: str) -> Symbols:
    from .cli import parse_clock
    sy = Symbols()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        note = ""
        if ";" in line:
            line, note = line.split(";", 1)
            note = note.strip()
        parts = line.split()
        kw = parts[0].lower()
        try:
            sizes = {"label": 3, "var": 3, "bit": 4, "entry": 2, "clock": 2}
            if kw in sizes and len(parts) != sizes[kw]:
                raise ValueError("wrong number of operands")
            if kw == "label":
                sy.labels[int(parts[1], 0)] = (parts[2], note)
            elif kw == "var":
                sy.vars[int(parts[1], 0)] = (parts[2], note)
            elif kw == "bit":
                sy.bits[(int(parts[1], 0), int(parts[2], 0))] = parts[3]
            elif kw == "comment":
                if len(parts) < 3:
                    raise ValueError("missing comment text")
                sy.comments.setdefault(int(parts[1], 0), []).append(" ".join(parts[2:]) +
                                                                     (f" ; {note}" if note else ""))
            elif kw == "entry":
                sy.entries.append(int(parts[1], 0))
            elif kw == "clock":
                sy.clock_hz = parse_clock(parts[1])
            else:
                raise SymbolError(f"line {n}: unknown directive {parts[0]!r}")
            if kw in ("label", "var", "bit", "entry", "comment") and int(parts[1], 0) < 0:
                raise ValueError("negative address")
            if kw == "bit" and not 0 <= int(parts[2], 0) <= 7:
                raise ValueError("bit must be 0..7")
        except (IndexError, ValueError, argparse.ArgumentTypeError) as e:
            raise SymbolError(f"line {n}: cannot parse {raw.strip()!r}") from e
    return sy


def load(path: str) -> Symbols:
    with open(path) as fh:
        return parse(fh.read())


def apply(prog, sy: Symbols) -> None:
    """Apply user symbols with top priority (after analyzers have run)."""
    for a, (name, note) in sy.labels.items():
        if not 0 <= a < prog.dev.rom_words:
            raise ValueError(f"symbol label address 0x{a:X} is outside program memory")
        prog.suggest_name(a, name, 100)
        if note:
            fn = prog.functions.get(a)
            if fn is not None:
                if note not in fn.summary:
                    fn.summary.insert(0, note)
            else:
                prog.ann.add_before(a, note, prio=0)
    for f, (name, note) in sy.vars.items():
        if not prog.dev.is_gpr(f):
            raise ValueError(f"symbol variable address 0x{f:X} is not general-purpose RAM")
        var = prog.variables.get(f)
        if var is None:
            from .program import Variable
            var = prog.variables[f] = Variable(f)
        prog.suggest_var_name(f, name, 100)
        if note and note not in var.roles:
            var.roles.insert(0, note)
    for (f, b), name in sy.bits.items():
        if not prog.dev.is_gpr(f):
            raise ValueError(f"symbol bit address 0x{f:X} is not general-purpose RAM")
        var = prog.variables.get(f)
        if var is None:
            from .program import Variable
            var = prog.variables[f] = Variable(f)
        var.bit_names[b] = name
    for a, lines in sy.comments.items():
        for ln in lines:
            prog.ann.add_before(a, ln, prio=0)
