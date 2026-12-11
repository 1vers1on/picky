"""12-bit (baseline) PIC instruction set: decoding, encoding and metadata.

Every 12-bit word decodes to exactly one Insn.  Words that are not defined
instructions decode with ``valid=False`` (mnemonic ``dw``) so that a
disassembly can always be re-assembled bit-for-bit.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Fmt(Enum):
    NONE = "none"        # nop, option, sleep, clrwdt, clrw
    TRIS = "tris"        # tris f   (f = 5..7)
    F = "f"              # movwf f, clrf f
    FD = "fd"            # byte-oriented f,d
    FB = "fb"            # bit-oriented f,b
    K = "k"              # 8-bit literal
    CALL = "call"        # 8-bit call target
    GOTO = "goto"        # 9-bit goto target
    DATA = "data"        # not a valid instruction


class Flow(Enum):
    NORMAL = "normal"
    SKIP = "skip"        # conditional skip of the next instruction
    GOTO = "goto"
    CALL = "call"
    RETURN = "return"
    SLEEP = "sleep"      # halts; wake-up is a device reset on baseline parts
    INVALID = "invalid"


# byte-oriented file register operations: opcode bits 11..6 -> mnemonic
_FD_OPS = {
    0b000010: "subwf", 0b000011: "decf", 0b000100: "iorwf", 0b000101: "andwf",
    0b000110: "xorwf", 0b000111: "addwf", 0b001000: "movf", 0b001001: "comf",
    0b001010: "incf", 0b001011: "decfsz", 0b001100: "rrf", 0b001101: "rlf",
    0b001110: "swapf", 0b001111: "incfsz",
}
_FD_OPS_REV = {v: k for k, v in _FD_OPS.items()}
_BIT_OPS = {0b0100: "bcf", 0b0101: "bsf", 0b0110: "btfsc", 0b0111: "btfss"}
_BIT_OPS_REV = {v: k for k, v in _BIT_OPS.items()}
_LIT_OPS = {0b1000: "retlw", 0b1100: "movlw", 0b1101: "iorlw", 0b1110: "andlw", 0b1111: "xorlw"}
_LIT_OPS_REV = {v: k for k, v in _LIT_OPS.items()}

# Status flags affected by each mnemonic (datasheet table).
FLAGS_AFFECTED: dict[str, tuple[str, ...]] = {
    "addwf": ("C", "DC", "Z"), "subwf": ("C", "DC", "Z"),
    "andwf": ("Z",), "iorwf": ("Z",), "xorwf": ("Z",), "andlw": ("Z",), "iorlw": ("Z",), "xorlw": ("Z",),
    "clrf": ("Z",), "clrw": ("Z",), "comf": ("Z",), "decf": ("Z",), "incf": ("Z",), "movf": ("Z",),
    "rlf": ("C",), "rrf": ("C",),
    "clrwdt": ("NOT_TO", "NOT_PD"), "sleep": ("NOT_TO", "NOT_PD"),
}

SKIP_MNEMS = frozenset({"btfsc", "btfss", "decfsz", "incfsz"})

DESCRIPTIONS: dict[str, str] = {
    "nop": "no operation",
    "option": "load OPTION register from W",
    "sleep": "enter power-down mode",
    "clrwdt": "clear watchdog timer",
    "tris": "load TRIS register from W",
    "movwf": "move W to f",
    "clrw": "clear W",
    "clrf": "clear f",
    "subwf": "subtract W from f",
    "decf": "decrement f",
    "iorwf": "inclusive OR W with f",
    "andwf": "AND W with f",
    "xorwf": "exclusive OR W with f",
    "addwf": "add W and f",
    "movf": "move f",
    "comf": "complement f",
    "incf": "increment f",
    "decfsz": "decrement f, skip if zero",
    "rrf": "rotate f right through carry",
    "rlf": "rotate f left through carry",
    "swapf": "swap nibbles of f",
    "incfsz": "increment f, skip if zero",
    "bcf": "bit clear f",
    "bsf": "bit set f",
    "btfsc": "bit test f, skip if clear",
    "btfss": "bit test f, skip if set",
    "retlw": "return with literal in W",
    "call": "call subroutine",
    "goto": "unconditional branch",
    "movlw": "move literal to W",
    "iorlw": "inclusive OR literal with W",
    "andlw": "AND literal with W",
    "xorlw": "exclusive OR literal with W",
}


@dataclass(frozen=True, slots=True)
class Insn:
    word: int
    mnem: str
    fmt: Fmt
    f: int | None = None
    d: int | None = None        # 0 = W, 1 = F
    b: int | None = None
    k: int | None = None
    valid: bool = True
    note: str = ""              # decoder remark (reserved encodings etc.)

    @property
    def flow(self) -> Flow:
        if not self.valid:
            return Flow.INVALID
        m = self.mnem
        if m in SKIP_MNEMS:
            return Flow.SKIP
        if m == "goto":
            return Flow.GOTO
        if m == "call":
            return Flow.CALL
        if m == "retlw":
            return Flow.RETURN
        if m == "sleep":
            return Flow.SLEEP
        return Flow.NORMAL

    @property
    def is_skip(self) -> bool:
        return self.valid and self.mnem in SKIP_MNEMS

    def writes_f(self) -> bool:
        """True if the instruction writes its file register operand."""
        if not self.valid:
            return False
        if self.fmt == Fmt.FD:
            return self.d == 1
        if self.fmt == Fmt.F:
            return True
        if self.fmt == Fmt.FB:
            return self.mnem in ("bcf", "bsf")
        return False

    def reads_f(self) -> bool:
        if not self.valid:
            return False
        if self.fmt == Fmt.FD:
            return True
        if self.fmt == Fmt.FB:
            return True  # bcf/bsf are read-modify-write
        return False

    def writes_w(self) -> bool:
        if not self.valid:
            return False
        if self.fmt == Fmt.FD:
            return self.d == 0
        return self.mnem in ("clrw", "movlw", "iorlw", "andlw", "xorlw", "retlw")

    def cycles(self, skipped: bool = False) -> int:
        """Instruction cycles. Writes to PCL also take 2 cycles."""
        if not self.valid:
            return 1
        m = self.mnem
        if m in ("goto", "call", "retlw"):
            return 2
        if m in SKIP_MNEMS:
            return 2 if skipped else 1
        if self.writes_f() and self.f == 2:
            return 2
        return 1


def decode(word: int) -> Insn:
    """Decode one 12-bit instruction word."""
    w = word & 0xFFF
    if w != word:
        return Insn(word, "dw", Fmt.DATA, valid=False, note="value wider than 12 bits")
    top4 = w >> 8
    if top4 == 0:
        if w < 0x020:
            if w == 0x000:
                return Insn(w, "nop", Fmt.NONE)
            if w == 0x002:
                return Insn(w, "option", Fmt.NONE)
            if w == 0x003:
                return Insn(w, "sleep", Fmt.NONE)
            if w == 0x004:
                return Insn(w, "clrwdt", Fmt.NONE)
            if 0x005 <= w <= 0x007:
                note = "" if w == 0x006 else "TRIS register not implemented on this device"
                return Insn(w, "tris", Fmt.TRIS, f=w, note=note)
            return Insn(w, "dw", Fmt.DATA, valid=False, note="reserved opcode")
        if w < 0x040:
            return Insn(w, "movwf", Fmt.F, f=w & 0x1F)
        if w == 0x040:
            return Insn(w, "clrw", Fmt.NONE)
        if w < 0x060:
            return Insn(w, "dw", Fmt.DATA, valid=False,
                        note="reserved CLRW variant (0x040 with nonzero low bits)")
        if w < 0x080:
            return Insn(w, "clrf", Fmt.F, f=w & 0x1F)
    if top4 <= 3:
        op6 = w >> 6
        mn = _FD_OPS.get(op6)
        if mn is not None:
            return Insn(w, mn, Fmt.FD, f=w & 0x1F, d=(w >> 5) & 1)
    if 4 <= top4 <= 7:
        return Insn(w, _BIT_OPS[top4], Fmt.FB, f=w & 0x1F, b=(w >> 5) & 7)
    if top4 == 0b1001:
        return Insn(w, "call", Fmt.CALL, k=w & 0xFF)
    if top4 in (0b1010, 0b1011):
        return Insn(w, "goto", Fmt.GOTO, k=w & 0x1FF)
    mn = _LIT_OPS.get(top4)
    if mn is not None:
        return Insn(w, mn, Fmt.K, k=w & 0xFF)
    return Insn(w, "dw", Fmt.DATA, valid=False, note="undecodable")  # pragma: no cover


_DECODE_CACHE = [decode(i) for i in range(4096)]


def decode_cached(word: int) -> Insn:
    if 0 <= word < 4096:
        return _DECODE_CACHE[word]
    return decode(word)


def encode(mnem: str, f: int | None = None, d: int | None = None, b: int | None = None,
           k: int | None = None) -> int:
    """Encode an instruction (used by tests)."""
    m = mnem.lower()
    fixed = {"nop": 0x000, "option": 0x002, "sleep": 0x003, "clrwdt": 0x004, "clrw": 0x040}
    if m in fixed:
        return fixed[m]
    if m == "tris":
        return f & 0x7
    if m == "movwf":
        return 0x020 | (f & 0x1F)
    if m == "clrf":
        return 0x060 | (f & 0x1F)
    if m in _FD_OPS_REV:
        return (_FD_OPS_REV[m] << 6) | ((d & 1) << 5) | (f & 0x1F)
    if m in _BIT_OPS_REV:
        return (_BIT_OPS_REV[m] << 8) | ((b & 7) << 5) | (f & 0x1F)
    if m == "call":
        return 0x900 | (k & 0xFF)
    if m == "goto":
        return 0xA00 | (k & 0x1FF)
    if m in _LIT_OPS_REV:
        return (_LIT_OPS_REV[m] << 8) | (k & 0xFF)
    raise ValueError(mnem)
