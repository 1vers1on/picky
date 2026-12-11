"""Firmware checks, resource summaries and the call-graph/cross-reference writers."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from picky.assembler import assemble, assemble_file
from picky.cli import main
from picky.output import callgraph, xref
from picky.output.json import render as json_output
from picky.output.report import render as report
from picky.program import Program
from picky.sim import Sim

HERE = Path(__file__).parent
INTRC_WDT_OFF = 0xFEA
INTRC_WDT_ON = 0xFEE


def analyzed(source, config=INTRC_WDT_OFF, device=None):
    prefix = f"__config 0x{config:03X}\n" if config is not None else ""
    return Program.build(assemble(prefix + source, device).image)


def checks(prog, kind=None):
    return [f for f in prog.findings if f.source == "checks" and (kind is None or kind in f.text)]


def watchdog_resets(prog, cycles=100_000):
    sim = Sim(prog.img, record=False)
    sim.run(cycles)
    return [why for _, why in sim.resets if "wdt" in why]


class Watchdog(unittest.TestCase):
    # OPTION 0xC7 moves the prescaler to TMR0, so the watchdog times out after its nominal 18 ms.
    UNSERVICED = "movwf OSCCAL\nclrwdt\nmovlw 0xC7\noption\nloop: incf 7,F\nmovf 7,W\nmovwf GPIO\ngoto loop\n"
    SERVICED = "movwf OSCCAL\nmovlw 0xC7\noption\nloop: call kick\nmovwf GPIO\ngoto loop\nkick: clrwdt\nretlw 0\n"

    def test_inescapable_loop_without_clrwdt_is_reset_by_the_watchdog(self):
        prog = analyzed(self.UNSERVICED, INTRC_WDT_ON)
        found = checks(prog, "never executes CLRWDT")
        self.assertEqual([(f.addr, f.severity) for f in found], [(4, "warning")])
        self.assertIn("nominal 18 ms", found[0].text)
        self.assertEqual(prog.extra["checks"]["watchdog"]["unserviced_loops"][0]["addresses"], [4, 5, 6, 7])
        self.assertTrue(watchdog_resets(prog))

    def test_reset_option_value_gives_the_prescaled_timeout(self):
        # OPTION resets to 0xFF: prescaler 1:128 on the watchdog.
        prog = analyzed("movwf OSCCAL\nloop: incf 7,F\ngoto loop\n", INTRC_WDT_ON)
        self.assertIn("nominal 2304 ms", checks(prog, "no CLRWDT")[0].text)

    def test_clrwdt_in_a_callee_services_the_loop(self):
        prog = analyzed(self.SERVICED, INTRC_WDT_ON)
        self.assertEqual(checks(prog, "CLRWDT"), [])
        self.assertEqual(watchdog_resets(prog), [])

    def test_disabled_watchdog_produces_no_loop_findings(self):
        prog = analyzed(self.UNSERVICED, INTRC_WDT_OFF)
        self.assertEqual(checks(prog, "never executes CLRWDT"), [])
        self.assertEqual(len(checks(prog, "disables the watchdog")), 1)
        self.assertEqual(watchdog_resets(prog), [])

    def test_idle_self_loop_is_only_informational(self):
        prog = analyzed("movwf OSCCAL\nclrwdt\nbsf GPIO,0\ngoto $\n", INTRC_WDT_ON)
        [finding] = checks(prog, "never executes CLRWDT")
        self.assertEqual((finding.addr, finding.severity), (3, "info"))
        self.assertIn("Loop at 0x003", finding.text)

    def test_program_without_any_service_gets_one_program_wide_warning(self):
        prog = analyzed("movwf OSCCAL\nl: btfsc GPIO,3\ngoto l\ngoto l\n", INTRC_WDT_ON)
        self.assertEqual(len(checks(prog, "no CLRWDT or SLEEP is reachable")), 1)
        self.assertEqual(checks(prog, "never executes CLRWDT"), [])

    def test_loop_with_an_exit_is_not_reported(self):
        prog = analyzed("movwf OSCCAL\nclrwdt\nl: btfsc GPIO,3\ngoto l\nsleep\n", INTRC_WDT_ON)
        self.assertEqual(checks(prog, "never executes CLRWDT"), [])

    def test_clrwdt_delay_is_timed_and_matches_the_simulator(self):
        from picky.sim import call_is_deterministic
        result = assemble_file(HERE / "corpus" / "flow_wdt_supervisor.asm")
        prog = Program.build(result.image)
        fn = prog.functions[result.symbols["delay_ms"]]
        self.assertEqual((fn.cycles["per_count"], fn.cycles["constant"]), (999, 2))
        for w in (1, 100, 0):
            measured, reason = call_is_deterministic(result.image, fn.entry, w=w)
            self.assertIsNotNone(measured, reason)
            self.assertEqual(measured.cycles, 999 * (w or 256) + 2)

    def test_supervised_corpus_program(self):
        result = assemble_file(HERE / "corpus" / "flow_wdt_supervisor.asm")
        prog = Program.build(result.image)
        data = prog.extra["checks"]
        self.assertTrue(data["watchdog"]["enabled"])
        self.assertEqual(data["watchdog"]["unserviced_loops"], [])
        self.assertEqual(data["osccal"]["calibrated_from_reset_w"], 0)
        self.assertEqual(prog.label(result.symbols["after_watchdog"]), "on_watchdog_timeout")
        # wdt_count is deliberately retained across a watchdog reset; the finding says so.
        [finding] = checks(prog, "may be read")
        self.assertIn("retained across wake-up", finding.text)
        self.assertEqual(data["uninitialized_reads"][0]["register"], result.symbols["wdt_count"])

    def test_unknown_configuration_makes_no_claim(self):
        prog = analyzed(self.UNSERVICED, None)
        self.assertIsNone(prog.extra["checks"]["watchdog"]["enabled"])
        self.assertEqual(checks(prog, "CLRWDT"), [])


class Oscillator(unittest.TestCase):
    def test_missing_calibration_write(self):
        prog = analyzed("clrf GPIO\nsleep\n")
        self.assertEqual(len(checks(prog, "OSCCAL is never written")), 1)

    def test_calibration_from_reset_w(self):
        prog = analyzed("movwf OSCCAL\nsleep\n")
        self.assertEqual(checks(prog, "OSCCAL"), [])
        self.assertEqual(prog.extra["checks"]["osccal"]["calibrated_from_reset_w"], 0)

    def test_constant_calibration_value(self):
        prog = analyzed("movlw 0x80\nmovwf OSCCAL\nsleep\n")
        [finding] = checks(prog, "constant 0x80")
        self.assertEqual(finding.addr, 1)
        self.assertIsNone(prog.extra["checks"]["osccal"]["calibrated_from_reset_w"])

    def test_external_oscillator_does_not_need_osccal(self):
        prog = analyzed("clrf GPIO\nsleep\n", config=0xFE9)   # XT oscillator
        self.assertEqual(checks(prog, "OSCCAL"), [])

    def test_reset_vector_contents(self):
        self.assertEqual(len(checks(analyzed("movwf OSCCAL\nsleep\norg 0x1FF\ngoto 0\n"), "reset vector holds GOTO")), 1)
        prog = analyzed("movwf OSCCAL\nsleep\norg 0x1FF\nmovlw 0x34\n")
        self.assertEqual(prog.extra["checks"]["osccal"]["reset_vector_calibration"], 0x34)


class ResetCauses(unittest.TestCase):
    def test_handlers_are_named_and_explained(self):
        prog = analyzed("movwf OSCCAL\nbtfss STATUS,NOT_TO\ngoto wd\nbtfsc STATUS,GPWUF\ngoto wake\n"
                        "btfsc STATUS,NOT_PD\ngoto plain\nsleep\nwd: sleep\nwake: sleep\nplain: sleep\n")
        self.assertEqual(prog.labels[8], "on_watchdog_timeout")
        self.assertEqual(prog.labels[9], "on_pin_change_wake")
        # BTFSC NOT_PD runs the GOTO when NOT_PD=1, which is not the SLEEP case: no name.
        self.assertNotIn("after_sleep", prog.labels.values())
        tests = prog.extra["checks"]["reset_causes"]["bit_tests"]
        self.assertEqual([(t["address"], t["bit"]) for t in tests], [(1, "NOT_TO"), (3, "GPWUF"), (5, "NOT_PD")])
        self.assertIn("NOT_TO=0: a watchdog time-out", " ".join(prog.ann.get_inline(1)))

    def test_handler_label_matches_simulated_watchdog_reset(self):
        prog = analyzed("movwf OSCCAL\nmovlw 0xC7\noption\nbtfss STATUS,NOT_TO\ngoto wd\nl: goto l\n"
                        "wd: bsf GPIO,0\nclrwdt\ngoto wd\n", INTRC_WDT_ON)
        self.assertEqual(prog.label(6), "on_watchdog_timeout")
        sim = Sim(prog.img, record=False)
        sim.run(60_000)
        self.assertTrue(sim.pc in (6, 7, 8) and [why for _, why in sim.resets if "wdt" in why])


class RamChecks(unittest.TestCase):
    def test_read_before_write_reports_the_reading_instruction(self):
        prog = analyzed("movwf OSCCAL\nmovf 7,W\nmovwf GPIO\nclrf 7\nsleep\n")
        [finding] = checks(prog, "may be read before it is written")
        self.assertEqual((finding.addr, finding.severity), (1, "info"))
        self.assertEqual(prog.extra["checks"]["uninitialized_reads"][0]["reads"], [1])

    def test_initialized_ram_is_not_reported(self):
        prog = analyzed("movwf OSCCAL\nclrf 7\nmovf 7,W\nmovwf GPIO\nsleep\n")
        self.assertEqual(checks(prog, "may be read"), [])

    def test_read_inside_a_callee_is_resolved_to_the_callee_instruction(self):
        prog = analyzed("movwf OSCCAL\ncall get\nmovwf GPIO\nsleep\nget: movf 8,W\nretlw 0\n")
        [finding] = checks(prog, "may be read")
        self.assertEqual(finding.addr, 4)
        self.assertIn("via the call at 0x001", finding.text)

    def test_callee_definite_write_initializes_for_the_caller(self):
        prog = analyzed("movwf OSCCAL\ncall init\nmovf 8,W\nmovwf GPIO\nsleep\ninit: clrf 8\nretlw 0\n")
        self.assertEqual(checks(prog, "may be read"), [])

    def test_bit_level_reads_are_reported_by_bit(self):
        prog = analyzed("movwf OSCCAL\nbsf 7,1\nmovf 7,W\nmovwf GPIO\nsleep\n")
        [finding] = checks(prog, "may be read")
        self.assertIn("bits 0,2,3,4,5,6,7", finding.text)

    def test_shift_in_register_is_not_reported(self):
        prog = analyzed("movwf OSCCAL\nmovlw 8\nmovwf 8\nl: rrf GPIO,W\nrrf 7,F\ndecfsz 8,F\ngoto l\n"
                        "movf 7,W\nmovwf GPIO\nsleep\n")
        self.assertEqual(checks(prog, "may be read"), [])
        self.assertTrue(prog.extra["checks"]["uninitialized_reads"][0]["rotation_only"])

    def test_possible_indirect_write_suppresses_the_report(self):
        prog = analyzed("movwf OSCCAL\nmovf GPIO,W\nandlw 1\naddlw 7\nmovwf FSR\nclrf INDF\nmovf 7,W\nmovwf GPIO\nsleep\n"
                        .replace("addlw 7", "iorlw 7"))
        self.assertEqual(checks(prog, "may be read"), [])

    def test_reset_cause_programs_mention_retained_ram(self):
        prog = analyzed("movwf OSCCAL\nbtfss STATUS,NOT_TO\nincf 7,F\nsleep\n")
        [finding] = checks(prog, "may be read")
        self.assertIn("retained across wake-up", finding.text)

    def test_write_only_ram(self):
        prog = analyzed("movwf OSCCAL\nmovlw 3\nmovwf 9\nsleep\n")
        [finding] = checks(prog, "never read")
        self.assertEqual(finding.addr, 2)
        self.assertIn("write-only", prog.variables[9].roles)
        prog = analyzed("movwf OSCCAL\nmovlw 3\nmovwf 9\nmovf GPIO,W\nandlw 1\niorlw 8\nmovwf FSR\n"
                        "movf INDF,W\nmovwf GPIO\nsleep\n")
        self.assertEqual(checks(prog, "never read"), [])

    def test_no_reported_uninitialized_read_means_ram_independent_waveforms(self):
        # When the main routine has a complete contract, no unresolved indirection and no
        # possible read-before-write, the pin waveform cannot depend on power-up RAM.
        checked = 0
        for source in sorted((HERE / "corpus").glob("*.asm")):
            image = assemble_file(source).image
            prog = Program.build(image)
            main_fn = [fn for fn in prog.functions.values() if fn.kind == "main"]
            if (not main_fn or not main_fn[0].contract["complete"] or prog.extra["checks"]["uninitialized_reads"]
                    or prog.extra["resources"]["ram"]["unknown_indirect_access"]):
                continue
            with self.subTest(source=source.name):
                runs = []
                for init in (0x00, 0xFF, 0x5A):
                    sim = Sim(image, ram_init=init)
                    sim.run(200_000)
                    runs.append((sim.pin_events, sim.resets))
                self.assertTrue(all(run == runs[0] for run in runs))
                checked += 1
        self.assertGreaterEqual(checked, 10)


class GpioAndPcl(unittest.TestCase):
    def test_back_to_back_gpio_read_modify_write(self):
        prog = analyzed("movwf OSCCAL\nclrf GPIO\nmovlw 0\ntris GPIO\nmovwf GPIO\nbsf GPIO,1\nbcf GPIO,2\nsleep\n")
        self.assertEqual(prog.extra["checks"]["gpio_rmw_after_write"], [5, 6])
        prog = analyzed("movwf OSCCAL\nmovlw 0\ntris GPIO\nmovwf GPIO\nnop\nbsf GPIO,1\nsleep\n")
        self.assertEqual(prog.extra["checks"]["gpio_rmw_after_write"], [])

    def test_dispatch_in_the_upper_half_of_a_page(self):
        prog = analyzed("movwf OSCCAL\nmovlw 1\ncall tbl\nsleep\norg 0x0F0\ntbl: goto t2\norg 0x150\nt2: addwf PCL,F\n"
                        "retlw 1\nretlw 2\n")
        [finding] = checks(prog, "upper half")
        self.assertEqual((finding.addr, finding.severity), (0x150, "warning"))
        # The interpreter agrees: the jump target is in 0x000..0x0FF.
        self.assertTrue(all(t < 0x100 for t in prog.facts[0x150].targets))

    def test_table_crossing_a_256_word_boundary(self):
        body = "movwf OSCCAL\nmovf GPIO,W\nandlw {}\ncall tbl\nmovwf 7\nsleep\norg 0x0FA\ntbl: addwf PCL,F\ndt 1,2,3,4,5,6,7,8\n"
        prog = analyzed(body.format(7))
        [finding] = checks(prog, "crosses 0x100")
        self.assertEqual((finding.addr, finding.severity), (0xFA, "warning"))
        hazard = prog.extra["checks"]["computed_jump_hazards"][0]
        self.assertEqual(hazard["first_wrapped_index"], 5)
        # Index 5 really reaches 0x000, not the RETLW at 0x100.
        sim = Sim(prog.img, record=False)
        sim.pc, sim._reset_movlw, sim.w = 0xFA, False, 5
        sim.step()
        self.assertEqual(sim.pc, 0x000)
        self.assertEqual(checks(analyzed(body.format(3)), "crosses 0x100"), [])


class Resources(unittest.TestCase):
    def test_usage_and_deepest_chain(self):
        prog = analyzed("movwf OSCCAL\ncall a\nmovwf 7\nsleep\na: call b\nretlw 0\nb: retlw 1\n")
        data = prog.extra["resources"]
        self.assertEqual(data["rom"]["programmed"], 7)
        self.assertEqual(data["ram"]["accessed"], [7])
        self.assertEqual(data["stack"]["chain_depth"], 2)
        self.assertEqual([prog.label(e) for e in data["stack"]["deepest_call_chain"]], ["start", "sub_004", "sub_006"])
        self.assertIn("deepest call chain 2/2 levels", "\n".join(prog.ann.get_header()))

    def test_overflowing_chain_matches_the_overflow_error(self):
        prog = Program.build(assemble_file(HERE / "corpus" / "flow_stack_overflow.asm").image)
        self.assertEqual(prog.extra["resources"]["stack"]["chain_depth"], 3)
        self.assertTrue(any("exceeds the 2-level hardware stack" in f.text for f in prog.findings))


class Writers(unittest.TestCase):
    def setUp(self):
        self.prog = Program.build(assemble_file(HERE / "corpus" / "proto_uart_tx.asm").image)

    def test_callgraph(self):
        text = callgraph.render(self.prog)
        self.assertTrue(text.startswith("digraph calls {") and text.rstrip().endswith("}"))
        for entry in self.prog.functions:
            self.assertIn(f"  f{entry} [", text)
        self.assertIn('label="2x"', text)

    def test_callgraph_marks_overflowing_calls(self):
        prog = Program.build(assemble_file(HERE / "corpus" / "flow_stack_overflow.asm").image)
        self.assertIn("stack overflow", callgraph.render(prog))

    def test_xref(self):
        text = xref.render(self.prog)
        for var in self.prog.variables.values():
            self.assertIn(var.name, text)
        self.assertIn("referenced from 0x042", text)
        self.assertIn("GPIO", text)

    def test_report_and_json_include_new_sections(self):
        text = report(self.prog)
        self.assertIn("Resources:", text)
        self.assertIn("Firmware checks:", text)
        data = json.loads(json_output(self.prog))
        self.assertIn("checks", data["analysis"])
        self.assertIn("resources", data["analysis"])

    def test_cli_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            hex_path = Path(tmp) / "p.hex"
            hex_path.write_text(assemble_file(HERE / "corpus" / "io_blink_nested.asm").to_hex("inhx32"))
            for fmt in ("callgraph", "xref"):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main([str(hex_path), "-f", fmt]), 0)
                self.assertTrue(out.getvalue())

    def test_analyzer_listing_includes_new_analyzers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["--list-analyzers"])
        self.assertIn("checks:", out.getvalue())
        self.assertIn("resources:", out.getvalue())


if __name__ == "__main__": unittest.main()
