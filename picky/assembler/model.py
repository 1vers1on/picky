"""Assembly results, source locations and portable output encodings."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..loader import Image, BLANK


@dataclass(frozen=True)
class SourceLine:
    text: str
    path: str
    number: int
    trace: tuple[str, ...] = ()

    def location(self):
        return f"{self.path}:{self.number}"


class AssemblyError(ValueError):
    def __init__(self, message, source=None):
        self.message, self.source = message, source
        text = f"{source.location()}: error: {message}" if source else message
        if source:
            text += f"\n    {source.text.strip()}"
            if source.trace:
                text += "\n" + "\n".join(f"    expanded from {s}" for s in source.trace)
        super().__init__(text)


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    message: str
    source: SourceLine

    def __str__(self):
        return f"{self.source.location()}: {self.severity}: {self.message}"


@dataclass
class ListingLine:
    address: int
    word: int
    source: SourceLine


def _record(address, payload=b"", kind=0, word_count=False):
    count = len(payload) // 2 if word_count else len(payload)
    raw = bytes([count, address >> 8, address & 255, kind]) + payload
    return ":" + (raw + bytes([-sum(raw) & 255])).hex().upper()


@dataclass
class AssemblyResult:
    image: Image
    symbols: dict[str, int]
    listing: list[ListingLine] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    expanded: list[SourceLine] = field(default_factory=list)
    passes: int = 0

    def to_hex(self, fmt="inhx32"):
        fmt = fmt.lower()
        if fmt not in ("inhx8m", "inhx32", "inhx16"):
            raise ValueError(f"unsupported HEX format {fmt!r}")
        words = dict(self.image.words)
        dev = self.image.device
        if self.image.config is not None:
            words[dev.config_addr] = self.image.config
        words.update({dev.idloc_addr + i: w for i, w in self.image.idlocs.items()})
        addrs, cursor = sorted(words), 0
        lines = [_record(0, b"\0\0", 4)] if fmt == "inhx32" else []
        while cursor < len(addrs):
            start, chunk = addrs[cursor], []
            while cursor < len(addrs) and addrs[cursor] == start + len(chunk) and len(chunk) < 8:
                chunk.append(words[addrs[cursor]])
                cursor += 1
            word_count = fmt == "inhx16"
            data = b"".join(w.to_bytes(2, "big" if word_count else "little") for w in chunk)
            lines.append(_record(start if word_count else start * 2, data, word_count=word_count))
        return "\n".join(lines + [_record(0, kind=1)]) + "\n"

    def to_binary(self, byte_order="little", include_config=False):
        """Full ROM dump, with an optional appended config word; IDs are HEX-only."""
        if byte_order not in ("little", "big"):
            raise ValueError("byte order must be little or big")
        words = [self.image.words.get(a, BLANK) for a in range(self.image.device.rom_words)]
        if include_config:
            if self.image.config is None:
                raise ValueError("no configuration word was assembled")
            words.append(self.image.config)
        return b"".join(w.to_bytes(2, byte_order) for w in words)

    def listing_text(self):
        lines = [f"; PICky assembler - {self.image.device.name}", "; ADDR WORD  SOURCE"]
        for item in self.listing:
            source = item.source
            lines.append(f"{item.address:03X}  {item.word:03X}  {source.location()}  {source.text.strip()}")
            lines.extend("; expanded from " + loc for loc in source.trace)
        return "\n".join(lines) + "\n"

    def map_text(self):
        lines = [f"; PICky symbols - {self.image.device.name}", "; VALUE  NAME"]
        lines.extend(f"{value:06X}  {name}" for name, value in sorted(self.symbols.items(), key=lambda t: (t[1], t[0])))
        return "\n".join(lines) + "\n"

    def expanded_text(self):
        return (f"        list p={self.image.device.gpasm_name}\n"
                f"        #include <{self.image.device.include}>\n" +
                "\n".join(f"; {s.location()}\n{s.text}" for s in self.expanded) + "\n        end\n")
