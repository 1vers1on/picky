"""The analysis database: code/data map, CFG, functions, tables, labels, variables.

``Program.build(image)`` runs the abstract interpreter, then derives the
higher level structure that analyzers (picky.analyzers.*) and output writers
consume.  Analyzers communicate only through this object: they suggest names,
add comments and add findings.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from . import values as V
from .absint import UNK, Engine, Facts, State
from .device import Device
from .isa import DESCRIPTIONS, Flow, Insn, decode_cached
from .loader import BLANK, Image

INTRA_KINDS = ("fall", "skip", "goto", "computed", "wrap", "callret")


@dataclass
class Function:
    entry: int
    kind: str = "sub"                # main | sub | table | unreferenced
    addrs: set[int] = field(default_factory=set)
    callers: set[int] = field(default_factory=set)     # call-site addresses
    callees: set[int] = field(default_factory=set)     # entry addresses
    exits: set[int] = field(default_factory=set)       # RETLW addresses
    ret_values: int = 0                                 # value set of returned literals
    returns: bool = False
    max_stack_depth: int = 0       # stack entries in use while executing this function (1 = called from main)
    summary: list[str] = field(default_factory=list)   # banner lines added by analyzers
    role: str = ""                 # e.g. "delay", "lookup table", "init"
    cycles: dict = field(default_factory=dict)         # timing info added by analyzers
    contract: dict = field(default_factory=dict)       # recovered inputs/effects, including callees

    @property
    def start(self) -> int:
        return self.entry


@dataclass
class Table:
    dispatch: int                  # address of the PCL-writing instruction
    targets: list[int]             # possible jump targets, sorted
    first: int                     # index-0 target (for addwf PCL,F: (dispatch+1) & 0xFF | page)
    kind: str                      # retlw | goto | mixed | code
    method: str                    # dataflow | bounds | mask | heuristic | constant
    values: list[int | None] = field(default_factory=list)   # RETLW literal per target (None if not retlw)
    index_set: int = 0             # possible W/index values at dispatch (value set)
    notes: list[str] = field(default_factory=list)
    padding: list[int] = field(default_factory=list)   # entries implied by the index mask but never selected


@dataclass
class Variable:
    addr: int
    name: str = ""
    reads: set[int] = field(default_factory=set)
    writes: set[int] = field(default_factory=set)
    bit_reads: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    bit_writes: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    indirect: set[int] = field(default_factory=set)   # instructions that may access it via INDF
    roles: list[str] = field(default_factory=list)
    bit_names: dict[int, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    name_prio: int = 0


@dataclass
class Finding:
    addr: int | None
    severity: str    # error | warning | info
    text: str
    source: str = "core"


class Annotations:
    """Comments produced by analyzers.  Lower priority numbers print first."""

    def __init__(self) -> None:
        self.inline: dict[int, list[tuple[int, str]]] = defaultdict(list)
        self.before: dict[int, list[tuple[int, str]]] = defaultdict(list)
        self.header: list[tuple[int, str]] = []

    def add_inline(self, addr: int, text: str, prio: int = 50) -> None:
        lst = self.inline[addr]
        if all(t != text for _, t in lst):
            lst.append((prio, text))

    def add_before(self, addr: int, text: str, prio: int = 50) -> None:
        lst = self.before[addr]
        if all(t != text for _, t in lst):
            lst.append((prio, text))

    def add_header(self, text: str, prio: int = 50) -> None:
        if all(t != text for _, t in self.header):
            self.header.append((prio, text))

    def get_inline(self, addr: int) -> list[str]:
        return [t for _, t in sorted(self.inline.get(addr, []), key=lambda x: x[0])]

    def get_before(self, addr: int) -> list[str]:
        return [t for _, t in sorted(self.before.get(addr, []), key=lambda x: x[0])]

    def get_header(self) -> list[str]:
        return [t for _, t in sorted(self.header, key=lambda x: x[0])]


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED = {
    "w", "f", "a", "b", "end", "org", "equ", "set", "list", "include", "high", "low", "upper", "dw", "db", "de",
    "data", "res", "cblock", "endc", "macro", "endm", "if", "else", "endif", "while", "endw", "local", "exitm",
    "constant", "variable", "processor", "radix", "title", "subtitle", "space", "page", "nolist", "messg",
    "error", "errorlevel", "fill", "global", "extern", "code", "udata", "idata", "banksel", "pagesel",
    "banki", "config", "idlocs", "maxram", "badram", "zero", "fill",
    # assembler pseudo-instructions, so an emitted symbol never parses as an operation
    "return", "movfw", "tstf", "clrc", "setc", "clrz", "setz", "clrdc", "setdc", "skpc", "skpnc", "skpz",
    "skpnz", "skpdc", "skpndc", "bc", "bnc", "bz", "bnz", "bdc", "bndc", "addcf", "adddcf", "subcf",
    "subdcf", "negf", "lcall", "lgoto", "rept", "endr", "align", "assert", "elif", "elseif", "ifdef",
    "ifndef", "define", "undefine", "dt", "__config", "__idlocs", "end", "warning",
}


class Program:
    def __init__(self, image: Image, clock_hz: int | None = None, extra_entries: list[int] | None = None):
        self.img = image
        self.dev: Device = image.device
        self.clock_hz = self.dev.default_clock_hz if clock_hz is None else clock_hz
        self.extra_entries = list(extra_entries or [])
        if self.clock_hz <= 0:
            raise ValueError("clock frequency must be positive")
        if any(a < 0 or a >= self.dev.rom_words for a in self.extra_entries):
            raise ValueError("entry addresses must be within program memory (word addresses)")
        self.insns: dict[int, Insn] = {a: decode_cached(w) for a, w in image.words.items()}
        self.code: set[int] = set()
        self.spec_code: set[int] = set()
        self.data_words: set[int] = set()
        self.edges: set[tuple[int, int, str]] = set()
        self.spec_edges: set[tuple[int, int, str]] = set()
        self.succ: dict[int, list[tuple[int, str]]] = defaultdict(list)
        self.pred: dict[int, list[tuple[int, str]]] = defaultdict(list)
        self.states: dict[int, State] = {}
        self.facts: dict[int, Facts] = {}
        self.functions: dict[int, Function] = {}
        self.owner: dict[int, list[int]] = defaultdict(list)
        self.tables: dict[int, Table] = {}
        self.table_entries: dict[int, tuple[int, int]] = {}  # target addr -> (dispatch, index)
        self.table_padding: set[int] = set()
        self.variables: dict[int, Variable] = {}
        self.findings: list[Finding] = []
        self.ann = Annotations()
        self.names: dict[int, tuple[int, str]] = {}      # addr -> (priority, name)
        self.labels: dict[int, str] = {}                  # final label names (after finalize_names)
        self.label_refs: dict[int, set[int]] = defaultdict(set)   # target -> referencing addresses
        self.entry: int = 0
        self.reset_entry: int | None = None
        self.engine: Engine | None = None
        self.spec_engine: Engine | None = None
        self.blocks: dict[int, list[int]] = {}           # block start -> addresses
        self.block_of: dict[int, int] = {}
        self.loops: list[dict] = []                       # filled by build_loops
        self.extra: dict[str, object] = {}                # free-form analyzer results
        self.literal_style: dict[int, str] = {}           # addr -> hex | bin | dec | char
        self.analyzer_errors: list[str] = []

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, image: Image, clock_hz: int | None = None, extra_entries: list[int] | None = None,
              run_analyzers: bool = True, analyzers: list[str] | None = None, symbols=None) -> "Program":
        if symbols is not None:
            extra_entries = list(extra_entries or []) + list(symbols.entries)
            clock_hz = symbols.clock_hz if clock_hz is None else clock_hz
        prog = cls(image, clock_hz, extra_entries)
        prog.symbols = symbols
        prog._discover()
        prog._detect_data()
        prog._speculate()
        prog._build_cfg()
        prog._build_functions()
        prog._build_tables()
        prog._absorb_padding()
        prog._build_blocks()
        prog._build_loops()
        prog._build_variables()
        prog._core_findings()
        prog._default_names()
        if symbols is not None:
            # user names first, so analyzers can build on them (they cannot override prio 100) ...
            from .symbols import apply
            apply(prog, symbols)
        if run_analyzers:
            from .analyzers import run_all
            run_all(prog, only=analyzers)
        if symbols is not None:
            apply(prog, symbols)   # ... and again so user bit names / roles win
        prog.finalize_names()
        return prog

    def _discover(self) -> None:
        eng = Engine(self.img, entries=self.extra_entries)
        eng.run()
        self.engine = eng
        self.code = {a for a in eng.facts if a in self.img.words}
        self.edges = set(eng.edges)
        self.states = eng.joined_states()
        self.facts = dict(eng.facts)
        rv = self.dev.reset_vector
        self.reset_entry = rv if (rv in self.img.words and self.img.words[rv] != BLANK) else None
        self.entry = 0
        for a, sev, text in eng.diags:
            self.findings.append(Finding(a, sev, text))
        for a in sorted(eng.fall_off):
            srcs = sorted({s for s, d, _ in eng.edges if d == a})
            where = ", ".join(f"0x{s:03X}" for s in srcs) or "?"
            self.findings.append(Finding(a, "warning",
                f"execution continues into unprogrammed memory at 0x{a:03X} (from {where}); an erased "
                f"word executes as XORLW 0xFF"))

    def _detect_data(self) -> None:
        """Recognize unexecuted raw ASCII runs, without reading them as opcodes."""
        run = []

        def finish():
            if sum(32 <= self.img.words[a] < 127 for a in run) < 4:
                return
            self.data_words.update(run)
            import json
            text = "".join(chr(self.img.words[a]) for a in run).rstrip("\0")
            self.ann.add_before(run[0], "Possible raw ASCII data (not reached from known entries): " + json.dumps(text))

        for a, w in sorted(self.img.words.items()):
            char = a not in self.code and (32 <= w < 127 or w in (0, 9, 10, 13))
            if not char or (run and a != run[-1] + 1):
                finish()
                run = []
            if char:
                run.append(a)
        finish()

        literals = []
        blocks = []

        def finish_literals():
            if len(literals) < 4:
                return
            import json
            text = "".join(chr(self.insns[a].k) for a in literals).rstrip("\0")
            self.data_words.update(literals)
            self.ann.add_before(literals[0], "Possible ASCII stored as RETLW literals: " + json.dumps(text))
            self.suggest_name(literals[0], f"literal_data_{literals[0]:03X}", 20)
            blocks.append({"start": literals[0], "addresses": list(literals), "text": text,
                           "classification": "unreferenced_literal_data"})

        for a, ins in sorted(self.insns.items()):
            char = (a not in self.code and ins.mnem == "retlw"
                    and (32 <= ins.k < 127 or ins.k in (0, 9, 10, 13)))
            if not char or (literals and a != literals[-1] + 1):
                finish_literals()
                literals = []
            if char:
                literals.append(a)
        finish_literals()
        self.extra["literal_blocks"] = blocks

    def _speculate(self) -> None:
        """Explore programmed words that were never reached, to classify them as dead code or data."""
        todo = [a for a in sorted(self.img.words) if a not in self.code and a not in self.data_words
                and self.img.words[a] != BLANK]
        if not todo:
            return
        starts = []
        prev = None
        for a in todo:
            if prev is None or a != prev + 1:
                starts.append(a)
            prev = a
        # don't speculate into runs that look like data
        good = []
        for s in starts:
            ins = self.insns[s]
            if ins.valid:
                good.append(s)
        if not good:
            return
        eng = Engine(self.img, entries=good, assume_reset=False, speculative=True)
        eng.run(max_steps=300_000)
        self.spec_engine = eng
        spec = {a for a in eng.facts if a in self.img.words and a not in self.code and a not in self.data_words}
        # a speculative region that hits invalid opcodes is data, not code
        bad = {a for a, sev, t in eng.diags if "invalid opcode" in t}
        if bad:
            # drop speculative code that leads into invalid opcodes within a short distance
            for a in list(spec):
                if self.insns[a].valid is False:
                    spec.discard(a)
        self.spec_code = spec
        self.spec_edges = {e for e in eng.edges if e[0] in spec}
        for a in spec:
            if a not in self.states:
                st = eng.pre_state(a)
                if st is not None:
                    self.states[a] = st
            if a not in self.facts:
                self.facts[a] = eng.facts[a]

    def _build_cfg(self) -> None:
        edges = set(self.edges) | set(self.spec_edges)
        # add call -> return-site edges when the callee returns there
        returned_calls = set(self.engine.returned_calls) if self.engine else set()
        if self.spec_engine:
            returned_calls |= self.spec_engine.returned_calls
        for s, d, k in list(edges):
            if k == "call":
                rs = (s + 1) & self.dev.pc_mask
                if s in returned_calls:
                    edges.add((s, rs, "callret"))
        self.all_edges = edges
        for s, d, k in sorted(edges):
            self.succ[s].append((d, k))
            self.pred[d].append((s, k))
            if k in ("goto", "call", "computed"):
                self.label_refs[d].add(s)

    def is_code(self, a: int) -> bool:
        return a in self.code or a in self.spec_code

    def _body(self, entry: int) -> set[int]:
        seen = {entry}
        stack = [entry]
        while stack:
            a = stack.pop()
            for d, k in self.succ.get(a, ()):
                if k in INTRA_KINDS and d not in seen and self.is_code(d):
                    seen.add(d)
                    stack.append(d)
        return seen

    def _build_functions(self) -> None:
        call_targets: dict[int, set[int]] = defaultdict(set)
        for s, d, k in self.all_edges:
            if k == "call":
                call_targets[d].add(s)
        main_entry = 0
        if self.reset_entry is not None:
            rv_ins = self.insns[self.reset_entry]
            # the usual case: MOVLW <osccal> at the reset vector, then PC wraps to 0x000
            if not (rv_ins.mnem == "movlw" and (self.reset_entry, 0, "wrap") in self.edges):
                main_entry = self.reset_entry
        if main_entry in self.code:
            f = Function(main_entry, kind="main")
            self.functions[main_entry] = f
        for e in self.extra_entries:
            if e not in self.functions:
                self.functions[e] = Function(e, kind="entry")
        for t, sites in call_targets.items():
            fn = self.functions.get(t)
            if fn is None:
                fn = Function(t, kind="sub")
                self.functions[t] = fn
            fn.callers |= sites
        # unreferenced code islands
        for a in sorted(self.spec_code):
            if not any(k in INTRA_KINDS or k == "call" for _, k in self.pred.get(a, ())):
                if a not in self.functions:
                    self.functions[a] = Function(a, kind="unreferenced")
        # A speculative island may be a closed cycle with no predecessor-free
        # instruction. Give each such component an explicit uncertain owner.
        covered = set().union(*(self._body(e) for e in self.functions))
        for a in sorted(self.spec_code - covered):
            if a not in covered:
                self.functions[a] = Function(a, kind="unreferenced")
                covered |= self._body(a)
        for fn in self.functions.values():
            fn.addrs = self._body(fn.entry)
            for a in fn.addrs:
                ins = self.insns.get(a)
                if ins is None:
                    continue
                if ins.mnem == "retlw":
                    fn.exits.add(a)
                    fn.ret_values |= V.const(ins.k)
                if ins.mnem == "call":
                    for d, k in self.succ.get(a, ()):
                        if k == "call":
                            fn.callees.add(d)
            fn.returns = bool(fn.exits)
        # owners: an address may belong to several functions (shared tails)
        for fn in sorted(self.functions.values(), key=lambda f: f.entry):
            for a in fn.addrs:
                self.owner[a].append(fn.entry)
        # stack depth from analysis contexts
        for fn in self.functions.values():
            depth = 0
            for a in (fn.entry,):
                fx = self.facts.get(a)
                if fx:
                    depth = max(depth, max(fx.live_depths, default=0))
            fn.max_stack_depth = depth

    def primary_owner(self, a: int) -> int | None:
        owners = self.owner.get(a)
        if not owners:
            return None
        # prefer the function with the closest entry at or before a
        before = [e for e in owners if e <= a]
        if before:
            return max(before)
        return min(owners)

    def _build_tables(self) -> None:
        for a, fx in self.facts.items():
            ins = self.insns.get(a)
            if ins is None or not (ins.writes_f() and ins.f == 2):
                continue
            if fx.pcl_result == 0 and "unresolved-computed-jump" not in fx.notes:
                continue
            tg = sorted(fx.targets)
            if not tg:
                continue
            st = self.states.get(a)
            idx = st.w if st is not None else V.TOP
            if "heuristic-table" in fx.notes:
                method = "heuristic"
            elif len(tg) == 1:
                method = "constant"
            else:
                method = "dataflow"
            first = (a & ~0xFF & ~0x100 & self.dev.pc_mask) | ((a + 1) & 0xFF) if ins.mnem == "addwf" else tg[0]
            vals: list[int | None] = []
            kinds = set()
            for t in tg:
                ti = self.insns.get(t)
                if ti is not None and ti.mnem == "retlw":
                    vals.append(ti.k)
                    kinds.add("retlw")
                elif ti is not None and ti.mnem == "goto":
                    vals.append(None)
                    kinds.add("goto")
                else:
                    vals.append(None)
                    kinds.add("code")
            kind = kinds.pop() if len(kinds) == 1 else "mixed"
            tbl = Table(a, tg, first, kind, method, vals, idx)
            self.tables[a] = tbl
            # entries implied by an index mask (andlw m right before the jump, or at the
            # routine entry) that the dataflow proved unused: keep them in the table
            if ins.mnem == "addwf":
                mask = None
                for back in (1, 2, 3):
                    pi = self.insns.get(a - back)
                    if pi is None or not self.is_code(a - back):
                        break
                    if pi.mnem == "andlw":
                        mask = pi.k
                        break
                    if pi.mnem not in ("movf", "movwf") and not (pi.mnem == "addwf" and pi.f != 2):
                        break
                if mask is not None:
                    for i in range(mask + 1):
                        if (i & mask) != i:
                            continue
                        t = (first & ~0xFF) | ((first + i) & 0xFF)
                        if t in tg or t not in self.insns or self.insns[t].mnem not in ("retlw", "goto"):
                            continue
                        tbl.padding.append(t)
                        self.table_entries.setdefault(t, (a, i))
                    if tbl.padding:
                        tbl.notes.append(f"index masked with andlw 0x{mask:02X}: {len(tbl.padding)} entr"
                                         f"{'y is' if len(tbl.padding) == 1 else 'ies are'} never selected")
            for t in tg:
                if ins.mnem == "addwf":
                    self.table_entries.setdefault(t, (a, (t - first) & 0xFF))
                else:
                    self.table_entries.setdefault(t, (a, -1))
            fn_entry = self.primary_owner(a)
            if fn_entry is not None and kind == "retlw" and fn_entry in self.functions:
                fn = self.functions[fn_entry]
                if fn.kind == "sub" and len(fn.addrs - set(tg)) <= 4:
                    fn.kind = "table"

    def _absorb_padding(self) -> None:
        pad = {t for tbl in self.tables.values() for t in tbl.padding}
        for e in list(self.functions):
            fn = self.functions[e]
            if fn.kind == "unreferenced" and e in pad:
                del self.functions[e]
                for a in fn.addrs:
                    if e in self.owner.get(a, []):
                        self.owner[a].remove(e)
        self.table_padding = pad
        self.spec_code -= pad

    def _build_blocks(self) -> None:
        leaders: set[int] = set()
        code = sorted(self.code | self.spec_code)
        codeset = set(code)
        for fn in self.functions.values():
            leaders.add(fn.entry)
        for a in code:
            for d, k in self.succ.get(a, ()):
                if k in ("goto", "computed", "call", "ret", "wrap", "skip") and d in codeset:
                    leaders.add(d)
            ins = self.insns[a]
            if ins.flow in (Flow.GOTO, Flow.CALL, Flow.RETURN, Flow.SKIP, Flow.SLEEP, Flow.INVALID) or \
                    (ins.writes_f() and ins.f == 2):
                n = (a + 1) & self.dev.pc_mask
                if n in codeset:
                    leaders.add(n)
            if self.pred.get(a) and len(self.pred[a]) > 1:
                leaders.add(a)
            if a - 1 not in codeset:
                leaders.add(a)
        cur = None
        for a in code:
            if a in leaders or cur is None or a - 1 not in codeset:
                cur = a
                self.blocks[cur] = []
            self.blocks[cur].append(a)
            self.block_of[a] = cur

    def _build_loops(self) -> None:
        """Natural-ish loops: back edges (target <= source) within a function."""
        seen = set()
        for s, d, k in sorted(self.all_edges):
            if k in ("goto", "skip", "fall", "computed") and d <= s and self.is_code(s) and self.is_code(d):
                if (d, s) in seen:
                    continue
                seen.add((d, s))
                body = {a for a in range(d, s + 1) if self.is_code(a)}
                self.loops.append({"head": d, "tail": s, "body": body, "kind": k})

    def _var(self, a: int) -> Variable:
        v = self.variables.get(a)
        if v is None:
            v = Variable(a)
            self.variables[a] = v
        return v

    def _build_variables(self) -> None:
        dev = self.dev
        for a in sorted(self.code | self.spec_code):
            ins = self.insns[a]
            if ins.f is None or ins.mnem == "tris":
                continue
            st = self.states.get(a)
            targets: list[tuple[int, bool]] = []
            if ins.f == 0:
                fsr = st.r[4] if st is not None else V.TOP
                if fsr != V.TOP and V.count(fsr) <= 32:
                    for x in V.values(fsr):
                        if dev.is_gpr(x):
                            targets.append((x, True))
            else:
                if st is not None and dev.fsr_bits > 5 and ins.f >= 0x10:
                    b5 = V.bit_possible(st.r[4], 5)
                    for v in V.flag_values(b5):
                        x = ins.f | (0x20 * v)
                        if dev.is_gpr(x):
                            targets.append((x, False))
                elif dev.is_gpr(ins.f):
                    targets.append((ins.f, False))
            for x, ind in targets:
                var = self._var(x)
                if ind:
                    var.indirect.add(a)
                if ins.fmt.value == "fb":
                    if ins.mnem in ("bcf", "bsf"):
                        var.bit_writes[ins.b].add(a)
                    else:
                        var.bit_reads[ins.b].add(a)
                    continue
                if ins.reads_f():
                    var.reads.add(a)
                if ins.writes_f():
                    var.writes.add(a)

    def _core_findings(self) -> None:
        # stack overflow summary
        overflow_sites = [a for a, fx in self.facts.items() if fx.stack_overflow]
        if overflow_sites:
            sites = ", ".join(f"0x{a:03X}" for a in sorted(overflow_sites))
            self.findings.append(Finding(None, "error",
                f"call nesting exceeds the {self.dev.stack_depth}-level hardware stack at {sites}"))
        # unreachable / data words
        data = [a for a in self.img.words if not self.is_code(a) and self.img.words[a] != BLANK]
        if data:
            self.findings.append(Finding(None, "info",
                f"{len(data)} programmed word(s) are not reached from known entries (data or possible unused code)"))
        # skip into the middle of nowhere
        for a in sorted(self.code):
            fx = self.facts.get(a)
            ins = self.insns[a]
            if ins.is_skip and fx is not None:
                if fx.skip == 2:
                    self.findings.append(Finding(a, "info", "this skip is always taken (condition known)"))
                elif fx.skip == 1:
                    self.findings.append(Finding(a, "info", "this skip is never taken (condition known)"))

    # ------------------------------------------------------------------ names
    def suggest_name(self, addr: int, name: str, prio: int = 50) -> None:
        """Propose a label for *addr*. Higher priority wins."""
        name = re.sub(r"[^A-Za-z0-9_]", "_", name)
        if not name or name[0].isdigit():
            name = "L_" + name
        cur = self.names.get(addr)
        if cur is None or prio > cur[0]:
            self.names[addr] = (prio, name)

    def suggest_var_name(self, addr: int, name: str, prio: int = 50) -> None:
        var = self.variables.get(addr)
        if var is None:
            return
        name = re.sub(r"[^A-Za-z0-9_]", "_", name)
        if prio > var.name_prio:
            var.name = name
            var.name_prio = prio

    def _default_names(self) -> None:
        if self.reset_entry is not None:
            self.suggest_name(self.reset_entry, "reset_vector", 10)
        if 0 in self.code:
            self.suggest_name(0, "start", 10)
        for fn in self.functions.values():
            if fn.kind == "sub":
                self.suggest_name(fn.entry, f"sub_{fn.entry:03X}", 5)
            elif fn.kind == "table":
                self.suggest_name(fn.entry, f"table_{fn.entry:03X}", 6)
            elif fn.kind == "unreferenced":
                self.suggest_name(fn.entry, f"unref_{fn.entry:03X}", 4)
            elif fn.kind == "entry":
                self.suggest_name(fn.entry, f"entry_{fn.entry:03X}", 4)
        for t in self.label_refs:
            if self.is_code(t) or t in self.img.words:
                self.suggest_name(t, f"L_{t:03X}", 1)
        for v in self.variables.values():
            if not v.name:
                v.name = f"var_{v.addr:02X}"

    def finalize_names(self) -> None:
        taken: set[str] = set()
        reserved = {n.lower() for n in self.dev.sfr.values()} | _RESERVED | set(DESCRIPTIONS)
        for bits in self.dev.sfr_bits.values():
            reserved |= {n.lower() for n in bits.values()}
        reserved |= {n.lower() for n in self.dev.option_bits.values()}
        reserved |= {"tris0", "tris1", "tris2", "tris3", "tris4", "tris5", "oscslw", "oscfst"}
        def allocate(name, fallback):
            base = name if name and _IDENT.match(name) else fallback
            if base.startswith("_"):
                base = "sym" + base
            n = base
            suffix = 0
            while n.lower() in reserved or n.lower() in taken:
                suffix += 1
                n = f"{base}_{suffix}"
            taken.add(n.lower())
            return n
        # variables first
        for v in sorted(self.variables.values(), key=lambda v: v.addr):
            v.name = allocate(v.name, f"var_{v.addr:02X}")
            for b, name in sorted(v.bit_names.items()):
                v.bit_names[b] = allocate(name, f"bit_{v.addr:02X}_{b}")
        self.labels = {}
        for a in sorted(self.names):
            _, n = self.names[a]
            self.labels[a] = allocate(n, f"L_{a:03X}")

    # ------------------------------------------------------------------ helpers for analyzers
    def state(self, a: int) -> State | None:
        return self.states.get(a)

    def w_at(self, a: int) -> int:
        st = self.states.get(a)
        return st.w if st is not None else V.TOP

    def post_state(self, a: int) -> State | None:
        """State after executing the instruction at *a* (fall-through path, joined)."""
        st = self.states.get(a)
        if st is None or self.engine is None or a not in self.insns:
            return None
        fx = Facts()
        outs = self.engine.step(a, self.insns[a], st, fx)
        res = None
        for _d, s, _k in outs:
            res = s if res is None else res.join(s)
        return res

    def label(self, a: int) -> str | None:
        return self.labels.get(a) or (self.names.get(a) or (0, None))[1]

    def var_name(self, f: int) -> str | None:
        v = self.variables.get(f)
        return v.name if v else None

    def add_finding(self, addr: int | None, severity: str, text: str, source: str = "analyzer") -> None:
        for fd in self.findings:
            if fd.addr == addr and fd.text == text:
                return
        self.findings.append(Finding(addr, severity, text, source))

    def cycles_to_time(self, cycles: float) -> str:
        """Human readable duration of *cycles* instruction cycles at the configured clock."""
        seconds = cycles * 4.0 / self.clock_hz
        if seconds >= 1:
            return f"{seconds:.3f} s"
        if seconds >= 1e-3:
            return f"{seconds * 1e3:.3f} ms"
        return f"{seconds * 1e6:.1f} us"

    def config_word(self) -> int | None:
        return self.img.config

    def clock_description(self) -> str:
        mhz = self.clock_hz / 1e6
        return f"{mhz:g} MHz clock -> {4e6 / self.clock_hz:g} us per instruction cycle" if self.clock_hz else ""
