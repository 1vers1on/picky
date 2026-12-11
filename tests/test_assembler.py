"""Standalone assembler semantics, error cases and independent gpasm comparisons."""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from picky.assembler import AssemblyError, assemble, assemble_file
from picky.assembler.cli import main as asm_main
from picky.assembler.expr import ExpressionError, UndefinedSymbol, evaluate
from picky.cli import main
from picky.device import DEFAULT_DEVICE as DEV
from picky.isa import decode, Fmt
from picky.loader import load_hex, load_hex_text, load_binary_bytes
from picky.output.asm import render
from picky.program import Program
from picky.verify import assemble as gpasm, compare_images, verify_roundtrip

HERE = Path(__file__).parent


class Expressions(unittest.TestCase):
    def expr(self, source, radix=16):
        def lookup(name):
            if name == "label": return 0x123
            raise UndefinedSymbol(name)
        return evaluate(source, lookup, pc=0x42, radix=radix, defined=lambda n: n == "label")

    def test_radices_characters_and_address(self):
        for source, expected in [("10", 16), (".10", 10), ("d'10'", 10), ("b'1010'", 10),
                                 ("o'12'", 10), ("h'ff'", 255), ("0xff", 255), ("0b11", 3),
                                 ("0bad", 0xBAD), ("0BEEF", 0xBEEF),
                                 ("'A'", 65), ("A'B'", 66), ("'\\n'", 10), ("$+1", 0x43),
                                 ("high(label)", 1), ("low label", 0x23), ("upper 0x123456", 0x12)]:
            with self.subTest(source=source): self.assertEqual(self.expr(source), expected)
        self.assertEqual(self.expr("10", 10), 10)

    def test_gpasm_operator_precedence(self):
        for source, expected in [("1+2<<2", 12), ("1|2&4", 0), ("1||0&&0", 1),
                                 ("1==2<3", 1), ("-5/2", -2), ("-5%2", -1),
                                 ("~0 & 0xff", 255), ("defined(label)", 1), ("defined(missing)", 0)]:
            with self.subTest(source=source): self.assertEqual(self.expr(source), expected)

    def test_errors_and_arithmetic_limits(self):
        for source in ("1/0", "1<<1025", "1<<-1", "1 +", "(1", "1 2", "__import__('os').system('x')"):
            with self.subTest(source=source), self.assertRaises(ExpressionError): self.expr(source)


class AssemblyLanguage(unittest.TestCase):
    def test_forward_labels_and_equates(self):
        r = assemble("goto target\nvalue equ target+1\ntarget: movlw value\nend\ninvalid code\n")
        self.assertEqual(r.image.words, {0: 0xA01, 1: 0xC02})
        self.assertEqual(r.symbols["target"], 1)

    def test_forward_origin_and_equate_chain(self):
        r = assemble("org base\nmovlw .9\nbase equ mid\nmid equ .10\n")
        self.assertEqual(r.image.words, {10: 0xC09})

    def test_case_sensitive_symbols_and_ignore_case_option(self):
        r = assemble("FAULT equ .3\nfault: movlw FAULT\ngoto fault\n")
        self.assertEqual(r.symbols["FAULT"], 3)
        self.assertEqual(r.symbols["fault"], 0)
        self.assertEqual(assemble("Name equ .4\nmovlw name\n", ignore_case=True).image.words, {0: 0xC04})

    def test_builtin_device_header_without_external_tools(self):
        with patch.dict(os.environ, {"PATH": ""}):
            r = assemble("list p=12c508a\n#include <p12c508a.inc>\nmovwf GPIO\n__config _IntRC_OSC & _WDT_OFF\n")
        self.assertEqual(r.image.words, {0: 0x026})
        self.assertEqual(r.image.config, 0xFFA)

    def test_cblock_arrays_aliases_and_comments(self):
        r = assemble("cblock 7\na ; a byte\nb:.3 ; an array\nc\nendc\nalias equ b+1\nmovwf alias\n")
        self.assertEqual({n: r.symbols[n] for n in ("a", "b", "c", "alias")},
                         {"a": 7, "b": 8, "c": 11, "alias": 9})
        self.assertEqual(r.image.words, {0: 0x029})

    def test_text_definitions_and_conditional_assembly(self):
        source = """#define LEVEL .7
ifdef LEVEL
 if defined(LEVEL) && LEVEL == .7
  movlw LEVEL
 else
  invalid_instruction 0
 endif
endif
#undefine LEVEL
ifndef LEVEL
 movlw .9
endif
if 0
 bogus 999
elseif 1
 nop
else
 bogus 999
endif
"""
        self.assertEqual(assemble(source).image.words, {0: 0xC07, 1: 0xC09, 2: 0})

    def test_nested_macros_local_labels_defaults_and_exitm(self):
        source = """inner macro n=.2
 local loop
 movlw n
loop: nop
 goto loop
 endm
outer macro n
 inner n
 if n == .3
  exitm
 endif
 movlw .8
 endm
 outer .3
 inner
"""
        r = assemble(source)
        self.assertEqual(r.image.words, {0: 0xC03, 1: 0, 2: 0xA01, 3: 0xC02, 4: 0, 5: 0xA04})
        self.assertEqual(len([name for name in r.symbols if name.startswith("__M")]), 2)

    def test_assembly_loops_and_mutable_variables(self):
        r = assemble("i set 0\nwhile i < .4\nmovlw i\ni set i+1\nendw\nrept .2\nnop\nendr\n")
        self.assertEqual(r.image.words, {0: 0xC00, 1: 0xC01, 2: 0xC02, 3: 0xC03, 4: 0, 5: 0})
        self.assertEqual(r.symbols["i"], 4)

    def test_includes_relative_paths_guards_and_search_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "defs.inc").write_text("ifndef GUARD\n#define GUARD\nVALUE equ .13\nendif\n")
            (root / "main.asm").write_text('include "defs.inc"\ninclude "defs.inc"\nmovlw VALUE\n')
            r = assemble_file(root / "main.asm")
            self.assertEqual(r.image.words, {0: 0xC0D})
            r = assemble('include "defs.inc"\nmovlw VALUE', include_paths=[root])
            self.assertEqual(r.image.words, {0: 0xC0D})

    def test_data_layouts_and_configuration(self):
        r = assemble('dt "A\\r\\n",0\nde "AB",.67\ndb "AB",.67\ndw "AB",.67\n__idlocs 0x1234\n__config 0xFEA\n')
        self.assertEqual(list(r.image.words.values()), [0x841, 0x80D, 0x80A, 0x800,
                         65, 66, 67, 0x142, 0x300, 0x142, 67])
        self.assertEqual(r.image.idlocs, {0: 1, 1: 2, 2: 3, 3: 4})
        self.assertEqual(r.image.config, 0xFEA)
        self.assertTrue(any(d.severity == "warning" for d in r.diagnostics))

    def test_fill_res_alignment_and_current_address(self):
        r = assemble("fill (goto $),.2\nres .2\nalign .8\ndw $\n")
        self.assertEqual(r.image.words[0], 0xA00)
        self.assertEqual(r.image.words[1], 0xA01)
        self.assertEqual(r.image.words[8], 8)
        self.assertTrue(all(r.image.words[a] == 0xFFF for a in range(2, 8)))
        self.assertEqual(assemble("db $,$,$").image.words, {0: 0, 1: 0x100})

    def test_pseudo_instructions(self):
        r = assemble("clrc\nsetc\nclrz\nsetz\nskpc\nskpnc\nskpz\nskpnz\nmovfw 7\ntstf 7\nbz $\nreturn\n")
        self.assertEqual(list(r.image.words.values()), [0x403, 0x503, 0x443, 0x543, 0x703,
                         0x603, 0x743, 0x643, 0x207, 0x227, 0x643, 0xA0B, 0x800])

    def test_expanded_source_reassembles(self):
        source = """#define FLAG
cblock 7
temp
endc
M macro n
 local lab
lab: movlw n
 movwf temp
 endm
start: M .9
if defined(FLAG)
 goto start
endif
"""
        r = assemble(source)
        self.assertEqual(compare_images(r.image, assemble(r.expanded_text()).image), [])

    def test_hex_formats_binary_listing_and_map(self):
        r = assemble("start: movlw .42\norg .20\nsleep\n__idlocs 0x1234\n__config 0xFEA\n")
        for fmt in ("inhx8m", "inhx32", "inhx16"):
            with self.subTest(fmt=fmt): self.assertEqual(compare_images(r.image, load_hex_text(r.to_hex(fmt), DEV)), [])
        binary = r.to_binary(include_config=True)
        loaded = load_binary_bytes(binary, DEV)
        self.assertEqual(loaded.config, 0xFEA)
        self.assertEqual(loaded.words[0], 0xC2A)
        self.assertEqual(len(binary), (DEV.rom_words + 1) * 2)
        self.assertTrue(r.to_binary("big").startswith(bytes([0x0C, 0x2A])))
        self.assertIn("start", r.map_text())
        self.assertIn("C2A", r.listing_text())

    def test_all_4096_instruction_encodings(self):
        for block in range(8):
            lines = []
            expected = {}
            for a in range(512):
                word = block * 512 + a
                ins = decode(word)
                expected[a] = word
                if not ins.valid: lines.append(f"dw 0x{word:03X}"); continue
                if ins.fmt == Fmt.NONE: operands = ""
                elif ins.fmt in (Fmt.F, Fmt.TRIS): operands = f"0x{ins.f:X}"
                elif ins.fmt == Fmt.FD: operands = f"0x{ins.f:X},{ins.d}"
                elif ins.fmt == Fmt.FB: operands = f"0x{ins.f:X},{ins.b}"
                else: operands = f"0x{ins.k:X}"
                lines.append(ins.mnem + " " + operands)
            self.assertEqual(assemble("\n".join(lines)).image.words, expected)


class InvalidAssembly(unittest.TestCase):
    def test_diagnostics_and_invalid_operands(self):
        for source in (" movlw .256", "movwf .32", "bsf GPIO,.8", "movf 7,.2", "call 0x100",
                       "tris 1", "movlw missing", "movlw", "nop 1", " org .512\nnop", "org 0\nnop\norg 0\nnop",
                       "x: nop\nx: nop", "a equ b\nb equ a\nmovlw a", "x equ x", " if 1\nnop",
                       "cblock 7\na", " macro", "bad macro\nnop", "endm", "exitm", 'include "missing.inc"',
                       'dt "unterminated', "while 1\nx set 0\nendw", 'assert 0,"bad configuration"',
                       "    invalid_instruction", "list p=12c508a\nlist p=12c509a\nnop"):
            with self.subTest(source=source), self.assertRaises(AssemblyError):
                # Last case explicitly tests conflicting source/device selection.
                assemble(source, "12c508a")

    def test_circular_layout_and_recursion_limits(self):
        sources = ["base equ target\norg base\nnop\ntarget:\n",
                   "M macro\nM\nendm\nM\n", "#define X Y\n#define Y X\nmovlw X"]
        for source in sources:
            with self.subTest(source=source), self.assertRaises(AssemblyError): assemble(source)

    def test_source_location_and_macro_trace(self):
        source = "M macro\nmovlw .256\nendm\nM\n"
        with self.assertRaises(AssemblyError) as err: assemble(source, filename="test.asm")
        self.assertIn("test.asm:2", str(err.exception))
        self.assertIn("test.asm:4 (M)", str(err.exception))


class CommandLine(unittest.TestCase):
    def test_assembly_outputs_and_input_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "input.asm"
            src.write_text("label: movlw VALUE\nsleep\n")
            out, listing, symbols = root / "out.hex", root / "out.lst", root / "out.map"
            self.assertEqual(main(["asm", str(src), "-DVALUE=.9", "-o", str(out),
                                   "--listing", str(listing), "--map", str(symbols)]), 0)
            self.assertEqual(load_hex(str(out), DEV).words, {0: 0xC09, 1: 3})
            self.assertIn("label", symbols.read_text())
            original = src.read_bytes()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(asm_main([str(src), "-DVALUE=.9", "-o", str(src)]), 1)
            self.assertEqual(src.read_bytes(), original)

    def test_failure_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "in.asm", Path(tmp) / "out.hex"
            src.write_text("movlw .999\n")
            out.write_text("keep this")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(asm_main([str(src), "-o", str(out)]), 1)
            self.assertEqual(out.read_text(), "keep this")

    def test_duplicate_paths_and_warning_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "in.asm", Path(tmp) / "out.hex"
            src.write_text("dw 0xFFFF\n")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(asm_main([str(src), "-o", str(out), "--warnings-as-errors"]), 1)
                self.assertFalse(out.exists())
                self.assertEqual(asm_main([str(src), "-o", str(out), "--map", str(out)]), 1)
                self.assertFalse(out.exists())

    def test_verification_does_not_need_gpasm(self):
        p = Program.build(assemble("movlw .42\nsleep\n").image)
        with patch("shutil.which", return_value=None):
            ok, msg = verify_roundtrip(p)
        self.assertTrue(ok, msg)


@unittest.skipUnless(shutil.which("gpasm"), "gpasm not installed")
class GpasmCompatibility(unittest.TestCase):
    def test_cli_verification_with_includes_and_definitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "defs.inc").write_text("ifndef VALUE\n#define VALUE .7\nendif\n")
            source = root / "main.asm"
            source.write_text('include "defs.inc"\nmovlw VALUE\nend\n')
            out = root / "out.hex"
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                status = asm_main([str(source), "-DVALUE=.9", "-I", str(root), "-o", str(out), "--verify"])
            self.assertEqual(status, 0, stderr.getvalue())
            self.assertEqual(load_hex(str(out), DEV).words, {0: 0xC09})

    def test_additional_device_profiles_page_and_bank_selection(self):
        from picky.device import get_device
        for name in ("12c509a", "12f508", "12f509", "12c508"):
            with self.subTest(device=name):
                source = (f"list p={name}\n#include <p{name}.inc>\nbanksel 0x30\npagesel 0x200\nnop\nend\n")
                result = assemble(source)
                text, msg = gpasm(source, name)
                self.assertIsNotNone(text, msg)
                self.assertEqual(compare_images(result.image, load_hex_text(text, get_device(name))), [])

    def test_all_corpus_sources_and_disassembly_roundtrips(self):
        with tempfile.TemporaryDirectory() as tmp:
            for source in sorted((HERE / "corpus").glob("*.asm")):
                with self.subTest(source=source.name):
                    result = assemble_file(source)
                    out = Path(tmp) / (source.stem + ".hex")
                    subprocess.run(["gpasm", "-o", str(out), str(source)], capture_output=True, check=True)
                    self.assertEqual(compare_images(load_hex(str(out), DEV), result.image), [])
                    prog = Program.build(result.image)
                    self.assertTrue(verify_roundtrip(prog)[0])

    def test_expression_precedence_and_packed_data(self):
        source = '''list p=12c508a
dw 1|2&4, 1+2<<2, -5/2, -5%2, low 0x1ff+1
db "AB",.67,.68,.69
dw "AB",.67
de "AB",.67
end
'''
        text, msg = gpasm(source, "12c508a")
        self.assertIsNotNone(text, msg)
        self.assertEqual(compare_images(load_hex_text(text, DEV), assemble(source).image), [])


if __name__ == "__main__": unittest.main()
