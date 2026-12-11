"""Analyzer plug-ins.

Each analyzer module exposes ``NAME`` (str), ``ORDER`` (int, lower runs
first) and ``run(prog: Program) -> None``.  Analyzers read the Program
database (see picky/program.py) and contribute through it:

  prog.ann.add_inline(addr, text, prio)    end-of-line comment
  prog.ann.add_before(addr, text, prio)    comment line(s) above an instruction
  prog.ann.add_header(text, prio)          program summary lines (file header)
  prog.suggest_name(addr, name, prio)      label names (higher prio wins)
  prog.suggest_var_name(f, name, prio)     RAM variable names
  prog.variables[f].roles / bit_names      variable roles / named flag bits
  prog.functions[e].summary / role / cycles  function banner text
  prog.literal_style[addr] = 'bin'|'dec'|'char'|'hex'   how to print a literal
  prog.add_finding(addr, severity, text, source)
  prog.extra[key] = ...                    structured results for JSON output

An analyzer must never raise: run_all() isolates failures and records them.
"""

from __future__ import annotations

import importlib
import pkgutil
import traceback

_MODULES: list = []
IMPORT_ERRORS: list[str] = []


def discover() -> list:
    if _MODULES:
        return _MODULES
    mods = []
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"{__name__}.{info.name}")
        except Exception as exc:  # noqa: BLE001 - a broken plug-in must not break the tool
            IMPORT_ERRORS.append(f"{info.name}: import failed: {exc!r}")
            continue
        if hasattr(mod, "run"):
            mods.append(mod)
    mods.sort(key=lambda m: (getattr(m, "ORDER", 50), m.__name__))
    _MODULES.extend(mods)
    return _MODULES


def run_all(prog, only: list[str] | None = None) -> None:
    mods = discover()
    prog.analyzer_errors.extend(IMPORT_ERRORS)
    for mod in mods:
        name = getattr(mod, "NAME", mod.__name__.rsplit(".", 1)[-1])
        if only is not None and name not in only:
            continue
        try:
            prog.finalize_names()
            mod.run(prog)
        except Exception as exc:  # noqa: BLE001 - analyzers must not kill the disassembly
            prog.analyzer_errors.append(f"{name}: {exc!r}\n{traceback.format_exc()}")
