"""Device profiles for 12-bit (baseline) PIC microcontrollers.

The primary target is the PIC12C508A.  Close relatives share the same core and
register map, so they are described here too: PIC12C508, PIC12C509(A) (two
512-word pages, a second RAM bank), and the flash parts PIC12F508/509.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConfigField:
    name: str          # short name, e.g. "FOSC"
    mask: int          # bit mask in the config word
    values: dict[int, tuple[str, str]]  # masked value -> (gpasm symbol, human description)
    description: str


@dataclass(frozen=True)
class Device:
    name: str                       # "PIC12C508A"
    gpasm_name: str                 # "12c508a"
    include: str                    # "p12c508a.inc"
    rom_words: int                  # total program words
    page_words: int                 # words per GOTO page (512 on all baseline parts)
    reset_vector: int               # address executed first (holds MOVLW OSCCAL)
    osccal_at_reset: bool           # reset vector holds a factory MOVLW calibration value
    ram_ranges: tuple[tuple[int, int], ...]   # inclusive general-purpose RAM ranges (FSR addresses)
    fsr_bits: int                   # number of implemented FSR bits (5 = 32 regs, 6 = 64)
    sfr: dict[int, str]
    sfr_bits: dict[str, dict[int, str]]
    option_bits: dict[int, str]
    tris_ports: dict[int, str]      # TRIS operand -> port name
    port_pins: tuple[str, ...]      # pin names of GPIO bits 0..n
    input_only_pins: frozenset[int]
    config_addr: int
    config_fields: tuple[ConfigField, ...]
    config_implemented: int         # mask of implemented config bits
    idloc_addr: int
    idloc_count: int
    stack_depth: int = 2
    default_clock_hz: int = 4_000_000
    wdt_period_us: int = 18_000     # nominal WDT time-out without prescaler
    pins: dict[int, str] = field(default_factory=dict)  # GPIO bit -> package pin description
    extra_notes: tuple[str, ...] = ()

    # ------------------------------------------------------------------
    @property
    def pages(self) -> int:
        return max(1, self.rom_words // self.page_words)

    @property
    def pc_mask(self) -> int:
        return self.rom_words - 1

    def is_gpr(self, f: int) -> bool:
        return any(lo <= f <= hi for lo, hi in self.ram_ranges)

    def gpr_addresses(self) -> list[int]:
        out: list[int] = []
        for lo, hi in self.ram_ranges:
            out.extend(range(lo, hi + 1))
        return out

    def reg_name(self, f: int) -> str | None:
        return self.sfr.get(f)

    def bit_name(self, f: int, b: int) -> str | None:
        reg = self.sfr.get(f)
        if reg is None:
            return None
        return self.sfr_bits.get(reg, {}).get(b)

    def decode_config(self, word: int) -> list[tuple[ConfigField, str, str]]:
        """Return (field, symbol, description) for every config field."""
        out = []
        for fld in self.config_fields:
            v = word & fld.mask
            sym, desc = fld.values.get(v, (f"0x{v:03X}", "unknown setting"))
            out.append((fld, sym, desc))
        return out

    def config_expression(self, word: int) -> str | None:
        """A gpasm __config expression equal to *word*, or None if impossible."""
        unimpl = 0xFFF & ~self.config_implemented
        if word & unimpl != unimpl:
            return None
        syms = []
        for fld, sym, _ in self.decode_config(word):
            if sym.startswith("0x"):
                return None
            syms.append(sym)
        return " & ".join(syms)


_STATUS_BITS = {0: "C", 1: "DC", 2: "Z", 3: "NOT_PD", 4: "NOT_TO", 5: "PA0", 7: "GPWUF"}
_STATUS_BITS_509 = dict(_STATUS_BITS)
_GPIO_BITS = {0: "GP0", 1: "GP1", 2: "GP2", 3: "GP3", 4: "GP4", 5: "GP5"}
_OPTION_BITS = {0: "PS0", 1: "PS1", 2: "PS2", 3: "PSA", 4: "T0SE", 5: "T0CS", 6: "NOT_GPPU", 7: "NOT_GPWU"}
_OSCCAL_BITS_C = {2: "CAL0", 3: "CAL1", 4: "CAL2", 5: "CAL3", 6: "CAL4", 7: "CAL5"}
_OSCCAL_BITS_F = {1: "CAL0", 2: "CAL1", 3: "CAL2", 4: "CAL3", 5: "CAL4", 6: "CAL5", 7: "CAL6"}

_SFR = {0: "INDF", 1: "TMR0", 2: "PCL", 3: "STATUS", 4: "FSR", 5: "OSCCAL", 6: "GPIO"}

_PINS_8DIP = {
    0: "pin 7 (GP0)",
    1: "pin 6 (GP1)",
    2: "pin 5 (GP2/T0CKI)",
    3: "pin 4 (GP3/MCLR/VPP, input only)",
    4: "pin 3 (GP4/OSC2)",
    5: "pin 2 (GP5/OSC1/CLKIN)",
}


def _config_fields() -> tuple[ConfigField, ...]:
    return (
        ConfigField("FOSC", 0x003, {
            0x000: ("_LP_OSC", "LP crystal oscillator (GP4/GP5 used by crystal)"),
            0x001: ("_XT_OSC", "XT crystal oscillator (GP4/GP5 used by crystal)"),
            0x002: ("_IntRC_OSC", "internal 4 MHz RC oscillator (GP4/GP5 are I/O)"),
            0x003: ("_ExtRC_OSC", "external RC oscillator (GP5 = OSC1 RC input)"),
        }, "oscillator selection"),
        ConfigField("WDTE", 0x004, {
            0x000: ("_WDT_OFF", "watchdog timer disabled"),
            0x004: ("_WDT_ON", "watchdog timer enabled"),
        }, "watchdog timer enable"),
        ConfigField("CP", 0x008, {
            0x000: ("_CP_ON", "code protection enabled (program memory readback restricted)"),
            0x008: ("_CP_OFF", "code protection off"),
        }, "code protection"),
        ConfigField("MCLRE", 0x010, {
            0x000: ("_MCLRE_OFF", "GP3/MCLR is a digital input; MCLR tied to VDD internally"),
            0x010: ("_MCLRE_ON", "GP3/MCLR is the external reset pin"),
        }, "master clear enable"),
    )


def _make(name: str, gp: str, rom: int, reset: int, ram, fsr_bits: int, idloc: int,
          osccal_bits, notes=()) -> Device:
    return Device(
        name=name, gpasm_name=gp, include=f"p{gp}.inc", rom_words=rom, page_words=512,
        reset_vector=reset, osccal_at_reset=True, ram_ranges=tuple(ram), fsr_bits=fsr_bits,
        sfr=dict(_SFR),
        sfr_bits={"STATUS": dict(_STATUS_BITS), "GPIO": dict(_GPIO_BITS), "OSCCAL": dict(osccal_bits)},
        option_bits=dict(_OPTION_BITS), tris_ports={6: "GPIO"},
        port_pins=("GP0", "GP1", "GP2", "GP3", "GP4", "GP5"), input_only_pins=frozenset({3}),
        config_addr=0xFFF, config_fields=_config_fields(), config_implemented=0x01F,
        idloc_addr=idloc, idloc_count=4, pins=dict(_PINS_8DIP), extra_notes=tuple(notes),
    )


DEVICES: dict[str, Device] = {}
for _d in (
    _make("PIC12C508A", "12c508a", 512, 0x1FF, [(0x07, 0x1F)], 5, 0x200, _OSCCAL_BITS_C),
    _make("PIC12C508", "12c508", 512, 0x1FF, [(0x07, 0x1F)], 5, 0x200, _OSCCAL_BITS_C),
    _make("PIC12C509A", "12c509a", 1024, 0x3FF, [(0x07, 0x1F), (0x30, 0x3F)], 6, 0x400, _OSCCAL_BITS_C),
    _make("PIC12C509", "12c509", 1024, 0x3FF, [(0x07, 0x1F), (0x30, 0x3F)], 6, 0x400, _OSCCAL_BITS_C),
    _make("PIC12F508", "12f508", 512, 0x1FF, [(0x07, 0x1F)], 5, 0x200, _OSCCAL_BITS_F),
    _make("PIC12F509", "12f509", 1024, 0x3FF, [(0x07, 0x1F), (0x30, 0x3F)], 6, 0x400, _OSCCAL_BITS_F),
):
    DEVICES[_d.name] = _d


def get_device(name: str) -> Device:
    key = name.upper().replace("PIC", "")
    for dev in DEVICES.values():
        if dev.name.replace("PIC", "") == key:
            return dev
    # tolerate suffixes such as "-04/P", "/JW", "-04I/SM"
    for dev in sorted(DEVICES.values(), key=lambda d: -len(d.name)):
        if key.startswith(dev.name.replace("PIC", "")):
            return dev
    raise KeyError(f"unknown device {name!r}; known: {', '.join(DEVICES)}")


DEFAULT_DEVICE = DEVICES["PIC12C508A"]
