"""Exact compositional timing, including supported balanced GPIO sampling.

Loops are collapsed algebraically. Unknown branches, peripheral accesses,
computed jumps, recursion and unsupported arithmetic stop the proof.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import values as V

NAME = "timing"
ORDER = 30


class Unsupported(Exception):
    pass


@dataclass(frozen=True)
class Expr:
    a: int = 0
    b: int = 0

    def __add__(self, other):
        other = other if isinstance(other, Expr) else Expr(0, other)
        return Expr(self.a + other.a, self.b + other.b)

    def __mul__(self, other):
        if self.a and other.a:
            raise Unsupported
        return Expr(self.a * other.b + other.a * self.b, self.b * other.b)


class Timer:
    def __init__(self, prog):
        self.prog = prog
        self.insns = prog.insns
        self.loops = {}
        self.steps = 0
        for tail, i in self.insns.items():
            term = self.insns.get(tail - 1)
            targets = [d for d, k in prog.succ.get(tail, ()) if k == "goto"]
            if (i.mnem == "goto" and len(targets) == 1 and targets[0] <= tail - 1 and term
                    and term.mnem in ("decfsz", "incfsz") and term.d == 1 and prog.dev.is_gpr(term.f)):
                self.loops.setdefault(targets[0], []).append(tail)

    def eval(self, pc, env, stop=None, depth=0):
        cost = Expr()
        while pc != stop:
            self.steps += 1
            if self.steps > 4000 or depth > 1 or pc not in self.insns:
                raise Unsupported
            enclosing = [t for t in self.loops.get(pc, ()) if stop is None or t < stop]
            if enclosing:
                tail = max(enclosing)
                term = self.insns[tail - 1]
                count = env.get(term.f)
                if count is None:
                    raise Unsupported
                if not count.a:
                    n = count.b if term.mnem == "decfsz" else (-count.b) & 255
                    count = Expr(0, n or 256)
                elif count != Expr(1, 0) or term.mnem != "decfsz":
                    raise Unsupported
                initial_counter = env.get(term.f)
                first = dict(env)
                body, returned = self.eval(pc, first, tail - 1, depth)
                if returned or first.get(term.f) != initial_counter:
                    raise Unsupported
                second = dict(first)
                again, returned = self.eval(pc, second, tail - 1, depth)
                if returned or first != second or body != again:
                    raise Unsupported
                env.update(first)
                env[term.f] = Expr()
                cost += count * (body + 3) + -1
                pc = tail + 1
                continue
            i = self.insns[pc]
            if i.mnem in ("btfsc", "btfss") and i.f != 0:
                next_i = self.insns.get(pc + 1)
                # Both outcomes cost two cycles: skip, or test + one-cycle
                # RAM clear. The sampled value may vary on every iteration.
                if not next_i or next_i.mnem != "clrf" or not self.prog.dev.is_gpr(next_i.f):
                    raise Unsupported
                old = env.get(next_i.f)
                env[next_i.f] = Expr() if old == Expr() else None
                cost += 2
                pc += 2
                continue
            if i.mnem == "retlw":
                env["w"] = Expr(0, i.k)
                return cost + 2, True
            if i.mnem == "movlw":
                env["w"] = Expr(0, i.k)
            elif i.mnem == "clrw":
                env["w"] = Expr()
            elif i.mnem == "movwf" and self.prog.dev.is_gpr(i.f):
                env[i.f] = env.get("w")
            elif i.mnem == "clrf" and self.prog.dev.is_gpr(i.f):
                env[i.f] = Expr()
            elif i.mnem in ("nop", "clrwdt"):
                # CLRWDT only restarts the watchdog and sets /TO and /PD; the proof
                # already excludes resets and tracks no STATUS reset-cause bits.
                pass
            elif i.mnem in ("goto", "call"):
                targets = [d for d, k in self.prog.succ.get(pc, ()) if k == i.mnem]
                if len(targets) != 1:
                    raise Unsupported
                target = targets[0]
                if i.mnem == "goto":
                    if stop is not None and not pc < target <= stop:
                        raise Unsupported
                    cost += 2
                    pc = target
                    continue
                cycles, returned = self.eval(target, env, depth=depth + 1)
                if not returned:
                    raise Unsupported
                cost += cycles + 2
                pc += 1
                continue
            else:
                raise Unsupported
            cost += 1
            pc += 1
        return cost, False


def run(prog):
    results = {}
    for entry, fn in sorted(prog.functions.items()):
        if not fn.returns or fn.kind in ("main", "table", "unreferenced"):
            continue
        timer = Timer(prog)
        env = {"w": Expr(1, 0)}
        try:
            expr, returned = timer.eval(entry, env)
        except (Unsupported, RecursionError):
            continue
        if not returned or expr.a < 0 or expr.b < 0:
            continue
        has_loop = any(head in fn.addrs for head in timer.loops)
        has_padding = any(prog.insns[a].mnem == "nop" or
                          (prog.insns[a].mnem == "goto" and prog.succ.get(a) == [(a + 1, "goto")])
                          for a in fn.addrs if a in prog.insns)
        is_delay = bool(expr.a or has_loop or has_padding)
        fn.cycles = {"exact": True, "per_count": expr.a, "constant": expr.b,
                     "includes_call": False, "includes_retlw": True,
                     "kind": "delay" if is_delay else "routine",
                     "parameter": "N = entry W, with W=0 meaning N=256" if expr.a else None}
        results[entry] = fn.cycles
        if expr.a:
            text = f"Exact delay: {expr.a}*N + {expr.b} cycles; N = entry W (0 means 256); "
            name = f"delay_w_{entry:03X}"
        else:
            text = f"Exact {'delay' if is_delay else 'routine time'}: {expr.b} cycles ({prog.cycles_to_time(expr.b)}); "
            name = f"delay_{expr.b}cy_{entry:03X}"
        fn.summary.append(text + "includes RETLW, excludes caller's 2-cycle CALL. Assumes no reset.")
        if is_delay:
            if fn.role == "GPIO sampling":
                fn.role = "timed GPIO sampling"
                prog.suggest_name(entry, f"sample_delay_{entry:03X}", 40)
            else:
                fn.role = "software delay"
                prog.suggest_name(entry, name, 40)
        elif (any(isinstance(f, int) for f in env)
              and all(value is not None and value.a == 0 for f, value in env.items() if isinstance(f, int))
              and all(prog.insns[a].mnem in ("movlw", "movwf", "clrw", "clrf", "retlw")
                      for a in fn.addrs if a in prog.insns)):
            fn.role = "RAM initialization"
            fn.summary.append("Initializes RAM to constants.")
            prog.suggest_name(entry, f"init_ram_{entry:03X}", 40)
        for site in fn.callers:
            w = V.single(prog.w_at(site))
            if expr.a and w is None:
                continue
            cycles = expr.a * (w or 256) + expr.b + 2
            prog.ann.add_inline(site, f"{'delay' if is_delay else 'execution time'} {cycles} cycles = "
                                     f"{prog.cycles_to_time(cycles)} (including CALL/RETLW)", 40)
    prog.extra[NAME] = results
    # A straight-line loop can be timed even when it drives GPIO or does
    # arithmetic. Calls must already have a proved duration; any conditional
    # branch, computed jump or nested loop prevents a fixed-period claim.
    fixed_loops = 0
    for loop in prog.loops:
        if not loop.get("natural", True): continue
        head, tail = loop["head"], loop["tail"]
        if prog.insns[tail].mnem != "goto" or prog.succ.get(tail) != [(head, "goto")]:
            continue
        cycles = 0
        for address in range(head, tail + 1):
            ins = prog.insns.get(address)
            if (ins is None or not ins.valid or ins.is_skip or ins.mnem in ("retlw", "sleep")
                    or (ins.writes_f() and ins.f in (0, 2, 3))):
                break
            if ins.mnem == "call":
                targets = [d for d, k in prog.succ.get(address, ()) if k == "call"]
                fn = prog.functions.get(targets[0]) if len(targets) == 1 else None
                if fn is None or not fn.cycles:
                    break
                w = V.single(prog.w_at(address))
                if fn.cycles["per_count"] and w is None:
                    break
                cycles += fn.cycles["per_count"] * (w or 256) + fn.cycles["constant"] + 2
            elif ins.mnem == "goto":
                if address != tail and prog.succ.get(address) != [(address + 1, "goto")]:
                    break
                cycles += 2
            else:
                cycles += ins.cycles()
        else:
            loop["cycles"] = cycles
            loop["timing_exact"] = True
            prog.ann.add_before(head, f"Fixed loop period: {cycles} cycles = {prog.cycles_to_time(cycles)} "
                                     "per pass (assuming no reset).", 55)
            fixed_loops += 1
    if fixed_loops:
        prog.ann.add_header(f"{fixed_loops} straight-line loop(s) have a proved fixed cycle period.")
