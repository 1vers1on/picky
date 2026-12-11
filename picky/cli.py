"""Command line interface."""

from __future__ import annotations

import argparse
import math
import sys

from . import __version__
from .device import DEVICES, get_device
from .loader import LoadError, load
from .program import Program


def parse_int(s: str) -> int:
    return int(s, 0)


def parse_clock(s: str) -> int:
    t = s.strip().lower().replace(" ", "")
    mult = 1
    for suf, m in (("mhz", 1_000_000), ("khz", 1_000), ("hz", 1), ("m", 1_000_000), ("k", 1_000)):
        if t.endswith(suf):
            t = t[: -len(suf)]
            mult = m
            break
    try:
        value = float(t) * mult
        if not math.isfinite(value) or value < 1:
            raise ValueError
        return int(value)
    except (ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError("clock must be a positive frequency, e.g. 4MHz") from exc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="picky",
        description="Analysing disassembler for the PIC12C508A (and other 12-bit baseline PICs). "
                    "Produces gpasm-compatible source that re-assembles to the identical image, "
                    "annotated with inferred structure and behaviour.",
        epilog="Assembler: picky asm source.asm -o output.hex. Run picky asm --help for assembly options.")
    p.add_argument("input", help="Intel HEX (INHX8M/INHX32/INHX16) or raw binary dump")
    p.add_argument("-o", "--output", help="output file (default: stdout)")
    p.add_argument("-d", "--device", default="PIC12C508A",
                   help=f"target device (default PIC12C508A; known: {', '.join(DEVICES)})")
    p.add_argument("-c", "--clock", default=None, type=parse_clock,
                   help="oscillator frequency, e.g. 4MHz, 32768Hz (default: 4 MHz)")
    p.add_argument("-f", "--format", default="asm", choices=["asm", "json", "report", "lst", "dot", "callgraph", "xref", "c"],
                   help="output format (dot: basic-block CFG; callgraph: routine call graph; "
                        "xref: cross-reference; c: low-level pseudo-C)")
    p.add_argument("--entry", action="append", type=parse_int, default=[],
                   help="extra code entry point address (repeatable)")
    p.add_argument("--byte-order", choices=["auto", "little", "big"], default="auto")
    p.add_argument("--input-format", choices=["auto", "hex", "bin"], default="auto")
    p.add_argument("--hex-addressing", choices=["auto", "byte", "word"], default="auto",
                   help="override ambiguous HEX record addressing (INHX16 is detected automatically)")
    p.add_argument("--no-addresses", action="store_true", help="omit address:opcode comment column")
    p.add_argument("--no-comments", action="store_true", help="plain disassembly without analysis comments")
    p.add_argument("--no-header", action="store_true", help="omit the summary header block")
    p.add_argument("--upper", action="store_true", help="upper-case mnemonics")
    p.add_argument("--analyzers", help="comma separated subset of analyzers to run")
    p.add_argument("--list-analyzers", action="store_true", help="list available analyzers and exit")
    p.add_argument("-s", "--symbols", help="symbol file with your own names/comments (see picky/symbols.py)")
    p.add_argument("--verify", action="store_true",
                   help="re-assemble the output and compare against the input image (built-in by default)")
    p.add_argument("--verify-engine", choices=["builtin", "gpasm", "both"], default="builtin",
                   help="assembler used by --verify (default builtin)")
    p.add_argument("-V", "--version", action="version", version=f"PICky {__version__}")
    return p


def make_output(prog: Program, args) -> str:
    fmt = args.format.lower()
    if fmt == "asm":
        from .output.asm import AsmOptions, render
        return render(prog, AsmOptions(addresses=not args.no_addresses, comments=not args.no_comments,
                                       header=not args.no_header, uppercase=args.upper))
    import importlib
    try:
        mod = importlib.import_module(f".output.{fmt}", __package__)
    except ModuleNotFoundError:
        raise SystemExit(f"picky: unknown output format {fmt!r}")
    return mod.render(prog)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] in ("asm", "assemble"):
        from .assembler.cli import main as assemble_main
        return assemble_main(argv[1:])
    if argv and argv[0] in ("disasm", "disassemble"):
        argv = argv[1:]
    if "--list-analyzers" in argv:
        from .analyzers import discover
        for mod in discover():
            print(f"{mod.NAME}: {mod.__doc__.splitlines()[0]}")
        return 0
    args = parser.parse_args(argv)
    try:
        dev = get_device(args.device)
    except KeyError as e:
        print(f"picky: {e}", file=sys.stderr)
        return 2
    try:
        img = load(args.input, dev, byte_order=args.byte_order, fmt=args.input_format,
                   word_addressed={"auto": None, "byte": False, "word": True}[args.hex_addressing])
    except (OSError, LoadError) as e:
        print(f"picky: cannot load {args.input}: {e}", file=sys.stderr)
        return 1
    analyzers = [s.strip() for s in args.analyzers.split(",")] if args.analyzers is not None else None
    if analyzers is not None:
        from .analyzers import discover
        unknown = set(analyzers) - {mod.NAME for mod in discover()}
        if unknown:
            parser.error("unknown analyzer(s): " + ", ".join(sorted(unknown)))
    if any(a < 0 or a >= dev.rom_words for a in args.entry):
        parser.error(f"entry addresses must lie in 0..0x{dev.pc_mask:X} (word addresses)")
    symbols = None
    if args.symbols:
        from .symbols import SymbolError, load as load_symbols
        try:
            symbols = load_symbols(args.symbols)
        except (OSError, SymbolError) as e:
            print(f"picky: cannot load symbols: {e}", file=sys.stderr)
            return 1
    try:
        prog = Program.build(img, clock_hz=args.clock, extra_entries=args.entry, analyzers=analyzers,
                             symbols=symbols)
        text = make_output(prog, args)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
        else:
            sys.stdout.write(text)
    except (OSError, ValueError) as exc:
        print(f"picky: {exc}", file=sys.stderr)
        return 1
    for e in prog.analyzer_errors:
        print(f"picky: warning: analyzer error: {e.splitlines()[0]}", file=sys.stderr)
    if args.verify:
        from .verify import verify_roundtrip
        ok, msg = verify_roundtrip(prog, text if args.format == "asm" else None, assembler=args.verify_engine)
        print(msg, file=sys.stderr)
        return 0 if ok else 3
    return 0
