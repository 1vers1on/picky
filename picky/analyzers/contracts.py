"""Bit-granular routine inputs, definite assignments and transitive side effects.

All claims are relative to the recovered CFG. Incomplete/recursive control flow
never supplies definite writes to a caller. Preserved RAM bits are not treated as
newly assigned by BCF/BSF; GPIO read-modify-write reads pins, not a RAM shadow.
"""

from collections import deque
from dataclasses import dataclass, field
import re

from ..isa import FLAGS_AFFECTED
from ..fmt import reg
from ._utils import INTRA, file_addresses, call_targets

NAME = "contracts"
ORDER = 60
_STATUS = {0: "C", 1: "DC", 2: "Z", 3: "NOT_PD", 4: "NOT_TO", 5: "PA0", 7: "GPWUF"}
_RAM = re.compile(r"R([0-9A-F]{2})\.([0-7])\Z")


def ram_bits(address, bit=None):
    return {f"R{address:02X}.{b}" for b in (range(8) if bit is None else (bit,))}


def register_resources(prog, address, *, write=False, bit=None):
    if prog.dev.is_gpr(address): return ram_bits(address, bit)
    if address == 0: return set()
    if address == 2: return {"PC"} if write else set()
    if address == 3:
        selected = _STATUS.items() if bit is None else ((bit, _STATUS.get(bit)),)
        return {name for b, name in selected if name and (not write or b not in (3, 4))}
    if address == 6:
        prefix = "GPIO_LATCH" if write else "GP"
        return {prefix + str(b) for b in (range(6) if bit is None else (bit,)) if b < 6}
    return {prog.dev.sfr[address]} if address in prog.dev.sfr else set()


@dataclass
class Access:
    reads: set[str] = field(default_factory=set)
    writes: set[str] = field(default_factory=set)
    definite: set[str] = field(default_factory=set)
    unknown_indirect: bool = False


def instruction_access(prog, a):
    i = prog.insns[a]
    item = Access()
    m = i.mnem
    if not i.valid: return item
    if m in ("movwf", "option", "tris", "andlw", "iorlw", "xorlw") or m in (
            "subwf", "iorwf", "andwf", "xorwf", "addwf"):
        item.reads.add("W")
    if m in ("rrf", "rlf"): item.reads.add("C")
    if i.writes_w(): item.writes.add("W")
    flags = set(FLAGS_AFFECTED.get(m, ()))
    item.writes |= flags
    if m in ("clrwdt", "sleep"): item.writes.add("WDT")
    if m == "option": item.writes.add("OPTION")
    if m == "tris" and i.f == 6: item.writes.add("TRIS")
    item.definite |= item.writes
    if i.f is None or m == "tris": return item
    targets = file_addresses(prog, a, i.f)
    if i.f == 0:
        item.reads.add("FSR")
        item.unknown_indirect = len(targets) != 1
    elif prog.dev.fsr_bits > 5 and i.f >= 16:
        item.reads.add("FSR")
    for target in targets:
        if m in ("bcf", "bsf"):
            if target == 6:
                reads = register_resources(prog, target)
                writes = register_resources(prog, target, write=True)
                definite = writes
            else:
                writes = register_resources(prog, target, write=True, bit=i.b)
                reads = register_resources(prog, target) if target in (1, 4, 5) else set()
                definite = set() if target in (1, 4, 5) else writes
        else:
            bit = i.b if m in ("btfsc", "btfss") else None
            reads = register_resources(prog, target, bit=bit) if i.reads_f() else set()
            writes = register_resources(prog, target, write=True) if i.writes_f() else set()
            if target == 3 and flags: writes -= {"C", "DC", "Z"}
            definite = writes
        item.reads |= reads
        item.writes |= writes
        if len(targets) == 1: item.definite |= definite
    return item


def encode_resources(resources):
    ram, registers, pins = {}, [], []
    for resource in sorted(resources):
        match = _RAM.fullmatch(resource)
        if match:
            ram.setdefault(int(match[1], 16), []).append(int(match[2]))
        elif re.fullmatch(r"GP[0-5]", resource): pins.append(int(resource[2:]))
        else: registers.append(resource)
    return {"ram": ram, "registers": registers, "pins": pins}


def resource_text(prog, data):
    pieces = list(data["registers"])
    for address, bits in sorted(data["ram"].items()):
        name = reg(prog, int(address))
        if bits == list(range(8)): pieces.append(name)
        else: pieces.extend(f"{name}.{b}" for b in bits)
    pieces.extend(f"GP{b}" for b in data["pins"])
    return ", ".join(pieces) or "none"


@dataclass
class Summary:
    inputs: set[str]
    reads: set[str]
    writes: set[str]
    definite: set[str]
    complete: bool
    sites: dict = field(default_factory=dict)   # address -> RAM bits read before a definite write


def run(prog):
    accesses = {a: instruction_access(prog, a) for a in sorted(prog.code | prog.spec_code)}
    direct_reads, direct_writes, complete = {}, {}, {}
    for entry, fn in prog.functions.items():
        direct_reads[entry] = set().union(*(accesses[a].reads for a in fn.addrs if a in accesses))
        direct_writes[entry] = set().union(*(accesses[a].writes for a in fn.addrs if a in accesses))
        valid = not bool(fn.addrs & prog.spec_code)
        for a in fn.addrs:
            i, fx = prog.insns.get(a), prog.facts.get(a)
            if i is None or not i.valid: valid = False
            if fx and (fx.ret_to_unknown or fx.stack_overflow or fx.notes & {"heuristic-table", "unresolved-computed-jump"}):
                valid = False
            if any(d not in prog.code | prog.spec_code for d, k in prog.succ.get(a, ()) if k in INTRA):
                valid = False
            if i and i.mnem == "call" and not call_targets(prog, a): valid = False
        complete[entry] = valid
    # May-effects converge independently of call cycles. These are also the
    # conservative fallback when a recursive dependency cannot be summarized.
    may_reads = {e: set(v) for e, v in direct_reads.items()}
    may_writes = {e: set(v) for e, v in direct_writes.items()}
    may_indirect = {e: any(accesses[a].unknown_indirect for a in fn.addrs if a in accesses)
                    for e, fn in prog.functions.items()}
    for _ in range(len(prog.functions) + 1):
        changed = False
        for entry, fn in prog.functions.items():
            reads, writes = set(direct_reads[entry]), set(direct_writes[entry])
            indirect = may_indirect[entry]
            for callee in fn.callees:
                reads |= may_reads.get(callee, set())
                writes |= may_writes.get(callee, set())
                indirect |= may_indirect.get(callee, False)
            changed |= reads != may_reads[entry] or writes != may_writes[entry] or indirect != may_indirect[entry]
            may_reads[entry], may_writes[entry] = reads, writes
            may_indirect[entry] = indirect
        if not changed: break
    all_resources = set().union(*may_reads.values(), *may_writes.values())
    all_resources |= {"W", "C", "DC", "Z", "NOT_PD", "NOT_TO", "PA0", "GPWUF", "FSR", "OSCCAL", "OPTION", "TRIS", "TMR0", "WDT", "PC"}
    all_resources |= set().union(*(ram_bits(f) for f in prog.dev.gpr_addresses()))
    all_resources |= {f"GP{b}" for b in range(6)} | {f"GPIO_LATCH{b}" for b in range(6)}
    summaries, visiting = {}, set()

    def analyze(entry):
        if entry in summaries: return summaries[entry]
        if entry in visiting:
            return Summary(set(may_reads[entry]), set(may_reads[entry]), set(may_writes[entry]), set(), False)
        visiting.add(entry)
        fn = prog.functions[entry]
        effective = {}
        valid = complete[entry]
        for a in sorted(fn.addrs):
            if a not in accesses: continue
            own = accesses[a]
            reads, writes, definite = set(own.reads), set(own.writes), set(own.definite)
            if prog.insns[a].mnem == "call":
                targets = call_targets(prog, a)
                children = []
                for target in sorted(targets):
                    if target in prog.functions: children.append(analyze(target))
                    else: children.append(Summary(set(all_resources), set(all_resources), set(all_resources), set(), False))
                if not children: children = [Summary(set(all_resources), set(all_resources), set(all_resources), set(), False)]
                for child in children:
                    reads |= child.inputs
                    writes |= child.writes
                    valid &= child.complete
                child_definite = set.intersection(*(set(child.definite) for child in children))
                definite |= child_definite
            effective[a] = (reads, writes, definite)
        before, after, work = {entry: set()}, {}, deque([entry])
        while work:
            a = work.popleft()
            if a not in effective: continue
            outgoing = before[a] | effective[a][2]
            if after.get(a) == outgoing: continue
            after[a] = outgoing
            for d, kind in prog.succ.get(a, ()):
                if kind not in INTRA or d not in effective: continue
                # Re-entry never defines additional inputs at the function root.
                updated = set() if d == entry else outgoing if d not in before else before[d] & outgoing
                if d not in before or updated != before[d]:
                    before[d] = set(updated)
                    work.append(d)
        inputs = set().union(*(reads - before.get(a, set()) for a, (reads, _, _) in effective.items() if a in before))
        sites = {a: {r for r in reads - before[a] if _RAM.fullmatch(r)} for a, (reads, _, _) in effective.items() if a in before}
        writes = set().union(*(value[1] for value in effective.values()))
        returned = [after[a] for a in fn.exits if a in after]
        definite = set.intersection(*returned) if returned and valid else set()
        result = Summary(inputs, set(may_reads[entry]), writes, definite, bool(valid),
                         {a: v for a, v in sites.items() if v}) if valid else Summary(
            set(all_resources), set(all_resources), set(all_resources), set(), False)
        summaries[entry] = result
        visiting.remove(entry)
        return result

    for entry in sorted(prog.functions): analyze(entry)
    for entry, summary in sorted(summaries.items()):
        fn = prog.functions[entry]
        gpio_mask = sum(1 << b for b in range(6) if f"GPIO_LATCH{b}" in summary.writes)
        fn.contract = {"entry_inputs": encode_resources(summary.inputs), "may_read": encode_resources(summary.reads),
                       "may_write": encode_resources(summary.writes),
                       "definite_writes_on_recovered_returns": encode_resources(summary.definite),
                       "entry_input_sites": {a: encode_resources(v)["ram"] for a, v in sorted(summary.sites.items())},
                       "gpio_write_mask": gpio_mask, "complete": summary.complete,
                       "scope": "recovered CFG, including calls; asynchronous resets excluded",
                       "unknown_indirect": may_indirect[entry]}
        if fn.kind in ("main", "unreferenced"): continue
        if not summary.complete:
            fn.summary.append("Inputs/effects are unresolved: recovery contains a speculative, recursive or unknown path.")
            continue
        if summary.inputs:
            fn.summary.append("May read on entry (including calls): " + resource_text(prog, fn.contract["entry_inputs"]))
        ram_write = fn.contract["may_write"]["ram"]
        if ram_write:
            fn.summary.append("May write RAM (including calls): " + resource_text(prog, {"ram": ram_write, "registers": [], "pins": []}))
        changed = fn.contract["may_write"]["registers"]
        effects = [v for v in changed if not v.startswith("GPIO_LATCH") and v != "PC"]
        if gpio_mask: effects.append("GPIO latch")
        if effects: fn.summary.append("May change: " + ", ".join(effects))
        if fn.exits:
            from .. import values as V
            fn.summary.append("Literals at recovered RETLW exits: W = " + V.describe(fn.ret_values))
    prog.extra[NAME] = {e: fn.contract for e, fn in sorted(prog.functions.items())}
