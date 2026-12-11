"""Regression checks with independent corpus ground truth and gpasm fixtures."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from picky import values as V
from picky.absint import Engine, Facts, State
from picky.cli import main, parse_clock
from picky.device import DEFAULT_DEVICE as DEV, get_device
from picky.isa import decode, encode
from picky.loader import LoadError, load_binary_bytes, load_hex_text, load_words, parse_intel_hex_records
from picky.output.asm import AsmOptions, render
from picky.program import Program
from picky.sim import C, DC, Z, PD, TO, Sim
from picky.symbols import SymbolError, parse as parse_symbols
from picky.verify import assemble, compare_images, verify_roundtrip

CORPUS = Path(__file__).parent / "corpus"


def record(address, data=b"", kind=0, word_count=False):
    count = len(data) // 2 if word_count else len(data)
    raw = bytes([count, address >> 8, address & 255, kind]) + data
    return ":" + (raw + bytes([-sum(raw) & 255])).hex().upper() + "\n"


EOF = record(0, kind=1)


class Loading(unittest.TestCase):
    def test_malformed_records(self):
        for source in (":0100000400FB\n" + EOF, ":00000001FE\n", "", ":00000000\n",
                       record(0, b"\x01") + EOF, EOF + record(0, b"\0\0")):
            with self.subTest(source=source), self.assertRaises(LoadError):
                load_hex_text(source, DEV)

    def test_extended_address_and_split_word(self):
        text = record(0, b"\0\0", kind=4) + record(0, b"\x25") + record(1, b"\0") + EOF
        self.assertEqual(load_hex_text(text, DEV).words, {0: 0x025})

    def test_word_counted_format(self):
        text = record(0, b"\x0c\x90\x00\x25", word_count=True) + record(0xFFF, b"\x0f\xea", word_count=True) + EOF
        image = load_hex_text(text, DEV)
        self.assertEqual(image.words, {0: 0xC90, 1: 0x025})
        self.assertEqual(image.config, 0xFEA)

    def test_conflicting_records(self):
        for wc in (False, True):
            text = record(0, b"\0\0", word_count=wc) + record(0, b"\0\x01", word_count=wc) + EOF
            with self.subTest(word_counts=wc), self.assertRaises(LoadError):
                load_hex_text(text, DEV)

    def test_binary_orders(self):
        expected = {0: 0xC90, 1: 0x025}
        for order in ("little", "big"):
            data = b"".join(v.to_bytes(2, order) for v in expected.values())
            self.assertEqual(load_binary_bytes(data, DEV).words, expected)
        with self.assertRaises(LoadError):
            load_binary_bytes(b"\x00", DEV)

    def test_device_package_suffix(self):
        self.assertEqual(get_device("PIC12C508A-04/P"), DEV)


class CoreRegressions(unittest.TestCase):
    def test_indirect_pcl_write(self):
        words = {0: encode("movlw", k=2), 1: encode("movwf", f=4),
                 2: encode("movlw", k=7), 3: encode("movwf", f=0),
                 4: encode("sleep"), 7: encode("sleep")}
        p = Program.build(load_words(words, DEV), run_analyzers=False)
        self.assertIn((3, 7, "computed"), p.edges)
        self.assertNotIn(4, p.code)

    def test_pcl_write_clears_ninth_bit(self):
        words = {0: encode("goto", k=0x100), 0x100: encode("movlw", k=0x20),
                 0x101: encode("movwf", f=2), 0x20: encode("sleep")}
        p = Program.build(load_words(words, DEV), run_analyzers=False)
        self.assertIn((0x101, 0x20, "computed"), p.edges)

    def test_zero_result_pcl_skip(self):
        p = Program.build(load_words({0: encode("decfsz", f=2, d=1), 1: encode("sleep")}, DEV), run_analyzers=False)
        self.assertIn((0, 1, "computed"), p.edges)
        self.assertEqual(p.facts[0].skip, 2)

    def test_clrf_status_preserves_carry_flags(self):
        image = load_words({0: encode("clrf", f=3), 1: encode("sleep")}, DEV)
        engine = Engine(image, assume_reset=False)
        st = State(32)
        st.c = st.dc = V.F1
        result = engine.step(0, decode(image.words[0]), st, Facts())[0][1]
        self.assertEqual((result.c, result.dc, result.z), (V.F1, V.F1, V.F1))
        sim = Sim(image, record=False)
        sim.pc = 0
        sim.status = C | DC | PD | TO
        sim.step()
        self.assertEqual(sim.status, C | DC | Z | PD | TO)

    def test_status_write_invalidates_previous_comparison(self):
        # r7=1, compare with 5 (C=0), explicitly set C=1 through MOVWF
        # STATUS, then test C. The old comparison must not prune the path.
        words = {0: 0xC01, 1: 0x027, 2: 0xC05, 3: 0x087,
                 4: 0xC01, 5: 0x023, 6: 0x603, 7: 3}
        p = Program.build(load_words(words, DEV), run_analyzers=False)
        self.assertIn(7, p.code)

    def test_movf_status_uses_alu_zero_flag(self):
        image = load_words({0: encode("movf", f=3, d=1)}, DEV)
        sim = Sim(image, record=False)
        sim.pc, sim.status = 0, C | DC | Z | TO | PD
        sim.step()
        self.assertEqual(sim.status, C | DC | TO | PD)

    def test_reset_preserves_stack(self):
        sim = Sim(load_words({}, DEV), record=False)
        sim.stack = [0x11, 0x22]
        sim.reset("wdt")
        self.assertEqual(sim.stack, [0x11, 0x22])

    def test_unknown_pcl_has_explicit_finding(self):
        p = Program.build(load_words({0: encode("movwf", f=2)}, DEV))
        self.assertTrue(any("unknown target" in f.text for f in p.findings))

    def test_sparse_raw_ids(self):
        image = load_words({0: 3}, DEV, idlocs={1: 0xABC, 3: 0x123})
        p = Program.build(image)
        if shutil.which("gpasm"):
            ok, msg = verify_roundtrip(p)
            self.assertTrue(ok, msg)

    def test_masked_input_is_not_verified_as_identical(self):
        p = Program.build(load_words({0: 0xF003}, DEV))
        ok, msg = verify_roundtrip(p)
        self.assertFalse(ok)
        self.assertIn("masked", msg)


@unittest.skipUnless(shutil.which("gpasm"), "gpasm not installed")
class CorpusFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.images, cls.programs = {}, {}
        for name in ("io_blink_nested", "io_delay_ms", "proto_uart_tx", "edge_04_ascii_reserved"):
            out = Path(cls.tmp.name) / (name + ".hex")
            proc = subprocess.run(["gpasm", "-o", str(out), str(CORPUS / (name + ".asm"))],
                                  capture_output=True, text=True, check=True)
            image = load_hex_text(out.read_text(), DEV)
            cls.images[name] = image
            cls.programs[name] = Program.build(image)

    def test_all_gpasm_hex_formats(self):
        for fmt in ("inhx8m", "inhx32", "inhx16"):
            out = Path(self.tmp.name) / (fmt + ".hex")
            subprocess.run(["gpasm", "-a", fmt, "-o", str(out), str(CORPUS / "io_delay_ms.asm")],
                           capture_output=True, check=True)
            image = load_hex_text(out.read_text(), DEV)
            self.assertEqual(compare_images(self.images["io_delay_ms"], image), [], fmt)

    def test_independent_blink_delay_ground_truth(self):
        expected = json.loads((CORPUS / "io_blink_nested.expect.json").read_text())
        p = self.programs["io_blink_nested"]
        for entry in expected["timing"][:2]:
            address = int(entry["call_site_or_routine"], 0)
            self.assertTrue(p.functions[address].cycles["exact"])
            self.assertEqual(p.functions[address].cycles["constant"] + 2, entry["cycles"])
        loop = next(loop for loop in p.loops if loop["head"] == 0x11 and loop["tail"] == 0x16)
        self.assertEqual(loop["cycles"], expected["timing"][2]["cycles"])

    def test_uart_delay_formula(self):
        p = self.programs["proto_uart_tx"]
        self.assertEqual(p.functions[0x11].cycles["per_count"], 3)
        self.assertEqual(p.functions[0x11].cycles["constant"], 2)
        self.assertTrue(any("97 cycles" in t for t in p.ann.get_inline(0x1A)))
        result = Sim(self.images["proto_uart_tx"], record=False).call(0x11, w=0)
        self.assertTrue(result.returned)
        self.assertEqual(result.cycles, 3 * 256 + 2)

    def test_polling_routine_does_not_get_exact_delay(self):
        image = load_words({0: 0x902, 1: 0xA00, 2: 0x606, 3: 0xA02, 4: 0x800}, DEV)
        p = Program.build(image)
        self.assertEqual(p.functions[2].cycles, {})
        self.assertFalse(any(loop.get("timing_exact") for loop in p.loops))

    def test_table_string(self):
        p = self.programs["proto_uart_tx"]
        strings = [t["possible_string"] for t in p.extra["behavior"]["tables"] if "possible_string" in t]
        self.assertIn("Hello, PIC!\r\n", strings)

    def test_raw_ascii_remains_data(self):
        p = self.programs["edge_04_ascii_reserved"]
        self.assertIn(2, p.data_words)
        self.assertNotIn(2, p.spec_code)
        self.assertIn("raw ASCII data", render(p))
        self.assertIn("dw      0x028", render(p))

    def test_gpio_shadow_and_setup(self):
        p = self.programs["io_blink_nested"]
        self.assertIn("GPIO output shadow", " ".join(p.variables[0xA].roles))
        self.assertEqual(p.extra["behavior"]["io_setup"][0]["requested_outputs"], ["GP0", "GP1"])

    def test_every_output_format(self):
        import importlib
        p = self.programs["proto_uart_tx"]
        for fmt in ("asm", "json", "report", "lst", "dot", "c"):
            with self.subTest(format=fmt):
                text = importlib.import_module("picky.output." + fmt).render(p)
                self.assertTrue(text.endswith("\n"))
                self.assertGreater(len(text), 50)
                if fmt == "json":
                    obj = json.loads(text)
                    self.assertEqual(obj["schema_version"], 1)
                    self.assertEqual(obj["device"], "PIC12C508A")
                elif fmt == "dot" and shutil.which("dot"):
                    r = subprocess.run(["dot", "-Tsvg"], input=text, capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)

    def test_symbol_namespace_collisions(self):
        sy = parse_symbols("label 0 movlw\nvar 7 GPIO\nvar 8 GPIO\nbit 7 0 GPIO\nbit 8 1 GPIO\n")
        p = Program.build(self.images["io_blink_nested"], symbols=sy)
        names = list(p.labels.values()) + [v.name for v in p.variables.values()]
        names += [n for v in p.variables.values() for n in v.bit_names.values()]
        self.assertEqual(len(names), len(set(n.lower() for n in names)))
        self.assertTrue(verify_roundtrip(p)[0])

    def test_asm_options_preserve_image(self):
        p = self.programs["io_blink_nested"]
        source = render(p, AsmOptions(addresses=False, comments=False, header=False, uppercase=True))
        self.assertTrue(verify_roundtrip(p, source)[0])

    def test_no_analyzer_errors(self):
        for name, p in self.programs.items():
            self.assertEqual(p.analyzer_errors, [], name)


class InputErrors(unittest.TestCase):
    def test_invalid_symbols(self):
        for text in ("clock 0MHz", "bit 7 8 FLAG", "entry -1", "var 7", "var 7 x extra"):
            with self.subTest(text=text), self.assertRaises(SymbolError):
                parse_symbols(text)

    def test_invalid_clock(self):
        import argparse
        for value in ("0", "-1", "nan", "inf", "invalid"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                parse_clock(value)
        self.assertEqual(parse_clock("4MHz"), 4_000_000)

    def test_cli_errors_are_clean(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main(["/nonexistent/firmware.hex"]), 1)
        self.assertIn("cannot load", stderr.getvalue())

    def test_analyzer_listing(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(["--list-analyzers"]), 0)
        self.assertIn("timing:", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
