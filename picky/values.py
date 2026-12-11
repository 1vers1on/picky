"""Abstract value domain: sets of 8-bit values encoded as 256-bit integers.

Bit v of a mask is set when the value v is possible.  This domain is exact for
small sets, captures bit-level knowledge (e.g. "bit 0 is 1, others unknown"
is the 128-element set of odd numbers) and joins by bitwise OR.

Single-bit flags use a 2-bit mask: bit0 = "may be 0", bit1 = "may be 1".
"""

from __future__ import annotations

from functools import lru_cache

TOP = (1 << 256) - 1
EMPTY = 0

F0 = 0b01  # flag may be 0
F1 = 0b10  # flag may be 1
FT = 0b11  # flag unknown


def const(v: int) -> int:
    return 1 << (v & 0xFF)


def from_values(vals) -> int:
    m = 0
    for v in vals:
        m |= 1 << (v & 0xFF)
    return m


def single(m: int) -> int | None:
    """The value if the set has exactly one element."""
    if m and not (m & (m - 1)):
        return m.bit_length() - 1
    return None


def count(m: int) -> int:
    return m.bit_count()


def values(m: int) -> list[int]:
    out = []
    while m:
        low = m & -m
        out.append(low.bit_length() - 1)
        m ^= low
    return out


def range_set(lo: int, hi: int) -> int:
    """Values lo..hi inclusive."""
    if lo > hi:
        return 0
    return ((1 << (hi - lo + 1)) - 1) << lo


def flag_of(b: int) -> int:
    return F1 if b else F0


def flag_single(f: int) -> int | None:
    if f == F0:
        return 0
    if f == F1:
        return 1
    return None


def flag_values(f: int) -> list[int]:
    return [v for v, bit in ((0, F0), (1, F1)) if f & bit]


@lru_cache(maxsize=65536)
def bit_filter(m: int, b: int, want: int) -> int:
    """Subset of m whose bit b equals want."""
    out = 0
    for v in values(m):
        if ((v >> b) & 1) == want:
            out |= 1 << v
    return out


@lru_cache(maxsize=65536)
def bit_possible(m: int, b: int) -> int:
    """Flag mask of possible values of bit b over the set m."""
    if m == TOP:
        return FT
    r = 0
    for v in values(m):
        r |= F1 if (v >> b) & 1 else F0
        if r == FT:
            break
    return r


@lru_cache(maxsize=65536)
def map_unary(m: int, op: str, k: int = 0) -> int:
    if m == 0:
        return 0
    out = 0
    if op == "and":
        for v in values(m):
            out |= 1 << (v & k)
    elif op == "or":
        for v in values(m):
            out |= 1 << (v | k)
    elif op == "xor":
        for v in values(m):
            out |= 1 << (v ^ k)
    elif op == "com":
        for v in values(m):
            out |= 1 << (~v & 0xFF)
    elif op == "inc":
        out = ((m << 1) | (m >> 255)) & TOP
    elif op == "dec":
        out = ((m >> 1) | ((m & 1) << 255)) & TOP
    elif op == "swap":
        for v in values(m):
            out |= 1 << (((v << 4) | (v >> 4)) & 0xFF)
    elif op == "bset":
        for v in values(m):
            out |= 1 << (v | (1 << k))
    elif op == "bclr":
        for v in values(m):
            out |= 1 << (v & ~(1 << k) & 0xFF)
    else:  # pragma: no cover
        raise ValueError(op)
    return out


def describe(m: int, max_items: int = 4, width: int = 2) -> str:
    """Human readable rendering of a value set."""
    if m == TOP:
        return "?"
    if m == 0:
        return "(none)"
    vs = values(m)
    if len(vs) == 1:
        return f"0x{vs[0]:0{width}X}"
    lo, hi = vs[0], vs[-1]
    if len(vs) == hi - lo + 1:
        return f"0x{lo:0{width}X}..0x{hi:0{width}X}"
    if len(vs) <= max_items:
        return "{" + ", ".join(f"0x{v:0{width}X}" for v in vs) + "}"
    # describe known bits
    k0 = 0xFF
    k1 = 0xFF
    for v in vs:
        k1 &= v
        k0 &= ~v & 0xFF
    known = k0 | k1
    if known:
        bits = "".join(("1" if (k1 >> i) & 1 else "0" if (k0 >> i) & 1 else "x") for i in range(7, -1, -1))
        return f"b'{bits}'"
    return f"one of {len(vs)} values"
