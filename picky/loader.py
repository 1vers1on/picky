"""Firmware image loading: Intel HEX (INHX8M / INHX32 / INHX16), raw binary dumps.

Program memory words of 12-bit PICs are stored little-endian, two bytes per
word, at byte address = 2 * word address (INHX8M/INHX32).  Some programmers
emit big-endian words or word-addressed records; those are detected and
normalised here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .device import Device

BLANK = 0xFFF  # erased EPROM word


@dataclass
class Image:
    device: Device
    words: dict[int, int] = field(default_factory=dict)      # program memory address -> word
    config: int | None = None
    idlocs: dict[int, int] = field(default_factory=dict)     # index 0..3 -> word
    extra: dict[int, int] = field(default_factory=dict)      # word address -> word, outside known regions
    source: str = ""
    fmt: str = ""
    notes: list[str] = field(default_factory=list)
    raw_widths: dict[int, int] = field(default_factory=dict)  # addr -> original value if it had bits above 0xFFF

    def word(self, addr: int) -> int | None:
        return self.words.get(addr)

    def is_blank(self, addr: int) -> bool:
        return self.words.get(addr, BLANK) == BLANK

    def programmed(self) -> list[int]:
        return sorted(a for a, w in self.words.items() if w != BLANK)

    def normalised(self) -> dict[str, object]:
        """Comparable form: blank words removed (absent == erased)."""
        return {
            "words": {a: w for a, w in self.words.items() if w != BLANK},
            "config": self.config,
            "idlocs": dict(self.idlocs),
        }


class LoadError(Exception):
    pass


def _parse_records(text: str) -> tuple[list[tuple[int, bytes]], bool]:
    """Accept Intel byte counts and Microchip INHX16 word counts."""
    recs: list[tuple[int, bytes]] = []
    base = 0
    word_counts = None
    eof = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if eof:
            raise LoadError(f"line {lineno}: data after end-of-file record")
        if not line.startswith(":"):
            raise LoadError(f"line {lineno}: not an Intel HEX record")
        try:
            rec = bytes.fromhex(line[1:])
        except ValueError as e:
            raise LoadError(f"line {lineno}: bad hex digits") from e
        if len(rec) < 5:
            raise LoadError(f"line {lineno}: record too short")
        count, addr, rtype = rec[0], (rec[1] << 8) | rec[2], rec[3]
        wc = rtype == 0 and count > 0 and len(rec) == count * 2 + 5
        expected = count * 2 if wc else count
        data = rec[4:-1]
        if len(data) != expected:
            raise LoadError(f"line {lineno}: length mismatch")
        if (sum(rec) & 0xFF) != 0:
            raise LoadError(f"line {lineno}: checksum error")
        if rtype == 0x00:
            if count:
                if word_counts is not None and word_counts != wc:
                    raise LoadError(f"line {lineno}: mixed byte and word record counts")
                word_counts = wc
            recs.append((base + addr, bytes(data)))
        elif rtype == 0x01:
            if count != 0 or addr != 0:
                raise LoadError(f"line {lineno}: invalid end-of-file record")
            eof = True
        elif rtype == 0x02:
            if count != 2 or addr != 0:
                raise LoadError(f"line {lineno}: invalid extended segment address")
            base = ((data[0] << 8) | data[1]) << 4
        elif rtype == 0x04:
            if count != 2 or addr != 0:
                raise LoadError(f"line {lineno}: invalid extended linear address")
            base = ((data[0] << 8) | data[1]) << 16
        elif rtype in (0x03, 0x05):
            if count != 4 or addr != 0:
                raise LoadError(f"line {lineno}: invalid start address record")
        else:
            raise LoadError(f"line {lineno}: unknown record type {rtype:#x}")
    if not eof:
        raise LoadError("missing end-of-file record")
    return recs, bool(word_counts)


def parse_intel_hex_records(text: str) -> list[tuple[int, bytes]]:
    """Parse HEX into (absolute record address, payload) pairs."""
    return _parse_records(text)[0]


def parse_intel_hex(text: str) -> dict[int, int]:
    """Parse Intel HEX text into a byte address -> byte map."""
    mem: dict[int, int] = {}
    for addr, data in parse_intel_hex_records(text):
        for i, b in enumerate(data):
            mem[addr + i] = b
    return mem


def _bytes_to_words(mem: dict[int, int], big_endian: bool) -> dict[int, int]:
    words: dict[int, int] = {}
    for baddr in sorted(mem):
        waddr = baddr >> 1
        if waddr in words:
            continue
        lo_b = mem.get(waddr * 2)
        hi_b = mem.get(waddr * 2 + 1)
        if big_endian:
            lo_b, hi_b = hi_b, lo_b
        if lo_b is None:
            lo_b = 0xFF
        if hi_b is None:
            hi_b = 0x0F if lo_b is not None else 0xFF
        words[waddr] = lo_b | (hi_b << 8)
    return words


def _score(words: dict[int, int], dev: Device) -> int:
    """How plausible is this word map for the device (higher is better)."""
    score = 0
    for a, w in words.items():
        if w > 0xFFF:
            score -= 4
        if a < dev.rom_words or a == dev.config_addr or dev.idloc_addr <= a < dev.idloc_addr + dev.idloc_count:
            score += 1
        else:
            score -= 2
    return score


def _place(words: dict[int, int], dev: Device, img: Image) -> None:
    for a, w in sorted(words.items()):
        if w > 0xFFF:
            img.raw_widths[a] = w
            if a < dev.rom_words:
                img.notes.append(f"word {a:#05x} = {w:#06x} has bits above bit 11; masked to {w & 0xFFF:#05x}")
            w &= 0xFFF
        if a < dev.rom_words:
            img.words[a] = w
        elif a == dev.config_addr:
            img.config = w
        elif dev.idloc_addr <= a < dev.idloc_addr + dev.idloc_count:
            img.idlocs[a - dev.idloc_addr] = w
        else:
            img.extra[a] = w
    if img.extra:
        lo, hi = min(img.extra), max(img.extra)
        img.notes.append(f"{len(img.extra)} word(s) outside program/ID/config space ({lo:#x}..{hi:#x}) ignored")


def load_hex(path: str, dev: Device, byte_order: str = "auto", word_addressed: bool | None = None) -> Image:
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        text = fh.read()
    return load_hex_text(text, dev, byte_order, word_addressed, source=path)


def _word_addressed(recs: list[tuple[int, bytes]], big_endian: bool) -> dict[int, int]:
    """INHX16-style: record address counts words, two bytes per word."""
    words: dict[int, int] = {}
    for addr, data in recs:
        if len(data) % 2:
            raise LoadError("word-addressed HEX record has an odd payload size")
        for i in range(0, len(data) - 1, 2):
            pair = data[i:i + 2]
            target = addr + i // 2
            value = int.from_bytes(pair, "big" if big_endian else "little")
            if target in words and words[target] != value:
                raise LoadError(f"conflicting data at word address 0x{target:X}")
            words[target] = value
    return words


def load_hex_text(text: str, dev: Device, byte_order: str = "auto", word_addressed: bool | None = None,
                  source: str = "<hex>") -> Image:
    recs, word_counts = _parse_records(text)
    if word_counts and word_addressed is False:
        raise LoadError("INHX16 word-counted records require word addressing")
    mem: dict[int, int] = {}
    for addr, data in recs:
        for i, b in enumerate(data):
            if addr + i in mem and mem[addr + i] != b and not word_counts:
                raise LoadError(f"conflicting data at byte address 0x{addr + i:X}")
            mem[addr + i] = b
    candidates: list[tuple[str, dict[int, int]]] = []
    orders = (["big", "little"] if word_counts else ["little", "big"]) if byte_order == "auto" else [byte_order]
    addr_modes = ([True] if word_counts else [False, True]) if word_addressed is None else [word_addressed]
    for wa in addr_modes:
        for order in orders:
            if wa:
                try:
                    words = _word_addressed(recs, order == "big")
                except LoadError:
                    if word_counts or word_addressed is True:
                        raise
                    continue
                candidates.append((f"word-addressed/{order}-endian", words))
            else:
                candidates.append((f"INHX8M/{order}-endian", _bytes_to_words(mem, order == "big")))
    best_name, best = max(candidates, key=lambda c: _score(c[1], dev))
    if best_name.startswith("INHX8M") and any((a ^ 1) not in mem for a in mem):
        raise LoadError("HEX contains an incomplete two-byte program word")
    img = Image(dev, source=source, fmt=best_name)
    if best_name != "INHX8M/little-endian":
        img.notes.append(f"input interpreted as {best_name} (auto-detected)")
    _place(best, dev, img)
    return img


def load_binary(path: str, dev: Device, byte_order: str = "auto", base: int = 0) -> Image:
    with open(path, "rb") as fh:
        data = fh.read()
    return load_binary_bytes(data, dev, byte_order, base, source=path)


def load_binary_bytes(data: bytes, dev: Device, byte_order: str = "auto", base: int = 0,
                      source: str = "<bin>") -> Image:
    if len(data) % 2:
        raise LoadError("raw binary must contain two bytes per program word (odd byte count)")
    cands = []
    for order in (["little", "big"] if byte_order == "auto" else [byte_order]):
        words = {base + i // 2: int.from_bytes(data[i:i + 2], order) for i in range(0, len(data), 2)}
        cands.append((order, words))
    order, words = max(cands, key=lambda c: (_score(c[1], dev), c[0] == "little"))
    img = Image(dev, source=source, fmt=f"binary/{order}-endian")
    # A raw dump of exactly rom_words(+1 config) words: last extra word may be config
    if len(words) == dev.rom_words + 1 and base == 0:
        cfg = words.pop(dev.rom_words)
        words[dev.config_addr] = cfg
        img.notes.append("binary has one word past program memory; treated as the config word")
    _place(words, dev, img)
    return img


def load_words(words: dict[int, int], dev: Device, config: int | None = None,
               idlocs: dict[int, int] | None = None, source: str = "<words>") -> Image:
    img = Image(dev, source=source, fmt="words")
    _place(dict(words), dev, img)
    if config is not None:
        img.config = config
    if idlocs:
        img.idlocs.update(idlocs)
    return img


def load(path: str, dev: Device, byte_order: str = "auto", fmt: str = "auto",
         word_addressed: bool | None = None) -> Image:
    if fmt == "auto":
        ext = os.path.splitext(path)[1].lower()
        if ext in (".hex", ".ihx", ".ihex", ".h", ".hx", ".obj"):
            fmt = "hex"
        elif ext in (".bin", ".rom", ".raw", ".dump"):
            fmt = "bin"
        else:
            with open(path, "rb") as fh:
                head = fh.read(64).lstrip()
            fmt = "hex" if head.startswith(b":") else "bin"
    if fmt == "hex":
        return load_hex(path, dev, byte_order, word_addressed)
    if fmt == "bin":
        return load_binary(path, dev, byte_order)
    raise LoadError(f"unknown input format {fmt!r}")
