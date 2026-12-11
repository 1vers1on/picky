"""Verified local arithmetic, pin sampling and sticky input-latch idioms."""

from functools import lru_cache

from .. import values as V
from ._utils import file_addresses, straight

NAME = "patterns"
ORDER = 25


def _gpr(prog, i, mnemonic=None, destination=1):
    return bool(i and (mnemonic is None or i.mnem == mnemonic) and i.d == destination and prog.dev.is_gpr(i.f))


@lru_cache(maxsize=128)
def _lfsr_period(mask):
    value = 1
    for period in range(1, 65536):
        value = (value >> 1) ^ (mask if value & 1 else 0)
        if value == 1: return period
        if value == 0: return None
    return None


def _arithmetic(prog):
    results = []
    for a in sorted(prog.code):
        seq = [prog.insns.get(a + n) for n in range(8)]
        i, j, k = seq[:3]
        if (_gpr(prog, i, "incf") and j and (j.mnem, j.f, j.b) == ("btfsc", 3, 2)
                and _gpr(prog, k, "incf") and i.f != k.f and straight(prog, a, 3, skips={a + 1})):
            results.append({"kind": "increment16", "address": a, "low": i.f, "high": k.f,
                            "evidence": list(range(a, a + 3)), "confidence": "exact_local_idiom"})
        if (i and (i.mnem, i.f, i.b) == ("bcf", 3, 0) and _gpr(prog, j)
                and _gpr(prog, k) and j.mnem == k.mnem and j.mnem in ("rrf", "rlf")
                and j.f != k.f and straight(prog, a, 3)):
            right = j.mnem == "rrf"
            results.append({"kind": "shift16_right" if right else "shift16_left", "address": a,
                            "low": k.f if right else j.f, "high": j.f if right else k.f,
                            "evidence": list(range(a, a + 3)), "confidence": "exact_local_idiom"})
        if all(seq[n] for n in range(6)):
            x0, x1, x2, x3, x4, x5 = seq[:6]
            if (_gpr(prog, x0, "movf", 0) and _gpr(prog, x2, "movf", 0)
                    and _gpr(prog, x1) and x1.mnem in ("addwf", "subwf")
                    and (x3.mnem, x3.f, x3.b) == ("btfsc" if x1.mnem == "addwf" else "btfss", 3, 0)
                    and _gpr(prog, x4, "incfsz", 0) and x4.f == x2.f
                    and _gpr(prog, x5, x1.mnem) and len({x0.f, x1.f, x2.f, x5.f}) == 4
                    and straight(prog, a, 6, skips={a + 3, a + 4})):
                results.append({"kind": "add16" if x1.mnem == "addwf" else "subtract16", "address": a,
                                "low": x1.f, "high": x5.f, "source_low": x0.f, "source_high": x2.f,
                                "evidence": list(range(a, a + 6)), "confidence": "exact_local_idiom"})
        if (all(seq) and (i.mnem, i.f, i.b) == ("bcf", 3, 0)
                and _gpr(prog, j, "rrf") and _gpr(prog, k, "rrf") and j.f != k.f
                and (seq[3].mnem, seq[3].f, seq[3].b) == ("btfss", 3, 0)
                and seq[4].mnem == "retlw" and seq[5].mnem == "movlw"
                and _gpr(prog, seq[6], "xorwf") and seq[6].f == j.f and seq[7].mnem == "retlw"
                and straight(prog, a, 8, skips={a + 3})):
            mask = seq[5].k << 8
            results.append({"kind": "galois_lfsr16", "address": a, "low": k.f, "high": j.f,
                            "feedback_mask": mask, "nonzero_seed1_period": _lfsr_period(mask),
                            "zero_is_fixed_point": True, "evidence": list(range(a, a + 8)),
                            "confidence": "exact_local_idiom"})
    # Bank-dependent operands do not establish one physical register pairing.
    verified = []
    for item in results:
        resolved = dict(item)
        for field in ("low", "high", "source_low", "source_high"):
            if field not in item: continue
            operand = item[field]
            targets = set().union(*(file_addresses(prog, address, operand)
                                  for address in item["evidence"] if prog.insns[address].f == operand))
            if len(targets) != 1: break
            resolved[field] = next(iter(targets))
        else:
            verified.append(resolved)
    return verified


def _latches(prog):
    results = []
    for f, variable in sorted(prog.variables.items()):
        if variable.bit_writes or not variable.writes: continue
        clears, resets, pins, valid = [], [], set(), True
        # Inspect physical targets directly, including bank-ambiguous and
        # speculative writers omitted from a definite variable access list.
        writers = [a for a in sorted(prog.code | prog.spec_code)
                   if prog.insns[a].writes_f() and f in file_addresses(prog, a, prog.insns[a].f)]
        for a in writers:
            i = prog.insns[a]
            if i.f == 0 or file_addresses(prog, a, i.f) != {f}:
                valid = False
                break
            previous = prog.insns.get(a - 1)
            if (i.mnem == "clrf" and previous and previous.mnem == "btfss" and previous.f == 6
                    and previous.b < 6 and straight(prog, a - 1, 2)):
                clears.append(a)
                pins.add(previous.b)
            elif i.mnem == "movwf" and V.single(prog.w_at(a)) == 255:
                resets.append(a)
            else:
                valid = False
        if not valid or not clears or not resets: continue
        results.append({"kind": "sticky_low_latch", "register": f, "pins": sorted(pins),
                        "clear_sites": clears, "reset_sites": resets, "reset_value": 255,
                        "active_value": 0, "confidence": "all_recovered_writes_checked"})
        role = "sticky low-sample latch for " + ", ".join(f"GP{b}" for b in sorted(pins))
        if role not in variable.roles: variable.roles.append(role)
        if len(pins) == 1:
            prog.suggest_var_name(f, f"sample_GP{next(iter(pins))}", 35)
        for fn in prog.functions.values():
            if fn.kind in ("sub", "entry") and any(a in fn.addrs for a in clears):
                if not fn.role: fn.role = "GPIO sampling"
    return results


def _samples(prog):
    results = []
    for a in sorted(prog.code):
        seq = [prog.insns.get(a + n) for n in range(4)]
        if not all(seq) or not straight(prog, a, 4, skips={a + 1}): continue
        clear, test, set_bit, rotate = seq
        if (clear.mnem == "bcf" and clear.f == 3 and clear.b == 0
                and test.mnem == "btfsc" and test.f == 6 and test.b < 6
                and (set_bit.mnem, set_bit.f, set_bit.b) == ("bsf", 3, 0)
                and _gpr(prog, rotate) and rotate.mnem in ("rrf", "rlf")):
            targets = file_addresses(prog, a + 3, rotate.f)
            if len(targets) != 1: continue
            results.append({"kind": "sample_into_shift_register", "address": a, "pin": test.b,
                            "register": next(iter(targets)), "insert_bit": 7 if rotate.mnem == "rrf" else 0,
                            "evidence": list(range(a, a + 4)), "confidence": "exact_local_idiom"})
    return results


def run(prog):
    arithmetic, latches, samples = _arithmetic(prog), _latches(prog), _samples(prog)
    for item in arithmetic:
        for field, position in (("low", "low"), ("high", "high")):
            variable = prog.variables.get(item[field])
            if variable:
                text = f"{position} byte in {item['kind']} at 0x{item['address']:03X}"
                if text not in variable.roles: variable.roles.append(text)
    for item in samples:
        variable = prog.variables.get(item["register"])
        if variable:
            variable.roles.append(f"samples GP{item['pin']} into bit {item['insert_bit']}")
    prog.extra[NAME] = {"arithmetic": arithmetic, "input_latches": latches, "serial_samples": samples}
    if arithmetic or latches or samples:
        prog.ann.add_header(f"{len(arithmetic)} verified arithmetic idiom(s), {len(latches)} sticky input latch(es), "
                            f"{len(samples)} pin-to-shift-register sample(s).", 40)
