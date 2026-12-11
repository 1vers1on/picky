"""Command line interface for the standalone assembler."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

from . import AssemblyError, assemble
from .core import _IDENT


def parser():
    from .. import __version__
    p = argparse.ArgumentParser(prog="picky asm", description="Built-in absolute assembler for baseline 12-bit PICs.")
    p.add_argument("input", help="assembly source, or - for standard input")
    p.add_argument("-o", "--output", help="output file (default: input name with .hex/.bin); - writes to stdout")
    p.add_argument("-d", "-p", "--device", help="target device (otherwise selected by LIST/PROCESSOR, default 12C508A)")
    p.add_argument("-f", "--format", default="inhx32", choices=["hex", "inhx32", "inhx8m", "inhx16", "bin"],
                   help="output format; bin contains full program ROM, excluding ID locations")
    p.add_argument("-I", "--include", action="append", default=[], metavar="DIR", help="include search directory (repeatable)")
    p.add_argument("-D", "--define", action="append", default=[], metavar="NAME[=VALUE]", help="text definition (repeatable)")
    p.add_argument("--radix", choices=["hex", "dec", "oct", "bin"], default="hex", help="default number radix (default hex)")
    p.add_argument("--ignore-case", action="store_true", help="case-insensitive user symbols (default: case-sensitive)")
    p.add_argument("--listing", metavar="FILE", help="write address/opcode listing with source locations")
    p.add_argument("--map", metavar="FILE", help="write user symbol map")
    p.add_argument("--expanded", metavar="FILE", help="write flattened source after macros/conditionals/includes")
    p.add_argument("--byte-order", choices=["little", "big"], default="little", help="binary word order")
    p.add_argument("--binary-config", action="store_true", help="append the config word to a binary ROM dump")
    p.add_argument("--verify", action="store_true", help="independently assemble with gpasm and compare before writing outputs")
    p.add_argument("--warnings-as-errors", action="store_true")
    p.add_argument("-V", "--version", action="version", version=f"PICky assembler {__version__}")
    return p


def _write_outputs(outputs, input_path):
    destinations, prepared = set(), []
    try:
        for name, data in outputs:
            if name == "-":
                if "-" in destinations: raise ValueError("only one output can use standard output")
                destinations.add("-")
                continue
            target = Path(name).resolve()
            if target == input_path: raise ValueError("an output would overwrite the input source")
            if target in destinations: raise ValueError(f"duplicate output path: {target}")
            if target.is_dir(): raise ValueError(f"output is a directory: {target}")
            destinations.add(target)
            fd, temp = tempfile.mkstemp(prefix=".picky_", dir=target.parent)
            prepared.append((temp, target))
            with os.fdopen(fd, "wb") as stream:
                stream.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        for temp, target in prepared: os.replace(temp, target)
        for name, data in outputs:
            if name == "-":
                if isinstance(data, bytes): sys.stdout.buffer.write(data)
                else: sys.stdout.write(data)
    finally:
        for temp, _target in prepared:
            if os.path.exists(temp): os.unlink(temp)


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    defines = {}
    for definition in args.define:
        name, _, value = definition.partition("=")
        if not _IDENT.fullmatch(name): p.error(f"invalid definition name {name!r}")
        defines[name] = value if _ else "1"
    path = Path(args.input).resolve() if args.input != "-" else None
    filename = str(path) if path else "<stdin>"
    try:
        source = path.read_text(encoding="utf-8-sig") if path else sys.stdin.read()
        result = assemble(source, args.device, filename=filename, include_paths=args.include,
                          defines=defines, radix={"hex": 16, "dec": 10, "oct": 8, "bin": 2}[args.radix],
                          ignore_case=args.ignore_case)
        for diagnostic in result.diagnostics: print(str(diagnostic), file=sys.stderr)
        if args.warnings_as_errors and any(d.severity == "warning" for d in result.diagnostics):
            print("picky asm: warnings treated as errors; no output written", file=sys.stderr)
            return 1
        if args.verify:
            from ..verify import assemble as gpasm_assemble, compare_images
            from ..loader import load_hex_text
            search = [str(path.parent if path else Path.cwd())] + args.include
            hex_text, messages = gpasm_assemble(source, result.image.device.gpasm_name,
                                              include_paths=search, defines=defines, radix=args.radix,
                                              ignore_case=args.ignore_case)
            if hex_text is None:
                print("picky asm: gpasm verification failed:\n" + messages, file=sys.stderr)
                return 3
            other = load_hex_text(hex_text, result.image.device, "little", False)
            diffs = compare_images(result.image, other)
            if diffs:
                print("picky asm: gpasm mismatch:\n" + "\n".join(diffs[:20]), file=sys.stderr)
                return 3
            print("verify: OK - built-in assembler and gpasm images are identical", file=sys.stderr)
        if args.binary_config and args.format != "bin": p.error("--binary-config requires --format bin")
        if args.format == "bin":
            data = result.to_binary(args.byte_order, include_config=args.binary_config)
            if result.image.idlocs or (result.image.config is not None and not args.binary_config):
                print("picky asm: binary ROM output omits ID/config metadata; HEX preserves the complete image", file=sys.stderr)
        else:
            data = result.to_hex("inhx32" if args.format == "hex" else args.format)
        output = args.output or (str(path.with_suffix(".bin" if args.format == "bin" else ".hex")) if path else "-")
        outputs = [(output, data)]
        if args.listing: outputs.append((args.listing, result.listing_text()))
        if args.map: outputs.append((args.map, result.map_text()))
        if args.expanded: outputs.append((args.expanded, result.expanded_text()))
        _write_outputs(outputs, path)
        return 0
    except (AssemblyError, OSError, ValueError, KeyError) as exc:
        print(f"picky asm: {exc}", file=sys.stderr)
        return 1
