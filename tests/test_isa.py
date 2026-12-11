"""Instruction decoder tests: exhaustive comparison against gpdasm and gpasm round trips."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from picky.isa import Fmt, decode, encode  # noqa: E402


def _ihex(words: dict[int, int]) -> str:
    lines = [":020000040000FA"]
    addrs = sorted(words)
    i = 0
    while i < len(addrs):
        start = addrs[i]
        chunk = []
        while i < len(addrs) and addrs[i] == start + len(chunk) and len(chunk) < 8:
            chunk.append(words[addrs[i]])
            i += 1
        data = b"".join(w.to_bytes(2, "little") for w in chunk)
        baddr = start * 2
        rec = bytes([len(data), (baddr >> 8) & 0xFF, baddr & 0xFF, 0]) + data
        lines.append(":" + rec.hex().upper() + "%02X" % ((-sum(rec)) & 0xFF))
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def _norm(text: str) -> tuple[str, list[int]]:
    parts = text.replace(",", " ").split()
    mn = parts[0].lower()
    nums = [int(p, 0) for p in parts[1:]]
    return mn, nums


class DecodeVsGpdasm(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gpdasm"), "gpdasm not installed")
    def test_all_4096_words(self):
        tmp = tempfile.mkdtemp()
        ref: dict[int, str] = {}
        for blk in range(8):
            path = os.path.join(tmp, f"b{blk}.hex")
            with open(path, "w") as fh:
                fh.write(_ihex({a: blk * 512 + a for a in range(512)}))
            out = subprocess.run(["gpdasm", "-p12c508a", path], capture_output=True, text=True).stdout
            for line in out.splitlines():
                m = re.match(r"^([0-9a-f]+):\s+([0-9a-f]+)\s+(.*)$", line.strip())
                if m:
                    ref[int(m.group(2), 16)] = m.group(3).split(";")[0].strip()
        self.assertEqual(len(ref), 4096)
        mismatches = []
        for w in range(4096):
            ins = decode(w)
            g_mn, g_nums = _norm(ref[w])
            if not ins.valid:
                # we are stricter than gpdasm about 0x001 ("tris 1" is not a documented encoding)
                if g_mn == "dw" or w == 0x001:
                    continue
                mismatches.append((w, ins.mnem, ref[w]))
                continue
            ours = [x for x in (ins.f if ins.fmt in (Fmt.F, Fmt.FD, Fmt.FB, Fmt.TRIS) else None,
                                ins.d if ins.fmt == Fmt.FD else None,
                                ins.b if ins.fmt == Fmt.FB else None,
                                ins.k) if x is not None]
            if ins.mnem != g_mn or ours != g_nums:
                mismatches.append((w, f"{ins.mnem} {ours}", ref[w]))
        self.assertEqual(mismatches, [])


class EncodeDecode(unittest.TestCase):
    def test_encode_inverts_decode(self):
        for w in range(4096):
            ins = decode(w)
            if not ins.valid:
                continue
            kw = {}
            if ins.fmt in (Fmt.F, Fmt.FD, Fmt.FB, Fmt.TRIS):
                kw["f"] = ins.f
            if ins.fmt == Fmt.FD:
                kw["d"] = ins.d
            if ins.fmt == Fmt.FB:
                kw["b"] = ins.b
            if ins.fmt in (Fmt.K, Fmt.CALL, Fmt.GOTO):
                kw["k"] = ins.k
            self.assertEqual(encode(ins.mnem, **kw), w, hex(w))

    def test_counts(self):
        valid = [w for w in range(4096) if decode(w).valid]
        # 4096 - 0x001 - 0x008..0x01F (24) - 0x041..0x05F (31) = 4040
        self.assertEqual(len(valid), 4040)
        mnems = {decode(w).mnem for w in valid}
        self.assertEqual(len(mnems), 33)

    def test_cycles(self):
        self.assertEqual(decode(0xA00).cycles(), 2)      # goto
        self.assertEqual(decode(0x900).cycles(), 2)      # call
        self.assertEqual(decode(0x800).cycles(), 2)      # retlw
        self.assertEqual(decode(0x1E2).cycles(), 2)      # addwf PCL,F
        self.assertEqual(decode(0x022).cycles(), 2)      # movwf PCL
        self.assertEqual(decode(0x1C2).cycles(), 1)      # addwf PCL,W (does not write PCL)
        self.assertEqual(decode(0x2E7).cycles(False), 1)
        self.assertEqual(decode(0x2E7).cycles(True), 2)


if __name__ == "__main__":
    unittest.main()
