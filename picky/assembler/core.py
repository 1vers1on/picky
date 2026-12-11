"""Absolute baseline-PIC assembler with bounded multi-pass source expansion."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from ..device import DEFAULT_DEVICE, DEVICES, Device, get_device
from ..isa import DESCRIPTIONS, encode
from ..loader import load_words
from .expr import ExpressionError, UndefinedSymbol, evaluate, string_value
from .model import AssemblyError, AssemblyResult, Diagnostic, ListingLine, SourceLine

_IDENT = re.compile(r"[A-Za-z_?.][A-Za-z_0-9?.]*\Z")
_WORDS = re.compile(r"(?<![A-Za-z_0-9?.])[A-Za-z_?.][A-Za-z_0-9?.]*")
_DIRECTIVES = set("list processor radix org equ set constant variable cblock endc macro endm local exitm "
                  "include define undefine if ifdef ifndef elseif elif else endif while endw rept endr "
                  "fill dt dw db de data res align __config config __idlocs idlocs assert error warning messg "
                  "end errorlevel nolist expand noexpand title subtitle space page __maxram __maxrom "
                  "__badram __badrom".split())
_PSEUDO = set("return movfw tstf clrc setc clrz setz skpc skpnc skpz skpnz bc bnc bz bnz banksel pagesel "
              "clrdc setdc skpdc skpndc bdc bndc b addcf adddcf subcf subdcf negf lcall lgoto".split())
_STATUS_BIT_OPS = {"clrc": ("bcf", "C"), "setc": ("bsf", "C"), "clrz": ("bcf", "Z"), "setz": ("bsf", "Z"),
                   "clrdc": ("bcf", "DC"), "setdc": ("bsf", "DC"), "skpc": ("btfss", "C"), "skpnc": ("btfsc", "C"),
                   "skpz": ("btfss", "Z"), "skpnz": ("btfsc", "Z"), "skpdc": ("btfss", "DC"), "skpndc": ("btfsc", "DC")}
_STATUS_BRANCHES = {"bc": ("btfsc", "C"), "bnc": ("btfss", "C"), "bz": ("btfsc", "Z"), "bnz": ("btfss", "Z"),
                    "bdc": ("btfsc", "DC"), "bndc": ("btfss", "DC")}
# Conditional increment/decrement: skip unless the STATUS bit is set.
_STATUS_ADJUST = {"addcf": ("C", "incf"), "adddcf": ("DC", "incf"), "subcf": ("C", "decf"), "subdcf": ("DC", "decf")}
_OPERATIONS = set(DESCRIPTIONS) | _DIRECTIVES | _PSEUDO
_FD = set("subwf decf iorwf andwf xorwf addwf movf comf incf decfsz rrf rlf swapf incfsz".split())
_BIT = {"bcf", "bsf", "btfsc", "btfss"}
_LITERAL = {"movlw", "retlw", "andlw", "iorlw", "xorlw"}
_RADICES = {"hex": 16, "h": 16, "dec": 10, "d": 10, "oct": 8, "o": 8, "bin": 2, "b": 2}


def clean(text):
    quote, escaped = None, False
    for i, c in enumerate(text):
        if escaped:
            escaped = False
        elif quote and c == "\\":
            escaped = True
        elif quote:
            if c == quote: quote = None
        elif c in "\"'": quote = c
        elif c == ";": return text[:i].strip()
    if quote:
        raise ExpressionError("unterminated quoted literal")
    return text.strip()


def arguments(text):
    if not text.strip(): return []
    parts, start, quote, escaped, depth = [], 0, None, False, 0
    for i, c in enumerate(text):
        if escaped: escaped = False
        elif quote and c == "\\": escaped = True
        elif quote:
            if c == quote: quote = None
        elif c in "\"'": quote = c
        elif c == "(": depth += 1
        elif c == ")":
            depth -= 1
            if depth < 0: raise ExpressionError("unmatched closing parenthesis")
        elif c == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    if quote or depth:
        raise ExpressionError("unterminated string or parenthesis in operands")
    parts.append(text[start:].strip())
    if any(not p for p in parts): raise ExpressionError("empty operand")
    return parts


def statement(text, macros=()):
    indented = bool(text[:1].isspace())
    text = clean(text)
    if not text: return None, "", ""
    label = None
    match = re.match(r"^([A-Za-z_?.][A-Za-z_0-9?.]*):(?!=)(.*)$", text)
    if match:
        label, text = match.group(1), match.group(2).strip()
        if not text: return label, "", ""
    assignment = re.match(r"^([A-Za-z_?.][A-Za-z_0-9?.]*)\s*=\s*(?!=)(.*)$", text)
    if assignment and label is None:
        return assignment.group(1), "set", assignment.group(2)
    # MPASM variable updates: name op= expression, name++ and name--.
    compound = re.match(r"^([A-Za-z_?.][A-Za-z_0-9?.]*)\s*(<<|>>|[-+*/%&|^])=\s*(.+)$", text)
    if compound and label is None:
        name, operator, value = compound.groups()
        return name, "set", f"{name} {operator} ({value})"
    step = re.match(r"^([A-Za-z_?.][A-Za-z_0-9?.]*)\s*(\+\+|--)$", text)
    if step and label is None:
        return step.group(1), "set", f"{step.group(1)} {step.group(2)[0]} 1"
    parts = text.split(None, 2)
    first = parts[0].lstrip("#").lower()
    # A column-one symbol defined by EQU/SET/MACRO is a label even if it spells
    # a pseudo-instruction such as B or BC.
    if (label is None and not indented and len(parts) > 1 and not parts[0].startswith("#")
            and parts[1].lower() in ("equ", "set", "macro")):
        return parts[0], parts[1].lower(), parts[2] if len(parts) > 2 else ""
    if label is None and first not in _OPERATIONS and first.upper() not in macros:
        if len(parts) == 1 and not indented: return parts[0], "", ""
        if len(parts) == 1: return None, first, ""
        second = parts[1].lstrip("#").lower()
        if second in _OPERATIONS or second.upper() in macros:
            return parts[0], second, parts[2] if len(parts) > 2 else ""
    return label, first, text.split(None, 1)[1] if len(parts) > 1 else ""


def substitute(text, replacements, ignore_case=True):
    # Quoted strings and numeric radix literals are deliberately opaque.
    tokens = re.split(r"((?:[bBoOdDhHaA])?'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")", text)
    return "".join(token if i % 2 else _WORDS.sub(lambda m: replacements.get(m.group().upper() if ignore_case else m.group(), m.group()), token)
                   for i, token in enumerate(tokens))


def builtins(dev):
    names = {"W": 0, "F": 1, "__" + dev.gpasm_name.upper(): 1, "_CONFIG": dev.config_addr}
    names.update({name.upper(): a for a, name in dev.sfr.items()})
    for bits in dev.sfr_bits.values(): names.update({name.upper(): b for b, name in bits.items()})
    names.update({name.upper(): b for b, name in dev.option_bits.items()})
    names.update({f"TRIS{b}": b for b in range(6)})
    names.update({"OSCSLW": 2, "OSCFST": 3})
    if dev.name in ("PIC12C508", "PIC12C509"):
        for b in range(6): names.pop(f"CAL{b}", None)
        names.update({f"CAL{b}": b + 4 for b in range(4)})
    for fld in dev.config_fields:
        for value, (symbol, _) in fld.values.items():
            names[symbol] = (0xFFF & ~fld.mask) | value
    for old, new in (("_OSC_LP", "_LP_OSC"), ("_OSC_XT", "_XT_OSC"),
                     ("_OSC_IntRC", "_IntRC_OSC"), ("_OSC_ExtRC", "_ExtRC_OSC")):
        names[old] = names[new]
    names.update({f"_IDLOC{i}": dev.idloc_addr + i for i in range(dev.idloc_count)})
    return names


@dataclass
class Macro:
    parameters: list[tuple[str, str | None]]
    body: list[SourceLine]


class _ExitMacro(Exception): pass
class _End(Exception): pass


class Pass:
    def __init__(self, device, explicit, previous, previous_pending, include_paths, defines,
                 radix, strict=False, max_lines=100_000, ignore_case=False):
        self.dev, self.explicit, self.previous, self.previous_pending = device, explicit, previous, previous_pending
        self.base = builtins(device)
        if ignore_case: self.base = {k.upper(): v for k, v in self.base.items()}
        self.symbols = dict(self.base)
        self.declared, self.mutable, self.pending = set(), set(), set()
        self.defines = dict(defines)
        self.function_defines = {}
        self.ignore_case = ignore_case
        self.macros = {}
        self.include_paths = list(map(Path, include_paths))
        self.include_stack = []
        self.file_cache = {}
        self.pc, self.radix, self.layout_known = 0, radix, True
        self.cblock = None
        self.cblock_known = True
        self.memory, self.listing, self.expanded, self.diagnostics = {}, [], [], []
        self.unresolved = set()
        self.unresolved_at = {}
        self.strict, self.max_lines, self.processed, self.serial = strict, max_lines, 0, 0
        self.source = SourceLine("", "<input>", 0)

    def error(self, message): raise AssemblyError(message, self.source)

    def key(self, name): return name.upper() if self.ignore_case else name

    def lookup(self, name):
        name = self.key(name)
        if name in self.pending: raise UndefinedSymbol(name)
        if name in self.symbols: return self.symbols[name]
        if name in self.previous and name not in self.previous_pending: return self.previous[name]
        raise UndefinedSymbol(name)

    def is_defined(self, name):
        name = self.key(name)
        return name in self.defines or name in self.function_defines or name.upper() in self.macros or name in self.symbols or (
            name in self.previous and name not in self.previous_pending)

    def value(self, text):
        try:
            return evaluate(text, self.lookup, pc=self.pc, radix=self.radix, defined=self.is_defined), True
        except UndefinedSymbol as exc:
            self.unresolved.add(exc.name)
            self.unresolved_at.setdefault(exc.name, self.source)
            if self.strict: self.error(str(exc))
            return 0, False
        except ExpressionError as exc:
            self.error(str(exc))

    def integer(self, text): return self.value(text)[0]

    def count(self, text, maximum=10_000):
        value, known = self.value(text)
        if known and not 0 <= value <= maximum:
            if self.strict: self.error(f"count must be in 0..{maximum}, got {value}")
            return 0, known
        return value if known else 0, known

    def define_symbol(self, name, value, known=True, mutable=False):
        name = self.key(name)
        if not _IDENT.fullmatch(name): self.error(f"invalid symbol name {name!r}")
        if name in self.base:
            if known and value == self.base[name] and not mutable: return
            self.error(f"cannot redefine built-in symbol {name}")
        if name in self.declared and not (mutable and name in self.mutable):
            self.error(f"duplicate symbol {name}")
        self.declared.add(name)
        if mutable: self.mutable.add(name)
        self.symbols[name] = value
        if known: self.pending.discard(name)
        else: self.pending.add(name)

    def note(self, severity, message):
        if self.strict: self.diagnostics.append(Diagnostic(severity, message, self.source))

    def emit(self, value, *, data=False, address=None):
        target = self.pc if address is None else address
        dev = self.dev
        if not (0 <= target < dev.rom_words or (data and (target == dev.config_addr or
                dev.idloc_addr <= target < dev.idloc_addr + dev.idloc_count))):
            self.error(f"address 0x{target:X} is outside writable {'program/ID/config' if data else 'program'} memory")
        if target in self.memory and self.strict: self.error(f"overlapping output at word address 0x{target:03X}")
        if not -2048 <= value <= 0xFFF:
            self.note("warning", f"data 0x{value:X} truncated to 12 bits")
        word = value & 0xFFF
        self.memory[target] = word
        self.listing.append(ListingLine(target, word, self.source))
        if address is None: self.pc += 1

    def checked(self, expression, low, high, what):
        value, known = self.value(expression)
        if self.strict and known and not low <= value <= high:
            self.error(f"{what} must be in {low}..{high}, got {value}")
        return value

    def instruction(self, op, operands):
        args = arguments(operands)
        def arity(n):
            if len(args) != n: self.error(f"{op.upper()} expects {n} operand(s), got {len(args)}")
        if op in ("nop", "option", "sleep", "clrwdt", "clrw"):
            arity(0); self.emit(encode(op))
        elif op in _LITERAL:
            arity(1); self.emit(encode(op, k=self.checked(args[0], -128, 255, "8-bit literal")))
        elif op in ("movwf", "clrf", "tris"):
            arity(1)
            f = self.checked(args[0], 5 if op == "tris" else 0, 7 if op == "tris" else 31, "file register")
            if op == "tris" and f != 6: self.note("warning", f"TRIS {f} is not implemented on {self.dev.name}")
            self.emit(encode(op, f=f))
        elif op in _FD:
            if len(args) not in (1, 2): self.error(f"{op.upper()} expects f[,d]")
            f = self.checked(args[0], 0, 31, "file register")
            d = ({"w": 0, "f": 1}[args[1].lower()] if args[1].lower() in ("w", "f") else
                 self.checked(args[1], 0, 1, "destination")) if len(args) == 2 else 1
            if len(args) == 1: self.note("info", f"{op.upper()} defaults to destination F")
            self.emit(encode(op, f=f, d=d))
        elif op in _BIT:
            arity(2)
            self.emit(encode(op, f=self.checked(args[0], 0, 31, "file register"),
                             b=self.checked(args[1], 0, 7, "bit index")))
        elif op in ("goto", "call"):
            arity(1)
            target = self.checked(args[0], 0, self.dev.pc_mask, "branch target")
            if self.strict and op == "call" and target & 0x100:
                self.error("CALL cannot encode target bit 8; use a routine in the lower half of a page")
            if target >= 512: self.note("info", "branch uses STATUS.PA0; assemble PAGESEL if page selection is required")
            self.emit(encode(op, k=target))
        elif op in ("movfw", "tstf"):
            arity(1); self.instruction("movf", args[0] + (", W" if op == "movfw" else ", F"))
        elif op == "return":
            arity(0); self.instruction("retlw", "0")
        elif op in _STATUS_BIT_OPS:
            arity(0)
            actual, bit = _STATUS_BIT_OPS[op]
            self.instruction(actual, "STATUS," + bit)
        elif op in _STATUS_BRANCHES:
            arity(1)
            test, bit = _STATUS_BRANCHES[op]
            self.instruction(test, "STATUS," + bit)
            self.instruction("goto", args[0])
        elif op == "b":
            arity(1); self.instruction("goto", args[0])
        elif op in _STATUS_ADJUST:
            if len(args) not in (1, 2): self.error(f"{op.upper()} expects f[,d]")
            bit, actual = _STATUS_ADJUST[op]
            self.instruction("btfsc", "STATUS," + bit)
            self.instruction(actual, ", ".join(args))
        elif op == "negf":
            # Two's-complement negation in place: COMF f,F then INCF f,d.
            if len(args) not in (1, 2): self.error("NEGF expects f[,d]")
            self.instruction("comf", args[0] + ", F")
            self.instruction("incf", ", ".join(args))
        elif op in ("lcall", "lgoto"):
            arity(1)
            self.instruction("pagesel", args[0])
            self.instruction(op[1:], args[0])
        elif op in ("banksel", "pagesel"):
            arity(1); target = self.integer(args[0])
            if op == "pagesel" and self.dev.pages > 1:
                self.instruction("bsf" if target & 512 else "bcf", "STATUS,PA0")
            elif op == "banksel" and self.dev.fsr_bits > 5:
                self.instruction("bsf" if target & 32 else "bcf", "FSR,5")
        else: self.error(f"unknown instruction or directive {op!r}")

    def expand_defines(self, text):
        seen = set()
        for _ in range(32):
            if text in seen: self.error("recursive text definition")
            seen.add(text)
            # DEFINED inspects the identifier itself, not its replacement.
            pieces = re.split(r"(\bdefined\s*\(\s*[A-Za-z_?.][A-Za-z_0-9?.]*\s*\))", text, flags=re.I)
            new = "".join(p if i % 2 else self.expand_calls(substitute(p, self.defines, self.ignore_case))
                          for i, p in enumerate(pieces))
            if new == text: return text
            text = new
        self.error("text substitution depth exceeds 32")

    def expand_calls(self, text):
        """Replace NAME(arguments) for function-like #define names outside quoted literals."""
        if not self.function_defines: return text
        out, i, n = [], 0, len(text)
        while i < n:
            c = text[i]
            if c in "\"'":
                end = _quoted_end(text, i)
                out.append(text[i:end])
                i = end
                continue
            match = _WORDS.match(text, i) if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_?.")) else None
            if not match:
                out.append(c)
                i += 1
                continue
            name, j = match.group(), match.end()
            definition = self.function_defines.get(self.key(name))
            k = j
            while k < n and text[k].isspace(): k += 1
            if definition is None or k >= n or text[k] != "(":
                out.append(name)
                i = j
                continue
            close = _matching_paren(text, k)
            if close is None: self.error(f"unterminated argument list for {name}")
            params, body = definition
            args = arguments(text[k + 1:close])
            if len(args) != len(params):
                self.error(f"{name} expects {len(params)} argument(s), got {len(args)}")
            out.append(substitute(body, {self.key(p): a for p, a in zip(params, args)}, self.ignore_case))
            i = close + 1
        return "".join(out)

    def expand_values(self, text):
        """Replace #v(expression) with the expression's decimal value, as MPASM does."""
        out, i = [], 0
        while True:
            match = _HASH_V.search(text, i)
            if not match: break
            start = match.start()
            if _inside_quotes(text, start):
                out.append(text[i:match.end()])
                i = match.end()
                continue
            close = _matching_paren(text, match.end() - 1)
            if close is None: self.error("unterminated #v( substitution")
            out.append(text[i:start] + str(self.integer(text[match.end():close])))
            i = close + 1
        return "".join(out) + text[i:]

    def block(self, lines, start, opener, closer):
        depth = 1
        for i in range(start, len(lines)):
            _, op, _ = statement(lines[i].text, self.macros)
            if op == opener: depth += 1
            elif op == closer:
                depth -= 1
                if depth == 0: return lines[start:i], i + 1
        self.error(f"missing {closer.upper()}")

    def branches(self, lines, start, first_op, first_args):
        depth, begin, branches = 1, start, []
        op, args = first_op, first_args
        had_else = False
        for i in range(start, len(lines)):
            _, nested, tail = statement(lines[i].text, self.macros)
            if nested in ("if", "ifdef", "ifndef"): depth += 1
            elif nested == "endif":
                depth -= 1
                if depth == 0:
                    branches.append((op, args, lines[begin:i]))
                    return branches, i + 1
            elif depth == 1 and nested in ("else", "elseif", "elif"):
                if had_else: self.error("conditional branch after ELSE")
                if nested == "else": had_else = True
                branches.append((op, args, lines[begin:i]))
                op, args, begin = nested, tail, i + 1
        self.error("missing ENDIF")

    def include(self, name, depth):
        name = name.strip()
        if name.startswith("<") and name.endswith(">"):
            name = name[1:-1]
        elif name.startswith(('"', "'")):
            name = string_value(name)
        else: self.error("INCLUDE expects a quoted or angle-bracket path")
        # Device headers are provided from our profiles, so no gputils
        # installation or external include directory is required.
        for dev in DEVICES.values():
            if name.lower() == dev.include.lower():
                if dev != self.dev: self.error(f"header {name} does not match target {self.dev.name}")
                return
        origin = Path(self.source.path).parent
        candidates = [origin / name] + [p / name for p in self.include_paths]
        path = next((p.resolve() for p in candidates if p.is_file()), None)
        if path is None: self.error(f"include file {name!r} not found")
        if path not in self.file_cache: self.file_cache[path] = read_source(path)
        parent = self.source
        self.include_stack.append(path)
        try:
            self.run([SourceLine(s.text, s.path, s.number, s.trace + parent.trace + (parent.location(),))
                      for s in self.file_cache[path]], depth + 1)
        finally:
            self.include_stack.pop()

    def invoke(self, name, argtext, depth):
        macro = self.macros[name]
        args = arguments(argtext)
        if len(args) > len(macro.parameters): self.error(f"too many arguments for macro {name}")
        substitutions = {}
        for i, (param, default) in enumerate(macro.parameters):
            if i < len(args): substitutions[param] = args[i]
            elif default is not None: substitutions[param] = substitute(default, substitutions)
            else: self.error(f"missing macro argument {param}")
        self.serial += 1
        body = []
        for line in macro.body:
            _, op, arg = statement(line.text, self.macros)
            if op == "local":
                for local in arguments(arg):
                    if not _IDENT.fullmatch(local): self.error(f"invalid local name {local!r}")
                    substitutions[local.upper()] = f"__M{self.serial:06d}_{local}"
        invocation = self.source.location()
        trace = self.source.trace
        for line in macro.body:
            if statement(line.text, self.macros)[1] == "local": continue
            body.append(SourceLine(substitute(line.text, substitutions), line.path, line.number,
                                   line.trace + trace + (f"{invocation} ({name})",)))
        try: self.run(body, depth + 1, in_macro=True)
        except _ExitMacro: pass

    def select_device(self, name):
        try: dev = get_device(name)
        except KeyError as exc: self.error(str(exc))
        if dev == self.dev: return
        if self.explicit: self.error(f"source selects {dev.name}, command line selects {self.dev.name}")
        if self.memory: self.error("PROCESSOR must be selected before emitting words")
        for key in self.base: self.symbols.pop(key, None)
        self.dev, self.base = dev, builtins(dev)
        if self.ignore_case: self.base = {k.upper(): v for k, v in self.base.items()}
        self.symbols.update(self.base)

    def directive(self, label, op, arg):
        args = arguments(arg)
        if op in ("list", "processor"):
            if op == "processor": self.select_device(arg.strip())
            else:
                for item in args:
                    pair = item.split("=", 1)
                    if len(pair) == 2 and pair[0].strip().lower() in ("p", "processor"):
                        self.select_device(pair[1].strip())
                    elif len(pair) == 2 and pair[0].strip().lower() == "r":
                        self.set_radix(pair[1].strip())
            return
        if op == "radix": self.set_radix(arg); return
        if op in ("equ", "set"):
            if label is None: self.error(f"{op.upper()} needs a symbol")
            value, known = self.value(arg)
            self.define_symbol(label, value, known, mutable=op == "set")
        elif op in ("constant", "variable"):
            if not args: self.error(f"{op.upper()} needs a symbol")
            for item in args:
                parts = item.split("=", 1)
                value, known = self.value(parts[1]) if len(parts) == 2 else (0, True)
                self.define_symbol(parts[0].strip(), value, known, mutable=op == "variable")
        elif op == "org":
            self.pc, self.layout_known = self.value(arg)
            if not 0 <= self.pc <= self.dev.config_addr: self.error("ORG address is out of range")
            if label: self.define_symbol(label, self.pc, self.layout_known)
        elif op in ("__config", "config"):
            if len(args) != 1: self.error("baseline __CONFIG expects one expression")
            value = self.checked(arg, 0, 0xFFF, "configuration word")
            self.emit(value, data=True, address=self.dev.config_addr)
        elif op in ("__idlocs", "idlocs"):
            if len(args) != 1: self.error("__IDLOCS expects one 16-bit expression")
            value = self.checked(arg, 0, 0xFFFF, "ID value")
            for i in range(4): self.emit((value >> (12 - i * 4)) & 15, data=True, address=self.dev.idloc_addr + i)
        elif op in ("dw", "data", "de", "dt", "db"):
            if not args: self.error(f"{op.upper()} needs data")
            pending_byte = None
            for item in args:
                is_string = item[0] == '"' and item[-1] == '"'
                if is_string:
                    values = list(map(ord, string_value(item)))
                    if op in ("dw", "data"):
                        for i in range(0, len(values), 2):
                            self.emit((values[i] << 8) | (values[i + 1] if i + 1 < len(values) else 0), data=True)
                        continue
                else: values = [self.integer(item)]
                for value in values:
                    if op == "db":
                        if self.strict and not -128 <= value <= 255: self.error("DB byte must be in -128..255")
                        if pending_byte is None: pending_byte = value & 255
                        else:
                            self.emit((pending_byte << 8) | (value & 255), data=True)
                            pending_byte = None
                    elif op == "dt":
                        if self.strict and not -128 <= value <= 255: self.error("DT literal must be in -128..255")
                        self.emit(encode("retlw", k=value))
                    elif op == "de":
                        if self.strict and not -128 <= value <= 255: self.error("DE byte must be in -128..255")
                        self.emit(value & 255, data=True)
                    else: self.emit(value, data=True)
            if pending_byte is not None: self.emit(pending_byte << 8, data=True)
        elif op in ("res", "align"):
            count, known = self.count(arg, self.dev.rom_words)
            if op == "align":
                if known and count == 0: self.error("ALIGN boundary must be positive")
                count = (-self.pc) % count if count else 0
            for _ in range(count): self.emit(0xFFF, data=True)
            self.layout_known &= known
        elif op == "fill":
            if len(args) != 2: self.error("FILL expects value or (instruction), count")
            count, known = self.count(args[1], self.dev.rom_words)
            item = args[0]
            if item.startswith("(") and item.endswith(")"): item = item[1:-1].strip()
            _, fillop, fillarg = statement(item, self.macros)
            is_instruction = fillop in set(DESCRIPTIONS) | _PSEUDO
            for _ in range(count):
                if is_instruction: self.instruction(fillop, fillarg)
                else: self.emit(self.integer(item), data=True)
            self.layout_known &= known
        elif op == "assert":
            if not 1 <= len(args) <= 2: self.error("ASSERT expects condition[, message]")
            if self.strict and not self.integer(args[0]):
                self.error(string_value(args[1]) if len(args) == 2 else "assembly assertion failed")
        elif op in ("error", "warning", "messg"):
            message = string_value(arg)
            if self.strict and op == "error": self.error(message)
            self.note("warning" if op == "warning" else "info", message)
        elif op in ("errorlevel", "nolist", "expand", "noexpand", "title", "subtitle", "space", "page",
                    "__maxram", "__maxrom", "__badram", "__badrom"):
            # Listing cosmetics and target declarations do not emit words.
            pass
        elif op in _DIRECTIVES: self.error(f"unexpected {op.upper()}")
        else: self.instruction(op, arg)

    def set_radix(self, name):
        radix = _RADICES.get(name.strip().lower())
        if radix is None: self.error(f"unknown radix {name!r}")
        self.radix = radix

    def run(self, lines, depth=0, in_macro=False):
        if depth > 64: self.error("expansion/include nesting exceeds 64")
        index = 0
        while index < len(lines):
            self.source = lines[index]
            index += 1
            self.processed += 1
            if self.processed > self.max_lines: self.error(f"expanded source exceeds {self.max_lines} lines")
            try:
                raw = clean(self.source.text)
                label, op, arg = statement(self.source.text, self.macros)
                if not raw: continue
                if op in ("define", "undefine"):
                    function = re.match(r"([A-Za-z_?.][A-Za-z_0-9?.]*)\(([^()]*)\)\s*(.*)\Z", arg.strip())
                    if op == "define" and function:
                        name = self.key(function.group(1))
                        params = [p.strip() for p in function.group(2).split(",")] if function.group(2).strip() else []
                        if any(not _IDENT.fullmatch(p) for p in params) or len({self.key(p) for p in params}) != len(params):
                            self.error(f"invalid parameter list for {function.group(1)}")
                        self.defines.pop(name, None)
                        self.function_defines[name] = (params, function.group(3) or "")
                        self.expanded.append(self.source)
                        continue
                    parts = arg.split(None, 1)
                    if not parts or not _IDENT.fullmatch(parts[0]): self.error("expected a text-definition name")
                    name = self.key(parts[0])
                    self.function_defines.pop(name, None)
                    if op == "define": self.defines[name] = parts[1] if len(parts) == 2 else "1"
                    else: self.defines.pop(name, None)
                    self.expanded.append(self.source)
                    continue
                if op == "macro":
                    if label is None: self.error("MACRO needs a name")
                    body, index = self.block(lines, index, "macro", "endm")
                    parameters = []
                    for item in arguments(arg):
                        pair = item.split("=", 1)
                        name = pair[0].strip().upper()
                        if not _IDENT.fullmatch(name): self.error(f"invalid macro parameter {name!r}")
                        if any(p[0] == name for p in parameters): self.error(f"duplicate parameter {name}")
                        parameters.append((name, pair[1].strip() if len(pair) == 2 else None))
                    name = label.upper()
                    if name.lower() in _OPERATIONS or name in self.macros: self.error(f"duplicate/reserved macro {name}")
                    self.macros[name] = Macro(parameters, body)
                    continue
                if op not in ("ifdef", "ifndef"):
                    raw = (" " if self.source.text[:1].isspace() else "") + self.expand_values(self.expand_defines(raw))
                label, op, arg = statement(raw, self.macros)
                if op in ("if", "ifdef", "ifndef"):
                    branches, index = self.branches(lines, index, op, arg)
                    for cond, expr, body in branches:
                        expr = self.expand_defines(expr) if cond not in ("ifdef", "ifndef") else expr
                        yes = (not self.is_defined(expr.strip())) if cond == "ifndef" else self.is_defined(expr.strip()) if cond == "ifdef" else True if cond == "else" else bool(self.integer(expr))
                        if yes:
                            self.run(body, depth + 1, in_macro)
                            break
                    continue
                if op in ("while", "rept"):
                    body, index = self.block(lines, index, op, "endw" if op == "while" else "endr")
                    opening = self.source
                    iterations = self.count(arg)[0] if op == "rept" else None
                    for iteration in range(10_001):
                        self.source = opening
                        if iterations is not None:
                            if iteration >= iterations: break
                        elif not self.integer(self.expand_defines(arg)): break
                        if iteration == 10_000: self.error("assembly loop exceeds 10000 iterations")
                        self.run(body, depth + 1, in_macro)
                    continue
                if op == "cblock":
                    if self.cblock is not None: self.error("nested CBLOCK")
                    self.cblock, self.cblock_known = self.value(arg) if arg else (0, True)
                    continue
                if op == "endc":
                    if self.cblock is None: self.error("ENDC without CBLOCK")
                    self.cblock = None
                    continue
                if self.cblock is not None:
                    for item in arguments(raw):
                        pair = item.split(":", 1)
                        name = pair[0].strip()
                        self.define_symbol(name, self.cblock, self.cblock_known)
                        self.expanded.append(SourceLine(f"{name} equ 0x{self.cblock:X}", self.source.path,
                                                        self.source.number, self.source.trace))
                        amount, known = self.count(pair[1]) if len(pair) == 2 else (1, True)
                        self.cblock += amount
                        self.cblock_known &= known
                    continue
                if op == "end": raise _End
                if op == "exitm":
                    if not in_macro: self.error("EXITM outside a macro")
                    raise _ExitMacro
                if label and op not in ("equ", "set", "org"):
                    self.define_symbol(label, self.pc, self.layout_known)
                if not op:
                    self.expanded.append(self.source)
                    continue
                if op.upper() in self.macros:
                    if label: self.expanded.append(SourceLine(label + ":", self.source.path, self.source.number, self.source.trace))
                    self.invoke(op.upper(), arg, depth)
                    continue
                if op == "include":
                    if label: self.expanded.append(SourceLine(label + ":", self.source.path, self.source.number, self.source.trace))
                    self.include(arg, depth)
                    continue
                self.expanded.append(SourceLine(raw, self.source.path, self.source.number, self.source.trace))
                self.directive(label, op, arg)
            except ExpressionError as exc:
                self.error(str(exc))


_HASH_V = re.compile(r"#v\s*\(", re.I)


def _quoted_end(text, start):
    quote, i = text[start], start + 1
    while i < len(text):
        if text[i] == "\\": i += 2
        elif text[i] == quote: return i + 1
        else: i += 1
    raise ExpressionError("unterminated quoted literal")


def _inside_quotes(text, position):
    i = 0
    while i < position:
        if text[i] in "\"'":
            end = _quoted_end(text, i)
            if end > position: return True
            i = end
        else: i += 1
    return False


def _matching_paren(text, open_index):
    depth, i = 0, open_index
    while i < len(text):
        c = text[i]
        if c in "\"'":
            i = _quoted_end(text, i)
            continue
        if c == "(": depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0: return i
        i += 1
    return None


def read_source(path):
    path = Path(path).resolve()
    return source_lines(path.read_text(encoding="utf-8-sig"), str(path))


def source_lines(text, filename):
    result, pending, start = [], "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        if not pending: start = number
        if raw.rstrip().endswith("\\"):
            pending += raw.rstrip()[:-1] + " "
        else:
            result.append(SourceLine(pending + raw, filename, start))
            pending = ""
    if pending: raise AssemblyError("unterminated source line continuation", SourceLine(pending, filename, start))
    return result


def assemble(text, device=None, *, filename="<string>", include_paths=(), defines=None,
             radix=16, max_passes=16, max_lines=100_000, ignore_case=False):
    """Assemble source text without external tools. Errors include file/line context."""
    if isinstance(device, str): device = get_device(device)
    if device is not None and not isinstance(device, Device): raise ValueError("invalid device")
    if radix not in (2, 8, 10, 16): raise ValueError("radix must be 2, 8, 10 or 16")
    if not 2 <= max_passes <= 64 or not 1 <= max_lines <= 1_000_000:
        raise ValueError("invalid assembly resource limits")
    defines = {(str(k).upper() if ignore_case else str(k)): str(v) for k, v in (defines or {}).items()}
    lines = source_lines(text, filename)
    previous, pending, last_signature, final = {}, set(), None, None
    selected = device or DEFAULT_DEVICE
    for pass_number in range(1, max_passes + 1):
        engine = Pass(selected, device is not None, previous, pending, include_paths, defines, radix,
                      strict=final is not None, max_lines=max_lines, ignore_case=ignore_case)
        try: engine.run(lines)
        except _End: pass
        if engine.cblock is not None: engine.error("missing ENDC")
        signature = (engine.dev.name, tuple(sorted(engine.symbols.items())), tuple(sorted(engine.pending)),
                     tuple(sorted(engine.memory.items())), tuple((s.path, s.number, s.text, s.trace) for s in engine.expanded))
        if final is not None:
            if signature != final: engine.error("assembly changed during final validation")
            image = load_words(engine.memory, engine.dev, source=filename)
            image.fmt = "PICky built-in assembler"
            return AssemblyResult(image, {n: engine.symbols[n] for n in sorted(engine.declared)},
                                  engine.listing, engine.diagnostics, engine.expanded, pass_number)
        if signature == last_signature:
            if engine.unresolved or engine.pending:
                names = sorted(engine.unresolved | engine.pending)
                raise AssemblyError("unresolved or circular symbols: " + ", ".join(names),
                                    next(iter(engine.unresolved_at.values()), None))
            final = signature
        previous, pending, selected, last_signature = engine.symbols, engine.pending, engine.dev, signature
    raise AssemblyError(f"assembly did not converge after {max_passes} passes; check forward layout/conditional dependencies")


def assemble_file(path, device=None, **kwargs):
    path = Path(path).resolve()
    return assemble(path.read_text(encoding="utf-8-sig"), device, filename=str(path), **kwargs)
