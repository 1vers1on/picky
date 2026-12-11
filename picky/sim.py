"""Cycle-accurate simulator for 12-bit (baseline) PICs, PIC12C508A first.

Models: the full instruction set with exact cycle counts, the 2-level stack
(including its overflow behaviour), PCL writes clearing PC<8>, FSR/INDF,
TMR0 with prescaler (internal clock; external T0CKI edges from the input
model), the watchdog timer (with prescaler), SLEEP and the three wake-up
sources (WDT, pin change on GP0/GP1/GP3, none), the reset vector MOVLW
OSCCAL, configuration-dependent pin functions, and STATUS reset-cause bits.

Typical uses:

    sim = Sim(image)                      # power-on reset
    res = sim.run(max_cycles=2_000_000)   # whole-program run, records pin waveforms
    sim.pin_events                        # [(cycle, pin, level)], level 0/1/None (released/input)

    r = Sim(image).call(entry=0x00A, w=0x10)   # time one subroutine
    r.cycles, r.returned, r.w

Unknown values are not modelled symbolically; to check that a result does
not depend on uninitialised RAM or inputs, run twice with different seeds
(see ``call_is_deterministic``).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable

from .device import Device
from .loader import BLANK, Image

# compact opcodes for the inner loop
(OP_NOP, OP_OPTION, OP_SLEEP, OP_CLRWDT, OP_TRIS, OP_MOVWF, OP_CLRW, OP_CLRF, OP_SUBWF, OP_DECF, OP_IORWF,
 OP_ANDWF, OP_XORWF, OP_ADDWF, OP_MOVF, OP_COMF, OP_INCF, OP_DECFSZ, OP_RRF, OP_RLF, OP_SWAPF, OP_INCFSZ,
 OP_BCF, OP_BSF, OP_BTFSC, OP_BTFSS, OP_RETLW, OP_CALL, OP_GOTO, OP_MOVLW, OP_IORLW, OP_ANDLW, OP_XORLW,
 OP_INVALID) = range(34)

C, DC, Z, PD, TO, PA0, GPWUF = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x80

_FD = {0b000010: OP_SUBWF, 0b000011: OP_DECF, 0b000100: OP_IORWF, 0b000101: OP_ANDWF, 0b000110: OP_XORWF,
       0b000111: OP_ADDWF, 0b001000: OP_MOVF, 0b001001: OP_COMF, 0b001010: OP_INCF, 0b001011: OP_DECFSZ,
       0b001100: OP_RRF, 0b001101: OP_RLF, 0b001110: OP_SWAPF, 0b001111: OP_INCFSZ}


_STATUS_AFFECTED = {OP_ADDWF: C | DC | Z, OP_SUBWF: C | DC | Z,
                    OP_ANDWF: Z, OP_IORWF: Z, OP_XORWF: Z, OP_MOVF: Z,
                    OP_COMF: Z, OP_INCF: Z, OP_DECF: Z, OP_CLRF: Z,
                    OP_RLF: C, OP_RRF: C}


def predecode(w: int) -> tuple[int, int, int]:
    """(op, a, b): for f ops a=f b=d; bit ops a=f b=bit; literal ops a=k."""
    w &= 0xFFF
    if w < 0x020:
        if w == 0:
            return OP_NOP, 0, 0
        if w == 2:
            return OP_OPTION, 0, 0
        if w == 3:
            return OP_SLEEP, 0, 0
        if w == 4:
            return OP_CLRWDT, 0, 0
        if 5 <= w <= 7:
            return OP_TRIS, w, 0
        return OP_INVALID, w, 0
    if w < 0x040:
        return OP_MOVWF, w & 0x1F, 1
    if w == 0x040:
        return OP_CLRW, 0, 0
    if w < 0x060:
        return OP_INVALID, w, 0
    if w < 0x080:
        return OP_CLRF, w & 0x1F, 1
    if w < 0x400:
        return _FD[w >> 6], w & 0x1F, (w >> 5) & 1
    if w < 0x800:
        return (OP_BCF, OP_BSF, OP_BTFSC, OP_BTFSS)[(w >> 8) - 4], w & 0x1F, (w >> 5) & 7
    top = w >> 8
    if top == 8:
        return OP_RETLW, w & 0xFF, 0
    if top == 9:
        return OP_CALL, w & 0xFF, 0
    if top in (10, 11):
        return OP_GOTO, w & 0x1FF, 0
    return (OP_MOVLW, OP_IORLW, OP_ANDLW, OP_XORLW)[top - 12], w & 0xFF, 0


class SimHalt(Exception):
    pass


@dataclass
class CallResult:
    cycles: int
    returned: bool
    w: int | None
    reason: str = ""
    instructions: int = 0
    pcs: set[int] = field(default_factory=set)


@dataclass
class RunResult:
    cycles: int
    instructions: int
    reason: str
    resets: list[tuple[int, str]] = field(default_factory=list)


class Sim:
    """A baseline PIC.  ``inputs`` gives the external level of the GPIO pins.

    inputs: int (6-bit constant pin levels) or callable(cycle) -> int.
    ram_init: 'zero', 'random' or an int fill value (RAM is undefined at power-up).
    """

    def __init__(self, image: Image, inputs: int | Callable[[int], int] = 0x3F, ram_init="zero",
                 seed: int = 0, osccal: int | None = None, record: bool = True,
                 wdt_period_cycles: int | None = None, config: int | None = None,
                 clock_hz: int | None = None):
        self.img = image
        self.dev: Device = image.device
        dev = self.dev
        self.pc_mask = dev.pc_mask
        self.prog = [predecode(image.words.get(a, BLANK)) for a in range(dev.rom_words)]
        self.fsr_mask = (1 << dev.fsr_bits) - 1
        self.fsr_hi = 0xE0 if dev.fsr_bits == 5 else 0xC0
        self.banked = dev.fsr_bits > 5
        self.config = config if config is not None else (image.config if image.config is not None else 0xFFF)
        self.wdt_enabled = bool(self.config & 0x004)
        fosc = self.config & 0x3
        self.mclre = bool(self.config & 0x010)
        # pins unavailable as I/O due to the oscillator
        self.osc_pins = {0: 0x30, 1: 0x30, 2: 0x00, 3: 0x20}[fosc]
        self.inputs = inputs
        self.rng = random.Random(seed)
        self.ram_init = ram_init
        self.record = record
        self.osccal_value = osccal
        self.cycles = 0
        self.instructions = 0
        # WDT nominal period in instruction cycles at the configured clock (18 ms @ 4 MHz = 18000)
        self.clock_hz = clock_hz or self.dev.default_clock_hz
        self.wdt_base = (wdt_period_cycles if wdt_period_cycles is not None
                         else max(1, round(self.dev.wdt_period_us * 1e-6 * self.clock_hz / 4)))
        self.pin_events: list[tuple[int, int, int | None]] = []  # (cycle, pin, 0/1/None)
        self.resets: list[tuple[int, str]] = []
        self.on_step: Callable | None = None
        self.regs = [0] * (1 << dev.fsr_bits)
        self._init_ram()
        self.power_on_reset()

    # ------------------------------------------------------------------ state
    def _init_ram(self) -> None:
        for a in self.dev.gpr_addresses():
            if self.ram_init == "random":
                self.regs[a] = self.rng.randrange(256)
            elif isinstance(self.ram_init, int):
                self.regs[a] = self.ram_init & 0xFF
            else:
                self.regs[a] = 0

    def power_on_reset(self) -> None:
        self.status = TO | PD | (self.rng.randrange(8) if self.ram_init == "random" else 0)
        self.fsr = self.rng.randrange(256) & self.fsr_mask if self.ram_init == "random" else 0
        self.latch = self.rng.randrange(64) if self.ram_init == "random" else 0
        self.tmr0 = self.rng.randrange(256) if self.ram_init == "random" else 0
        self.osccal = 0x70 if self.dev.name in ("PIC12C508", "PIC12C509") else 0x80
        self._common_reset("power-on")

    def _common_reset(self, why: str) -> None:
        self.option = 0xFF
        self.tris = 0x3F
        self.status &= ~PA0
        self.w = self.rng.randrange(256) if self.ram_init == "random" else 0
        if not hasattr(self, "stack"):
            self.stack = [0, 0]
        self.prescaler = 0
        self.wdt = 0
        self.tmr0_inhibit = 0
        self.sleeping = False
        self.pc = self.dev.reset_vector
        if self.img.words.get(self.pc, BLANK) == BLANK and self.dev.osccal_at_reset:
            # factory calibration MOVLW not in the image: emulate it
            self._reset_movlw = True
        else:
            self._reset_movlw = False
        self.resets.append((self.cycles, why))
        self._last_pins = None
        self._emit_pins()
        self._gpio_snapshot = self._read_gpio()

    def reset(self, kind: str) -> None:
        """kind: 'wdt' (normal op), 'wdt-wake', 'pin-wake', 'mclr', 'mclr-wake'."""
        st = self.status
        if kind == "wdt":
            st = (st & ~(GPWUF | TO)) | PD
        elif kind == "wdt-wake":
            st &= ~(GPWUF | TO | PD)
        elif kind == "pin-wake":
            st = (st & ~PD) | TO | GPWUF
        elif kind == "mclr-wake":
            st = (st & ~(PD | GPWUF)) | TO
        elif kind == "mclr":
            st &= ~GPWUF
        self.status = st
        self._common_reset(kind)

    # ------------------------------------------------------------------ pins
    def _input_levels(self) -> int:
        v = self.inputs(self.cycles) if callable(self.inputs) else self.inputs
        return v & 0x3F

    def _effective_tris(self) -> int:
        t = self.tris | 0x08                      # GP3 is always an input
        if self.option & 0x20:                    # T0CS: GP2 is T0CKI
            t |= 0x04
        t |= self.osc_pins
        return t & 0x3F

    def _read_gpio(self) -> int:
        t = self._effective_tris()
        ext = self._input_levels()
        if not (self.option & 0x40):              # weak pull-ups on GP0, GP1, GP3
            pass                                  # inputs model already gives levels
        v = (ext & t) | (self.latch & ~t)
        v &= ~self.osc_pins
        return v & 0x3F

    def _emit_pins(self) -> None:
        if not self.record:
            return
        t = self._effective_tris()
        cur = tuple((None if (t >> i) & 1 else (self.latch >> i) & 1) for i in range(6))
        last = self._last_pins
        if last != cur:
            for i in range(6):
                if last is None or last[i] != cur[i]:
                    self.pin_events.append((self.cycles, i, cur[i]))
            self._last_pins = cur

    # ------------------------------------------------------------------ registers
    def _eff(self, f: int) -> int:
        if f == 0:
            a = self.fsr & self.fsr_mask
            return a
        if self.banked and f >= 0x10:
            return f | (self.fsr & 0x20)
        return f

    def read(self, f: int) -> int:
        a = self._eff(f)
        if f == 0 and (a & 0x1F) == 0:
            return 0
        base = a & 0x1F
        if self.banked and base < 0x10:
            a = base
        if a == 1:
            return self.tmr0
        if a == 2:
            return (self.pc + 1) & 0xFF   # pc still addresses the current instruction
        if a == 3:
            return self.status & 0xBF
        if a == 4:
            return self.fsr | self.fsr_hi
        if a == 5:
            return self.osccal
        if a == 6:
            return self._read_gpio()
        if a == 0:
            return 0
        return self.regs[a]

    def write(self, f: int, v: int) -> bool:
        """Write register; returns True when PCL was written (computed jump)."""
        v &= 0xFF
        a = self._eff(f)
        if f == 0 and (a & 0x1F) == 0:
            return False
        base = a & 0x1F
        if self.banked and base < 0x10:
            a = base
        if a == 1:
            self.tmr0 = v
            self.tmr0_inhibit = 2
            if not (self.option & 0x08):
                self.prescaler = 0
        elif a == 2:
            self.pc = (((self.status & PA0) << 4) & 0x200 & self.pc_mask) | v
            return True
        elif a == 3:
            # /TO and /PD are read-only
            self.status = (self.status & (TO | PD)) | (v & ~(TO | PD) & 0xBF)
        elif a == 4:
            self.fsr = v & self.fsr_mask
        elif a == 5:
            self.osccal = v & (0xFC if self.dev.name.startswith("PIC12C") else 0xFE)
        elif a == 6:
            self.latch = v & 0x3F
            self._emit_pins()
        elif a != 0:
            self.regs[a] = v
        return False

    # ------------------------------------------------------------------ timers
    def _tick(self, n: int) -> None:
        """Advance TMR0/WDT by n instruction cycles."""
        opt = self.option
        for _ in range(n):
            self.cycles += 1
            if not (opt & 0x20):  # internal clock
                if self.tmr0_inhibit:
                    self.tmr0_inhibit -= 1
                elif opt & 0x08:  # PSA=1: prescaler on WDT, TMR0 1:1
                    self.tmr0 = (self.tmr0 + 1) & 0xFF
                else:
                    self.prescaler += 1
                    if self.prescaler >= (2 << (opt & 7)):
                        self.prescaler = 0
                        self.tmr0 = (self.tmr0 + 1) & 0xFF
            if self.wdt_enabled:
                self.wdt += 1
        if opt & 0x20:
            self._t0cki_edges()

    def _t0cki_edges(self) -> None:
        lvl = (self._input_levels() >> 2) & 1
        prev = getattr(self, "_t0cki_prev", lvl)
        self._t0cki_prev = lvl
        edge = (prev == 0 and lvl == 1) if not (self.option & 0x10) else (prev == 1 and lvl == 0)
        if edge:
            if self.option & 0x08:
                self.tmr0 = (self.tmr0 + 1) & 0xFF
            else:
                self.prescaler += 1
                if self.prescaler >= (2 << (self.option & 7)):
                    self.prescaler = 0
                    self.tmr0 = (self.tmr0 + 1) & 0xFF

    def wdt_timeout_cycles(self) -> int:
        if self.option & 0x08:  # prescaler assigned to WDT
            return self.wdt_base << (self.option & 7)
        return self.wdt_base

    # ------------------------------------------------------------------ execution
    def step(self) -> int:
        """Execute one instruction (or one sleeping cycle). Returns cycles consumed."""
        if self.sleeping:
            return self._sleep_step()
        pc = self.pc
        if self._reset_movlw and pc == self.dev.reset_vector:
            op, a, b = OP_MOVLW, (self.osccal_value if self.osccal_value is not None else 0x80), 0
        else:
            op, a, b = self.prog[pc]
        if self.on_step is not None:
            self.on_step(self, pc)
        nxt = (pc + 1) & self.pc_mask
        cyc = 1
        st = self.status
        if op == OP_GOTO:
            nxt = (((st & PA0) << 4) & 0x200 | a) & self.pc_mask
            cyc = 2
        elif op == OP_DECFSZ or op == OP_INCFSZ:
            r = (self.read(a) + (-1 if op == OP_DECFSZ else 1)) & 0xFF
            if b:
                if self.write(a, r):
                    nxt = self.pc
                    cyc = 2
            else:
                self.w = r
            if r == 0:
                nxt = (nxt + 1) & self.pc_mask
                cyc = 2
        elif op == OP_BTFSC or op == OP_BTFSS:
            bit = (self.read(a) >> b) & 1
            if bit == (0 if op == OP_BTFSC else 1):
                nxt = (pc + 2) & self.pc_mask
                cyc = 2
        elif op == OP_MOVLW:
            self.w = a
        elif op == OP_MOVWF:
            if self.write(a, self.w):
                nxt = self.pc
                cyc = 2
        elif op == OP_MOVF:
            r = self.read(a)
            self.status = (st | Z) if r == 0 else (st & ~Z)
            if b:
                if self.write(a, r):
                    nxt = self.pc
                    cyc = 2
            else:
                self.w = r
        elif op == OP_BCF or op == OP_BSF:
            v = self.read(a)
            v = (v | (1 << b)) if op == OP_BSF else (v & ~(1 << b))
            if a == 3 and self._eff(a) == 3:
                # STATUS bit ops: /TO, /PD read-only
                if (1 << b) & (TO | PD):
                    pass
                else:
                    self.status = (st | (1 << b)) if op == OP_BSF else (st & ~(1 << b))
            elif self.write(a, v):
                nxt = self.pc
                cyc = 2
        elif op == OP_CALL:
            self.stack[1] = self.stack[0]
            self.stack[0] = nxt
            nxt = (((st & PA0) << 4) & 0x200 | a) & self.pc_mask
            cyc = 2
        elif op == OP_RETLW:
            self.w = a
            nxt = self.stack[0]
            self.stack[0] = self.stack[1]
            cyc = 2
        elif op in (OP_ADDWF, OP_SUBWF, OP_ANDWF, OP_IORWF, OP_XORWF):
            x = self.read(a)
            w = self.w
            if op == OP_ADDWF:
                t = x + w
                r = t & 0xFF
                flags = (C if t > 0xFF else 0) | (DC if (x & 0xF) + (w & 0xF) > 0xF else 0)
                aff = C | DC | Z
            elif op == OP_SUBWF:
                r = (x - w) & 0xFF
                flags = (C if x >= w else 0) | (DC if (x & 0xF) >= (w & 0xF) else 0)
                aff = C | DC | Z
            else:
                r = x & w if op == OP_ANDWF else (x | w if op == OP_IORWF else x ^ w)
                flags = 0
                aff = Z
            flags |= Z if r == 0 else 0
            if b:
                if self._eff(a) == 3 and a == 3:
                    self.status = ((r & ~aff & ~(TO | PD)) | (st & (TO | PD)) | flags) & 0xBF
                elif self.write(a, r):
                    nxt = self.pc
                    cyc = 2
                    self.status = (self.status & ~aff) | flags
                else:
                    self.status = (self.status & ~aff) | flags
            else:
                self.w = r
                self.status = (st & ~aff) | flags
        elif op in (OP_COMF, OP_INCF, OP_DECF):
            x = self.read(a)
            r = (~x if op == OP_COMF else (x + 1 if op == OP_INCF else x - 1)) & 0xFF
            flags = Z if r == 0 else 0
            if b:
                if self._eff(a) == 3 and a == 3:
                    self.status = ((r & ~Z & ~(TO | PD)) | (st & (TO | PD)) | flags) & 0xBF
                else:
                    if self.write(a, r):
                        nxt = self.pc
                        cyc = 2
                    self.status = (self.status & ~Z) | flags
            else:
                self.w = r
                self.status = (st & ~Z) | flags
        elif op == OP_RLF or op == OP_RRF:
            x = self.read(a)
            cin = st & C
            if op == OP_RLF:
                r = ((x << 1) | cin) & 0xFF
                co = x >> 7
            else:
                r = (x >> 1) | (cin << 7)
                co = x & 1
            if b:
                if self._eff(a) == 3 and a == 3:
                    self.status = ((r & ~C & ~(TO | PD)) | (st & (TO | PD)) | co) & 0xBF
                else:
                    if self.write(a, r):
                        nxt = self.pc
                        cyc = 2
                    self.status = (self.status & ~C) | co
            else:
                self.w = r
                self.status = (st & ~C) | co
        elif op == OP_SWAPF:
            x = self.read(a)
            r = ((x << 4) | (x >> 4)) & 0xFF
            if b:
                if self.write(a, r):
                    nxt = self.pc
                    cyc = 2
            else:
                self.w = r
        elif op == OP_CLRF:
            if self._eff(a) == 3 and a == 3:
                self.status = (st & (TO | PD)) | Z
            elif self.write(a, 0):
                nxt = self.pc
                cyc = 2
                self.status |= Z
            else:
                self.status |= Z
        elif op == OP_CLRW:
            self.w = 0
            self.status = st | Z
        elif op in (OP_IORLW, OP_ANDLW, OP_XORLW):
            r = (self.w | a) if op == OP_IORLW else ((self.w & a) if op == OP_ANDLW else (self.w ^ a))
            self.w = r
            self.status = (st | Z) if r == 0 else (st & ~Z)
        elif op == OP_NOP:
            pass
        elif op == OP_OPTION:
            self.option = self.w
            self._emit_pins()
        elif op == OP_TRIS:
            if a == 6:
                self.tris = self.w & 0x3F
                self._emit_pins()
        elif op == OP_CLRWDT:
            self.wdt = 0
            if self.option & 0x08:
                self.prescaler = 0
            self.status = st | TO | PD
        elif op == OP_SLEEP:
            self.wdt = 0
            if self.option & 0x08:
                self.prescaler = 0
            self.status = (st | TO) & ~PD
            self.sleeping = True
            self._gpio_snapshot = self._read_gpio()
            self.pc = nxt
            self.instructions += 1
            self._tick(1)
            return 1
        else:  # OP_INVALID
            raise SimHalt(f"invalid opcode at 0x{pc:03X}")
        # When STATUS is the destination, an ALU instruction disables writes
        # to all three arithmetic flag bits; unaffected flags retain old values
        # (e.g. CLRF STATUS preserves C/DC). This also applies through INDF.
        affected = _STATUS_AFFECTED.get(op, 0)
        if affected and b and (self._eff(a) & 0x1F) == 3:
            preserve = (C | DC | Z | TO | PD) & ~affected
            self.status = (self.status & ~preserve) | (st & preserve)
            if affected & Z:
                self.status = (self.status & ~Z) | (Z if op == OP_CLRF or r == 0 else 0)
        self.pc = nxt & self.pc_mask
        self.instructions += 1
        self._tick(cyc)
        if self.wdt_enabled and self.wdt >= self.wdt_timeout_cycles():
            self.reset("wdt")
        return cyc

    def _sleep_step(self) -> int:
        """One step of SLEEP. The main oscillator is stopped: TMR0 does not run,
        only the WDT (own RC oscillator) advances. With constant inputs the wait
        is fast-forwarded to the WDT time-out."""
        wake_on_change = not (self.option & 0x80)
        if not callable(self.inputs) and self.wdt_enabled:
            n = max(1, self.wdt_timeout_cycles() - self.wdt)
            if wake_on_change and (self._read_gpio() ^ self._gpio_snapshot) & 0x0B:
                n = 1
        else:
            n = 1
        self.cycles += n
        if self.wdt_enabled:
            self.wdt += n
            if self.wdt >= self.wdt_timeout_cycles():
                self.reset("wdt-wake")
                return n
        if wake_on_change:  # /GPWU = 0: wake on change of GP0, GP1, GP3
            if (self._read_gpio() ^ self._gpio_snapshot) & 0x0B:
                self.reset("pin-wake")
        return n

    # ------------------------------------------------------------------ drivers
    def run(self, max_cycles: int, stop: Callable[["Sim"], bool] | None = None,
            stop_on_sleep_forever: bool = True) -> RunResult:
        limit = self.cycles + max_cycles
        reason = "cycle limit"
        try:
            while self.cycles < limit:
                if self.sleeping and stop_on_sleep_forever and not self.wdt_enabled and \
                        (self.option & 0x80 or not callable(self.inputs)):
                    reason = "sleeping with no wake-up source"
                    break
                self.step()
                if stop is not None and stop(self):
                    reason = "stop condition"
                    break
        except SimHalt as e:
            reason = str(e)
        return RunResult(self.cycles, self.instructions, reason, list(self.resets))

    def call(self, entry: int, w: int | None = None, regs: dict[int, int] | None = None,
             max_cycles: int = 5_000_000, status: int | None = None, option: int | None = None,
             fsr: int | None = None) -> CallResult:
        """Execute the subroutine at *entry* as if CALLed; count cycles until its RETLW
        returns to the caller (the CALL and return-site cycles are not included; the
        RETLW is)."""
        sentinel = -0x7FFF
        if w is not None:
            self.w = w & 0xFF
        if regs:
            for a, v in regs.items():
                self.regs[a] = v & 0xFF
        if status is not None:
            self.status = status
        if option is not None:
            self.option = option
        if fsr is not None:
            self.fsr = fsr & self.fsr_mask
        self.stack = [sentinel, self.stack[0]]
        self.pc = entry
        self._reset_movlw = False
        start_c, start_i = self.cycles, self.instructions
        pcs: set[int] = set()
        depth_marker = sentinel
        try:
            while self.cycles - start_c < max_cycles:
                op = self.prog[self.pc][0]
                pcs.add(self.pc)
                if op == OP_RETLW and self.stack[0] == depth_marker:
                    self.step()
                    return CallResult(self.cycles - start_c, True, self.w, "returned",
                                      self.instructions - start_i, pcs)
                if op == OP_SLEEP:
                    return CallResult(self.cycles - start_c, False, None, "executes SLEEP",
                                      self.instructions - start_i, pcs)
                resets = len(self.resets)
                self.step()
                if len(self.resets) != resets:
                    return CallResult(self.cycles - start_c, False, None, "device reset (WDT)",
                                      self.instructions - start_i, pcs)
                if self.pc < 0:
                    break
        except SimHalt as e:
            return CallResult(self.cycles - start_c, False, None, str(e), self.instructions - start_i, pcs)
        return CallResult(self.cycles - start_c, False, None, "cycle limit", self.instructions - start_i, pcs)


def call_is_deterministic(image: Image, entry: int, w: int | None = None, regs: dict[int, int] | None = None,
                          trials: int = 3, max_cycles: int = 5_000_000, inputs_vary: bool = True,
                          **kw) -> tuple[CallResult | None, str]:
    """Time a subroutine under several random initial RAM / input states.

    Returns (result, "") if every trial returned with the same cycle count, else
    (None, reason)."""
    results = []
    for t in range(trials):
        rng = random.Random(1000 + t)
        inputs = rng.randrange(64) if inputs_vary else 0x3F
        sim = Sim(image, inputs=inputs, ram_init="random", seed=77 + t, record=False, **kw)
        sim.wdt_enabled = False
        r = sim.call(entry, w=w, regs=regs, max_cycles=max_cycles)
        results.append(r)
        if not r.returned:
            return None, r.reason
    cyc = {r.cycles for r in results}
    if len(cyc) != 1:
        return None, f"cycle count depends on runtime data ({min(cyc)}..{max(cyc)} cycles seen)"
    return results[0], ""
