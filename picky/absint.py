"""Abstract interpretation + code discovery for 12-bit PICs.

The engine explores the program from its reset entry, computing at the same
time *which* words are code and *what values* registers may hold there.  It is
context sensitive: a program point is keyed by (address, hardware stack
contents and live return slots). Because the baseline core has a 2-level stack, the context is
exactly the hardware state, so subroutine returns, stack overflows (third
nested CALL) and "RETLW with an empty stack" behave precisely as on the chip.

Values are sets of 8-bit values (see values.py).  Flags C/DC/Z/... are tracked
as 2-bit masks.  Conditional skips are pruned when the tested condition is
known, and *refine* the tested registers on each path; flag provenance lets a
later BTFSC STATUS,C refine the operands of the SUBWF that produced C, which
is how bounds checks in front of computed jumps are understood.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field, replace

from . import values as V
from .device import Device
from .isa import Fmt, Insn, decode_cached
from .loader import BLANK, Image

UNK = -1          # unknown return address on the hardware stack
WIDEN_AFTER = 12  # times one register may grow at a program point before it is widened to TOP
JOIN_LIMIT = 400  # joins at one program point after which flag provenance is dropped (guarantees termination)
PAIR_LIMIT = 8192

FLAG_NAMES = ("c", "dc", "z", "pd", "to", "pa0", "gpwuf")
STATUS_BIT = {"c": 0, "dc": 1, "z": 2, "pd": 3, "to": 4, "pa0": 5, "gpwuf": 7}
BIT_FLAG = {v: k for k, v in STATUS_BIT.items()}
GPIO_READ = V.range_set(0, 0x3F)


class State:
    __slots__ = ("w", "r", "c", "dc", "z", "pd", "to", "pa0", "gpwuf", "option", "tris", "stack", "live", "rels", "prov")

    def __init__(self, nregs: int):
        self.w = V.TOP
        self.r = [V.TOP] * nregs
        self.c = self.dc = self.z = self.pd = self.to = self.pa0 = self.gpwuf = V.FT
        self.option = V.TOP
        self.tris = V.TOP
        self.stack: tuple[int, int] = (UNK, UNK)
        self.live = 0             # bit 0/1: a return slot belongs to an outstanding CALL
        self.rels: tuple[tuple[int, int, int], ...] = ()  # r[f] + r[g] == constant (mod 256)
        self.prov: tuple = ()   # ((flag, loc, set_if0, set_if1), ...)

    def copy(self) -> "State":
        s = State.__new__(State)
        s.w = self.w
        s.r = list(self.r)
        s.c, s.dc, s.z, s.pd, s.to, s.pa0, s.gpwuf = self.c, self.dc, self.z, self.pd, self.to, self.pa0, self.gpwuf
        s.option = self.option
        s.tris = self.tris
        s.stack = self.stack
        s.live = self.live
        s.rels = self.rels
        s.prov = self.prov
        return s

    def key(self) -> tuple:
        return (self.w, tuple(self.r), self.c, self.dc, self.z, self.pd, self.to, self.pa0, self.gpwuf,
                self.option, self.tris, self.rels, self.prov)

    def join(self, o: "State") -> "State":
        s = self.copy()
        s.w |= o.w
        s.r = [a | b for a, b in zip(self.r, o.r)]
        for n in FLAG_NAMES:
            setattr(s, n, getattr(self, n) | getattr(o, n))
        s.option |= o.option
        s.tris |= o.tris
        s.live |= o.live
        if self.rels != o.rels:
            s.rels = tuple(rel for rel in self.rels if rel in o.rels)
        if self.prov != o.prov:
            s.prov = tuple(p for p in self.prov if p in o.prov)
        return s

    def join_counted(self, o: "State", growth: list[int], limit: int) -> "State":
        """Join, counting how often each component grows; components that keep
        growing (counter > limit) are widened to TOP so loops converge fast."""
        j = self.join(o)
        n = len(self.r)
        if j.w != self.w:
            growth[n] += 1
            if growth[n] > limit:
                j.w = V.TOP
        for i in range(n):
            if j.r[i] != self.r[i]:
                growth[i] += 1
                if growth[i] > limit:
                    j.r[i] = V.TOP
        if j.option != self.option:
            growth[n + 1] += 1
            if growth[n + 1] > limit:
                j.option = V.TOP
        if j.tris != self.tris:
            growth[n + 2] += 1
            if growth[n + 2] > limit:
                j.tris = V.TOP
        return j

    def get_flag(self, name: str) -> int:
        return getattr(self, name)


@dataclass
class Edge:
    src: int
    dst: int
    kind: str  # fall, skip, goto, call, ret, computed, wrap


@dataclass
class Facts:
    """Context-joined observations about one instruction."""
    visits: int = 0
    skip: int = 0                 # bit0: may not skip, bit1: may skip
    targets: set[int] = field(default_factory=set)     # computed / goto / call / return targets
    ret_to_unknown: bool = False
    stack_overflow: set[int] = field(default_factory=set)   # return addresses lost by this CALL
    pcl_result: int = 0           # value set written to PCL (computed jumps)
    contexts: set[tuple[int, int]] = field(default_factory=set)
    live_depths: set[int] = field(default_factory=set)
    indirect: int = 0             # FSR value set used for INDF access
    notes: set[str] = field(default_factory=set)


class Engine:
    def __init__(self, image: Image, entries: list[int] | None = None, assume_reset: bool = True,
                 speculative: bool = False):
        self.img = image
        self.dev: Device = image.device
        self.nregs = 1 << self.dev.fsr_bits
        # Select counter/index pairs worth relating. Selection is only a cost
        # heuristic: relations themselves are derived from concrete assignments
        # and preserved by modular arithmetic, never assumed from a loop shape.
        self.relation_pairs: set[tuple[int, int]] = set()
        for a, word in image.words.items():
            inc = decode_cached(word)
            dec = decode_cached(image.words.get(a + 1, BLANK))
            branch = decode_cached(image.words.get(a + 2, BLANK))
            if (inc.mnem in ("incf", "decf") and inc.d == 1
                    and dec.mnem in ("decfsz", "incfsz") and dec.d == 1
                    and inc.f != dec.f and self.dev.is_gpr(inc.f) and self.dev.is_gpr(dec.f)
                    and branch.mnem == "goto" and branch.k <= a):
                self.relation_pairs.add(tuple(sorted((inc.f, dec.f))))
        self.states: dict[tuple[int, tuple[int, int], int], State] = {}
        self.joins: dict[tuple[int, tuple[int, int], int], int] = defaultdict(int)
        self.growth: dict[tuple[int, tuple[int, int], int], list[int]] = {}
        self.facts: dict[int, Facts] = defaultdict(Facts)
        self.edges: set[tuple[int, int, str]] = set()
        self.returned_calls: set[int] = set()
        self.diags: list[tuple[int, str, str]] = []   # (addr, severity, text)
        self._diag_seen: set[tuple[int, str]] = set()
        self.work: deque = deque()
        self.speculative = speculative
        self.fall_off: set[int] = set()       # addresses whose successor is unprogrammed
        if entries is None:
            entries = []
        self.entries = list(entries)
        if assume_reset:
            self._seed_reset()
        for e in self.entries:
            st = State(self.nregs)
            self._push(e, st, None, "entry")

    # ------------------------------------------------------------------ setup
    def _seed_reset(self) -> None:
        dev = self.dev
        st = State(self.nregs)
        st.pa0 = V.F0
        st.option = V.const(0xFF)
        st.tris = V.const(0x3F)
        st.stack = (UNK, UNK)
        rv = dev.reset_vector
        w = self.img.words.get(rv)
        if w is not None and w != BLANK:
            self._push(rv, st, None, "reset")
        else:
            # factory MOVLW xx at the reset vector is not in the image; W holds OSCCAL value
            st.w = V.TOP
            self._push(0, st, None, "reset")

    def diag(self, addr: int, sev: str, text: str) -> None:
        if (addr, text) in self._diag_seen:
            return
        self._diag_seen.add((addr, text))
        self.diags.append((addr, sev, text))

    # ------------------------------------------------------------------ driver
    def _push(self, addr: int, st: State, src: int | None, kind: str) -> None:
        if src is not None:
            self.edges.add((src, addr, kind))
        key = (addr, st.stack, st.live)
        old = self.states.get(key)
        if old is None:
            self.states[key] = st
            self.work.append(key)
            return
        self.joins[key] += 1
        g = self.growth.get(key)
        if g is None:
            g = self.growth[key] = [0] * (self.nregs + 3)
        new = old.join_counted(st, g, WIDEN_AFTER)
        if self.joins[key] > JOIN_LIMIT:
            new.prov = ()
        if new.key() != old.key():
            self.states[key] = new
            self.work.append(key)

    def run(self, max_steps: int = 2_000_000) -> None:
        steps = 0
        while self.work:
            key = self.work.popleft()
            st = self.states[key]
            addr = key[0]
            steps += 1
            if steps > max_steps:
                self.diag(addr, "warning", "analysis step limit reached; results may be incomplete")
                break
            word = self.img.words.get(addr)
            if word is None:
                self.fall_off.add(addr)
                continue
            insn = decode_cached(word)
            fx = self.facts[addr]
            fx.visits += 1
            fx.contexts.add(key[1])
            fx.live_depths.add(st.live.bit_count())
            for dst, nst, kind in self.step(addr, insn, st, fx):
                self._push(dst, nst, addr, kind)

    def pre_state(self, addr: int) -> State | None:
        """Pre-state at *addr* joined over all contexts."""
        out = None
        for (a, _stk, _live), st in self.states.items():
            if a == addr:
                out = st if out is None else out.join(st)
        return out

    def joined_states(self) -> dict[int, State]:
        out: dict[int, State] = {}
        for (a, _stk, _live), st in self.states.items():
            o = out.get(a)
            if o is None:
                out[a] = st
            else:
                j = o.join(st)
                j.stack = o.stack if o.stack == st.stack else (UNK, UNK)
                out[a] = j
        return out

    # ------------------------------------------------------------------ helpers
    def next_pc(self, addr: int) -> int:
        return (addr + 1) & self.dev.pc_mask

    def page_bases(self, st: State) -> list[int]:
        if self.dev.pages == 1:
            return [0]
        return [p << 9 for p in V.flag_values(st.pa0)]

    def eff_regs(self, st: State, f: int) -> list[int]:
        """Possible effective register addresses for direct operand f."""
        if self.nregs == 32 or f < 0x10:
            return [f]
        # 12C509: FSR<5> selects the bank for 0x10..0x1F
        b5 = V.bit_possible(st.r[4], 5)
        return [f | (0x20 * v) for v in V.flag_values(b5)]

    def status_value(self, st: State) -> int:
        m = 0
        combos = [0]
        for name, bit in STATUS_BIT.items():
            fv = st.get_flag(name)
            new = []
            for c in combos:
                if fv & V.F0:
                    new.append(c)
                if fv & V.F1:
                    new.append(c | (1 << bit))
            combos = new
        for c in combos:
            m |= 1 << c
        return m

    def read_direct(self, st: State, a: int, pc: int) -> int:
        a &= self.nregs - 1
        base = a & 0x1F
        if base == 0:
            return V.const(0)  # INDF via FSR pointing at INDF reads 0
        if base == 1:
            return V.TOP
        if base == 2:
            return V.const((pc + 1) & 0xFF)
        if base == 3:
            return self.status_value(st)
        if base == 4:
            hi = 0xE0 if self.dev.fsr_bits == 5 else 0xC0
            return V.map_unary(st.r[4], "or", hi)
        if base == 5:
            return st.r[5]
        if base == 6:
            return GPIO_READ
        return st.r[a]

    def read(self, st: State, f: int, pc: int, fx: Facts | None = None) -> int:
        if f == 0:
            fsr = st.r[4]
            if fx is not None:
                fx.indirect |= fsr
            if fsr == V.TOP or V.count(fsr) > 64:
                return V.TOP
            m = 0
            for a in V.values(fsr):
                m |= self.read_direct(st, a & (self.nregs - 1), pc)
            return m
        m = 0
        for a in self.eff_regs(st, f):
            m |= self.read_direct(st, a, pc)
        return m

    def _drop_prov(self, st: State, loc) -> None:
        if st.prov:
            st.prov = tuple(p for p in st.prov if p[1] != loc)

    def write_direct(self, st: State, a: int, val: int, strong: bool, affected: tuple[str, ...]) -> None:
        a &= self.nregs - 1
        base = a & 0x1F
        if base == 0:
            return
        if base == 2:
            return  # PCL writes are handled as control flow by the caller
        if base == 3:
            # writable STATUS bits; bits affected by the instruction itself keep the ALU result
            changed = set()
            for name, bit in STATUS_BIT.items():
                if name in ("pd", "to") or (affected and name in ("c", "dc", "z")):
                    continue
                bp = V.bit_possible(val, bit)
                cur = st.get_flag(name)
                setattr(st, name, bp if strong else (cur | bp))
                changed.add(name)
            st.prov = tuple(p for p in st.prov if p[0] not in changed)
            self._drop_prov(st, "status")
            return
        if base == 4:
            mask = 0x1F if self.dev.fsr_bits == 5 else 0x3F
            val = V.map_unary(val, "and", mask)
        elif base == 5:
            val = V.map_unary(val, "and", 0xFC if self.dev.name.startswith("PIC12C") else 0xFE)
        elif base == 6:
            val = V.map_unary(val, "and", 0x3F)
        st.r[a] = val if strong else (st.r[a] | val)
        self._drop_prov(st, a)

    def write(self, st: State, f: int, val: int, pc: int, affected: tuple[str, ...] = (),
              fx: Facts | None = None) -> None:
        if f == 0:
            fsr = st.r[4]
            if fx is not None:
                fx.indirect |= fsr
            vs = V.values(fsr)
            if len(vs) == 1:
                self.write_direct(st, vs[0], val, True, affected)
            else:
                for a in (vs if fsr != V.TOP else range(self.nregs)):
                    self.write_direct(st, a, val, False, affected)
                if fsr == V.TOP:
                    pass
            return
        regs = self.eff_regs(st, f)
        for a in regs:
            self.write_direct(st, a, val, len(regs) == 1, affected)

    def loc_of(self, st: State, f: int):
        """Location key for provenance/refinement, or None if not a plain register."""
        if f == 0:
            s = V.single(st.r[4])
            if s is None:
                return None
            f = s & (self.nregs - 1)
            if (f & 0x1F) < 7:
                return None
            return f
        regs = self.eff_regs(st, f)
        if len(regs) != 1 or (regs[0] & 0x1F) < 7:
            return None
        return regs[0]

    def refine(self, st: State, loc, m: int) -> bool:
        """Intersect location with m. Returns False if the path is infeasible."""
        if loc == "w":
            st.w &= m
            return st.w != 0
        if isinstance(loc, int):
            st.r[loc] &= m
            return st.r[loc] != 0
        return True

    def refine_flag(self, st: State, flag: str, val: int) -> bool:
        cur = st.get_flag(flag)
        if not cur & V.flag_of(val):
            return False
        setattr(st, flag, V.flag_of(val))
        for (fl, loc, s0, s1) in st.prov:
            if fl == flag:
                if not self.refine(st, loc, s1 if val else s0):
                    return False
        return True

    # ------------------------------------------------------------------ ALU
    def alu2(self, op: str, a: int, b: int, cin: int):
        """Binary op over sets. Returns (result, flags dict, by-outcome tables).

        by[flag][outcome] = (a_subset, b_subset, result_subset)
        """
        na, nb = V.count(a), V.count(b)
        if na * nb > PAIR_LIMIT:
            res = V.TOP
            flags = {"c": V.FT, "dc": V.FT, "z": V.FT}
            return res, flags, None
        res = 0
        fl = {"c": 0, "dc": 0, "z": 0}
        by = {k: {0: [0, 0, 0], 1: [0, 0, 0]} for k in fl}
        av, bv = V.values(a), V.values(b)
        for x in av:
            for y in bv:
                if op == "add":
                    t = x + y
                    r = t & 0xFF
                    c = int(t > 0xFF)
                    dc = int((x & 0xF) + (y & 0xF) > 0xF)
                elif op == "sub":  # x - y  (f - W)
                    r = (x - y) & 0xFF
                    c = int(x >= y)
                    dc = int((x & 0xF) >= (y & 0xF))
                elif op == "and":
                    r, c, dc = x & y, None, None
                elif op == "or":
                    r, c, dc = x | y, None, None
                elif op == "xor":
                    r, c, dc = x ^ y, None, None
                else:  # pragma: no cover
                    raise ValueError(op)
                z = int(r == 0)
                res |= 1 << r
                for name, v in (("c", c), ("dc", dc), ("z", z)):
                    if v is None:
                        continue
                    fl[name] |= V.flag_of(v)
                    t3 = by[name][v]
                    t3[0] |= 1 << x
                    t3[1] |= 1 << y
                    t3[2] |= 1 << r
        flags = {k: v for k, v in fl.items() if v}
        return res, flags, by

    # ------------------------------------------------------------------ step
    def step(self, pc: int, ins: Insn, st: State, fx: Facts) -> list[tuple[int, State, str]]:
        outs = self._step(pc, ins, st, fx)
        if not self.relation_pairs:
            return outs
        result = []
        for target, ns, kind in outs:
            relations = dict(((f, g), total) for f, g, total in st.rels)
            if ins.writes_f():
                regs = self.eff_regs(st, ins.f) if ins.f else None
                shift = {"incf": 1, "incfsz": 1, "decf": -1, "decfsz": -1, "movf": 0}.get(ins.mnem)
                for pair in list(relations):
                    if regs is None or any(f in pair for f in regs):
                        if regs and len(regs) == 1 and shift is not None:
                            relations[pair] = (relations[pair] + shift) & 255
                        else:
                            del relations[pair]
            for f, g in self.relation_pairs:
                left, right = V.single(ns.r[f]), V.single(ns.r[g])
                if left is not None and right is not None:
                    relations[f, g] = (left + right) & 255
            ns.rels = tuple((f, g, total) for (f, g), total in sorted(relations.items()))
            # Reduce nonrelational value sets using the equalities. In
            # particular index + countdown = N bounds a table index even when
            # the loop's separately joined values would otherwise grow to TOP.
            feasible = True
            for _ in range(len(ns.rels) + 1):
                changed = False
                for f, g, total in ns.rels:
                    left = ns.r[f] & V.from_values((total - v) & 255 for v in V.values(ns.r[g]))
                    right = ns.r[g] & V.from_values((total - v) & 255 for v in V.values(left))
                    changed |= left != ns.r[f] or right != ns.r[g]
                    ns.r[f], ns.r[g] = left, right
                    if not left or not right:
                        feasible = False
                        break
                if not changed or not feasible:
                    break
            if feasible:
                result.append((target, ns, kind))
        return result

    def _step(self, pc: int, ins: Insn, st: State, fx: Facts) -> list[tuple[int, State, str]]:
        dev = self.dev
        nxt = self.next_pc(pc)
        out: list[tuple[int, State, str]] = []
        m = ins.mnem

        if not ins.valid:
            self.diag(pc, "error", f"execution reaches invalid opcode 0x{ins.word:03X} ({ins.note})")
            return out

        # INDF can target PCL too. Split that alias before the ordinary
        # read/write path, which deliberately handles only data registers.
        if ins.f == 0:
            pointers = st.r[4]
            pcl = V.from_values(a for a in V.values(pointers) if (a & 0x1F) == 2)
            if pcl:
                fx.indirect |= pointers
                ns = st.copy()
                ns.r[4] = pcl
                out.extend(self.step(pc, replace(ins, f=2), ns, fx))
                rest = pointers & ~pcl
                if rest:
                    ns = st.copy()
                    ns.r[4] = rest
                    out.extend(self.step(pc, ins, ns, fx))
                return out

        s = st.copy()

        def fall(state=s, kind="fall"):
            if nxt == 0 and pc == dev.reset_vector:
                kind = "wrap"
            out.append((nxt, state, kind))

        if ins.fmt == Fmt.NONE:
            if m == "nop":
                pass
            elif m == "clrw":
                s.w = V.const(0)
                s.z = V.F1
                s.prov = tuple(p for p in s.prov if p[1] != "w" and p[0] != "z")
            elif m == "option":
                s.option = s.w
            elif m == "clrwdt":
                s.to = V.F1
                s.pd = V.F1
            elif m == "sleep":
                s.to = V.F1
                s.pd = V.F0
                return out  # wake-up from SLEEP resets the device
            fall()
            return out

        if m == "tris":
            if ins.f == 6:
                s.tris = V.map_unary(s.w, "and", 0x3F) if s.w != V.TOP else V.TOP
            else:
                self.diag(pc, "warning", f"TRIS {ins.f} has no effect on {dev.name} (only TRIS 6 = GPIO exists)")
            fall()
            return out

        if ins.fmt == Fmt.K:
            k = ins.k
            if m == "movlw":
                s.w = V.const(k)
                self._drop_prov(s, "w")
            elif m == "retlw":
                ret, lower = s.stack
                if s.live & 1 and ret != UNK:
                    self.returned_calls.add((ret - 1) & dev.pc_mask)
                s.w = V.const(k)
                self._drop_prov(s, "w")
                s.stack = (lower, lower)
                # The silicon copies the lower address into both slots, but
                # the lower copy is stale after a pop, not another live CALL.
                s.live = (s.live >> 1) & 1
                if ret == UNK:
                    fx.ret_to_unknown = True
                    self.diag(pc, "warning", "RETLW executed with nothing on the hardware stack "
                                             "(return address is undefined)")
                    return out
                fx.targets.add(ret)
                out.append((ret, s, "ret"))
                return out
            else:
                op = {"andlw": "and", "iorlw": "or", "xorlw": "xor"}[m]
                res, flags, by = self.alu2(op, s.w, V.const(k), V.F0)
                s.w = res
                s.z = flags.get("z", V.FT)
                prov = [p for p in s.prov if p[1] != "w" and p[0] != "z"]
                if by is not None:
                    prov.append(("z", "w", by["z"][0][2], by["z"][1][2]))
                s.prov = tuple(prov)
            fall()
            return out

        if m == "call":
            ret_addr = nxt
            for base in self.page_bases(s):
                tgt = (base | ins.k) & dev.pc_mask
                ns = s.copy()
                lost = ns.stack[1]
                if ns.live & 2:
                    fx.stack_overflow.add(lost)
                    self.diag(pc, "error", f"hardware stack overflow: CALL with 2 return addresses already "
                                           f"stacked; return address 0x{lost:03X} is lost")
                ns.stack = (ret_addr, ns.stack[0])
                ns.live = 1 | ((ns.live & 1) << 1)
                fx.targets.add(tgt)
                out.append((tgt, ns, "call"))
            return out

        if m == "goto":
            for base in self.page_bases(s):
                tgt = (base | ins.k) & dev.pc_mask
                fx.targets.add(tgt)
                out.append((tgt, s.copy(), "goto"))
            return out

        # ---------------- file register instructions
        f = ins.f
        fv = self.read(s, f, pc, fx)
        loc_f = self.loc_of(s, f)

        if ins.fmt == Fmt.F:
            if m == "movwf":
                val = s.w
                affected: tuple[str, ...] = ()
            else:  # clrf
                val = V.const(0)
                affected = ("z",)
            if f == 2:
                return self._pcl_write(pc, s, val, fx, affected_flags={"z": V.F1} if m == "clrf" else {})
            self.write(s, f, val, pc, affected, fx)
            if m == "clrf":
                s.z = V.F1
                s.prov = tuple(p for p in s.prov if p[0] != "z")
            fall()
            return out

        if ins.fmt == Fmt.FB:
            b = ins.b
            if m in ("bcf", "bsf"):
                val = V.map_unary(fv, "bset" if m == "bsf" else "bclr", b)
                if f == 2:
                    return self._pcl_write(pc, s, val, fx, {})
                if f == 3 and b in BIT_FLAG and BIT_FLAG[b] not in ("pd", "to"):
                    name = BIT_FLAG[b]
                    setattr(s, name, V.F1 if m == "bsf" else V.F0)
                    s.prov = tuple(p for p in s.prov if p[0] != name)
                else:
                    self.write(s, f, val, pc, (), fx)
                fall()
                return out
            # btfsc / btfss
            if f == 3 and b in BIT_FLAG:
                bp = s.get_flag(BIT_FLAG[b])
            else:
                bp = V.bit_possible(fv, b)
            skip_when = 0 if m == "btfsc" else 1
            for bitval in V.flag_values(bp):
                ns = s.copy()
                ok = True
                if f == 3 and b in BIT_FLAG:
                    ok = self.refine_flag(ns, BIT_FLAG[b], bitval)
                elif loc_f is not None:
                    ok = self.refine(ns, loc_f, V.bit_filter(fv, b, bitval))
                if not ok:
                    continue
                if bitval == skip_when:
                    fx.skip |= 2
                    out.append(((pc + 2) & dev.pc_mask, ns, "skip"))
                else:
                    fx.skip |= 1
                    out.append((nxt, ns, "fall"))
            return out

        # Fmt.FD
        d = ins.d
        flags: dict[str, int] = {}
        prov_new: list = []
        res: int
        if m in ("addwf", "subwf", "andwf", "iorwf", "xorwf"):
            op = {"addwf": "add", "subwf": "sub", "andwf": "and", "iorwf": "or", "xorwf": "xor"}[m]
            res, flags, by = self.alu2(op, fv, s.w, V.F0)
            if by is not None:
                for fl in flags:
                    t0, t1 = by[fl][0], by[fl][1]
                    # result location
                    if d == 0:
                        prov_new.append((fl, "w", t0[2], t1[2]))
                        if loc_f is not None:
                            prov_new.append((fl, loc_f, t0[0], t1[0]))
                    else:
                        if loc_f is not None:
                            prov_new.append((fl, loc_f, t0[2], t1[2]))
                        prov_new.append((fl, "w", t0[1], t1[1]))
        elif m in ("movf", "comf", "incf", "decf"):
            op = {"movf": None, "comf": "com", "incf": "inc", "decf": "dec"}[m]
            res = fv if op is None else V.map_unary(fv, op)
            z1 = res & 1
            z0 = res & ~1
            flags = {"z": (V.F1 if z1 else 0) | (V.F0 if z0 else 0)}
            if d == 0:
                prov_new.append(("z", "w", z0, z1))
            elif loc_f is not None:
                prov_new.append(("z", loc_f, z0, z1))
            if d == 0 and loc_f is not None:
                src0 = 0
                src1 = 0
                for x in V.values(fv) if fv != V.TOP else range(256):
                    r = x if op is None else (~x & 0xFF if op == "com" else (x + 1) & 0xFF if op == "inc"
                                              else (x - 1) & 0xFF)
                    if r == 0:
                        src1 |= 1 << x
                    else:
                        src0 |= 1 << x
                prov_new.append(("z", loc_f, src0, src1))
        elif m in ("rlf", "rrf"):
            res = 0
            cf = 0
            for cin in V.flag_values(s.c):
                for x in (V.values(fv) if fv != V.TOP else range(256)):
                    if m == "rlf":
                        r = ((x << 1) | cin) & 0xFF
                        co = x >> 7
                    else:
                        r = (x >> 1) | (cin << 7)
                        co = x & 1
                    res |= 1 << r
                    cf |= V.flag_of(co)
            flags = {"c": cf}
        elif m == "swapf":
            res = V.map_unary(fv, "swap")
        elif m in ("decfsz", "incfsz"):
            res = V.map_unary(fv, "dec" if m == "decfsz" else "inc")
        else:  # pragma: no cover
            raise ValueError(m)

        def apply(state: State, value: int) -> State | None:
            """Write result + flags into *state*; returns None for PCL writes."""
            affected = tuple(flags)
            for fl, fvset in flags.items():
                setattr(state, fl, fvset)
            if flags:
                state.prov = tuple(p for p in state.prov if p[0] not in flags)
            if d == 0:
                state.w = value
                self._drop_prov(state, "w")
            else:
                self.write(state, f, value, pc, affected, fx)
            if prov_new:
                state.prov = state.prov + tuple(prov_new)
            return state

        if m in ("decfsz", "incfsz"):
            zero = res & 1
            nonzero = res & ~1
            outcomes = []
            if nonzero:
                outcomes.append((False, nonzero))
            if zero:
                outcomes.append((True, zero))
            for skipped, val in outcomes:
                if d == 1 and f == 2:
                    fx.skip |= 2 if skipped else 1
                    for target, ns, kind in self._pcl_write(pc, s.copy(), val, fx, {}):
                        out.append(((target + int(skipped)) & dev.pc_mask, ns, kind))
                    continue
                ns = s.copy()
                apply(ns, val)
                if d == 0 and loc_f is not None:
                    src = V.map_unary(val, "inc" if m == "decfsz" else "dec")
                    if not self.refine(ns, loc_f, src):
                        continue
                if skipped:
                    fx.skip |= 2
                    out.append(((pc + 2) & dev.pc_mask, ns, "skip"))
                else:
                    fx.skip |= 1
                    out.append((nxt, ns, "fall"))
            return out

        if d == 1 and f == 2:
            return self._pcl_write(pc, s, res, fx, flags)
        apply(s, res)
        fall()
        return out

    def _pcl_write(self, pc: int, s: State, val: int, fx: Facts, affected_flags: dict) -> list:
        """A write to PCL: computed jump to {page | value} with PC<8> cleared."""
        out = []
        for fl, fv in affected_flags.items():
            setattr(s, fl, fv)
        s.prov = tuple(p for p in s.prov if p[0] not in affected_flags)
        fx.pcl_result |= val
        vals = V.values(val) if val != V.TOP else []
        if val == V.TOP:
            vals = self.table_heuristic(pc)
            if vals:
                fx.notes.add("heuristic-table")
                self.diag(pc, "info", f"computed jump index is unknown; assumed a {len(vals)}-entry "
                                      f"table following the jump (heuristic)")
            else:
                fx.notes.add("unresolved-computed-jump")
                self.diag(pc, "warning", "computed jump with unknown target (W not known here)")
                return out
        for base in self.page_bases(s):
            for v in vals:
                tgt = (base | v) & self.dev.pc_mask
                fx.targets.add(tgt)
                out.append((tgt, s.copy(), "computed"))
        return out

    def table_heuristic(self, pc: int) -> list[int]:
        """Guess the entries of a jump/lookup table that follows ``addwf PCL,F`` at *pc*.

        Entries are the run of RETLW/GOTO instructions starting right after the
        dispatch, stopping at the first other instruction or at the 256-word
        boundary (PCL arithmetic cannot carry into PC<8>).
        """
        word = self.img.words.get(pc)
        if word is None:
            return []
        ins = decode_cached(word)
        if not (ins.mnem == "addwf" and ins.f == 2 and ins.d == 1):
            return []
        out: list[int] = []
        # PCL arithmetic clears PC<8>: the table really starts at the low-half address
        a = (pc & ~0x1FF & self.dev.pc_mask) | ((pc + 1) & 0xFF)
        while True:
            w = self.img.words.get(a)
            if w is None:
                break
            i2 = decode_cached(w)
            if i2.mnem not in ("retlw", "goto"):
                break
            out.append(a & 0xFF)
            if (a & 0xFF) == 0xFF:
                break
            a += 1
        return out
