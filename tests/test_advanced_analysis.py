"""Analysis evidence checked against concrete execution and adversarial near misses."""

import json
from pathlib import Path
import unittest

from picky.assembler import assemble, assemble_file
from picky.device import DEFAULT_DEVICE as DEV, get_device
from picky.program import Program
from picky.sim import Sim
from picky.output.asm import render
from picky.output.report import render as report
from picky.output.json import render as json_output
from picky.verify import verify_roundtrip

HERE = Path(__file__).parent


def analyzed(source, config=True):
    prefix = "__config 0xFEA\n" if config else ""
    image = assemble(prefix + source).image
    return Program.build(image)


def routine(source):
    return analyzed("goto main\nleaf:\n" + source + "\nmain: call leaf\nsleep\n")


class Structure(unittest.TestCase):
    def test_backward_shared_tail_is_not_a_loop(self):
        p = analyzed("goto main\nworker: movlw .1\nretlw 0\nshim: goto worker\nmain: call shim\ncall worker\nsleep\n")
        self.assertEqual(p.extra["structure"]["natural_loops"], [])
        self.assertTrue(p.extra["structure"]["shared_tails"])
        self.assertFalse(next(loop for loop in p.loops if loop["tail"] == 3)["natural"])

    def test_three_level_loop_nesting_and_counter_bounds(self):
        p = Program.build(assemble_file(HERE / "corpus" / "io_blink_nested.asm").image)
        loops = {r["head"]: r for r in p.extra["structure"]["natural_loops"]}
        self.assertEqual(loops[0x1D]["parent"], 0x1B)
        self.assertEqual(loops[0x1D]["depth"], 3)
        self.assertEqual(loops[0x19]["counter_bound"]["max_counted_iterations"], 4)
        self.assertEqual(loops[0x1D]["counter_bound"]["max_counted_iterations"], 207)

    def test_comparison_polarity_exhaustively_matches_simulator(self):
        for producer, bit, test, operator in [("subwf", "C", "btfsc", "ge"),
                                               ("subwf", "C", "btfss", "lt"),
                                               ("xorwf", "Z", "btfsc", "eq"),
                                               ("xorwf", "Z", "btfss", "ne")]:
            with self.subTest(producer=producer, test=test):
                p = analyzed(f"movlw .42\n{producer} 7,W\n{test} STATUS,{bit}\ngoto taken\nsleep\ntaken: sleep\n")
                item = next(c for c in p.extra["structure"]["conditions"] if c["test"] == 2)
                self.assertEqual(item["operator"], operator)
                self.assertEqual(item["comparison_register"], 7)
                for value in range(256):
                    sim = Sim(p.img, record=False, ram_init=value)
                    sim.pc, sim._reset_movlw = 0, False
                    sim.step(); sim.step(); sim.step()
                    expected = {"ge": value >= 42, "lt": value < 42,
                                "eq": value == 42, "ne": value != 42}[operator]
                    self.assertEqual(sim.pc == item["branch"], expected, (operator, value))

    def test_external_entry_invalidates_a_comparison(self):
        p = analyzed("btfsc GPIO,0\ngoto test\nmovlw .42\nsubwf 7,W\ntest: btfsc STATUS,C\ngoto target\nsleep\ntarget: sleep\n")
        item = next(c for c in p.extra["structure"]["conditions"] if c["test"] == 4)
        self.assertNotIn("operator", item)

    def test_explicit_entry_cannot_inherit_flags_from_its_predecessor(self):
        image = assemble("__config 0xFEA\nmovlw .42\nsubwf 7,W\nbtfsc STATUS,C\ngoto target\nsleep\ntarget: sleep\n").image
        p = Program.build(image, extra_entries=[2])
        item = next(c for c in p.extra["structure"]["conditions"] if c["test"] == 2)
        self.assertNotIn("operator", item)

    def test_explicit_loop_entry_cannot_inherit_the_initial_counter(self):
        image = assemble("movlw .5\nmovwf 7\nloop: decfsz 7,F\ngoto loop\nsleep\n").image
        p = Program.build(image, extra_entries=[2])
        loop = next(r for r in p.extra["structure"]["natural_loops"] if r["head"] == 2)
        self.assertNotIn("counter_bound", loop)

    def test_call_before_loop_must_not_supply_its_old_counter_value(self):
        p = analyzed("goto main\nleaf: movlw .5\nmovwf 7\nretlw 0\nmain: movlw .2\nmovwf 7\ncall leaf\nloop: decfsz 7,F\ngoto loop\nsleep\n")
        loop = next(r for r in p.extra["structure"]["natural_loops"] if r["head"] == 7)
        self.assertNotIn("counter_bound", loop)


class Contracts(unittest.TestCase):
    def test_callee_assignments_satisfy_the_callers_ram_inputs(self):
        p = analyzed("goto main\nleaf: movwf 7\nretlw 0\nwrapper: call leaf\nmovf 7,W\nretlw 0\nmain: movlw .9\ncall wrapper\nsleep\n")
        contract = p.functions[3].contract
        self.assertTrue(contract["complete"])
        self.assertIn("W", contract["entry_inputs"]["registers"])
        self.assertNotIn(7, contract["entry_inputs"]["ram"])
        self.assertEqual(contract["may_write"]["ram"][7], list(range(8)))

    def test_conditional_callee_assignment_is_not_a_definite_output(self):
        p = analyzed("goto main\nleaf: btfsc GPIO,0\nclrf 7\nretlw 0\nwrapper: call leaf\nmovf 7,W\nretlw 0\nmain: call wrapper\nsleep\n")
        self.assertNotIn(7, p.functions[1].contract["definite_writes_on_recovered_returns"]["ram"])
        self.assertIn(7, p.functions[4].contract["entry_inputs"]["ram"])

    def test_bit_assignments_do_not_initialize_other_bits(self):
        p = routine("bsf 7,0\nbtfsc 7,1\nnop\nretlw 0")
        contract = p.functions[1].contract
        self.assertEqual(contract["entry_inputs"]["ram"][7], [1])
        self.assertEqual(contract["may_write"]["ram"][7], [0])

    def test_local_carry_clear_eliminates_a_carry_input(self):
        p = routine("bcf STATUS,C\nrlf 7,F\nretlw 0")
        contract = p.functions[1].contract
        self.assertNotIn("C", contract["entry_inputs"]["registers"])
        self.assertIn("C", contract["may_write"]["registers"])
        self.assertNotIn("Z", contract["may_write"]["registers"])

    def test_gpio_read_modify_write_reads_pins_and_writes_the_full_latch(self):
        p = routine("bsf GPIO,0\nretlw 0")
        contract = p.functions[1].contract
        self.assertEqual(contract["entry_inputs"]["pins"], list(range(6)))
        self.assertEqual(contract["gpio_write_mask"], 63)

    def test_unresolved_jump_never_claims_definite_assignments(self):
        p = analyzed("call leaf\nsleep\nleaf: movwf PCL\n")
        contract = p.functions[2].contract
        self.assertFalse(contract["complete"])
        self.assertEqual(contract["definite_writes_on_recovered_returns"]["ram"], {})
        self.assertEqual(contract["gpio_write_mask"], 63)

    def test_unknown_indirection_propagates_to_the_caller(self):
        p = analyzed("goto main\nleaf: movf INDF,W\nretlw 0\nwrapper: call leaf\nretlw 0\nmain: call wrapper\nsleep\n")
        self.assertTrue(p.functions[1].contract["unknown_indirect"])
        self.assertTrue(p.functions[3].contract["unknown_indirect"])


class Hardware(unittest.TestCase):
    def test_timer_and_input_only_pin_override_tris(self):
        p = analyzed("movlw 0\ntris GPIO\nsleep\n")
        modes = p.extra["hardware"]["configurations"][0]["pin_modes"]
        self.assertEqual(modes[2], ["t0cki"])
        self.assertEqual(modes[3], ["input_only"])

    def test_oscillator_and_mclr_override_tris(self):
        p = analyzed("__config 0xFF9\nmovlw 0xDF\noption\nmovlw 0\ntris GPIO\nsleep\n", config=False)
        modes = p.extra["hardware"]["configurations"][-1]["pin_modes"]
        self.assertEqual(modes[3], ["mclr"])
        self.assertEqual(modes[4], ["oscillator"])
        self.assertEqual(modes[5], ["oscillator"])

    def test_unknown_config_does_not_prove_oscillator_pins_are_outputs(self):
        p = analyzed("movlw 0xDF\noption\nmovlw 0\ntris GPIO\nsleep\n", config=False)
        outputs = p.extra["hardware"]["configurations"][-1]["definite_outputs"]
        self.assertEqual(outputs, [0, 1, 2])

    def test_output_interval_matches_simulator_pin_events(self):
        p = analyzed("movlw 0xDF\noption\nclrf GPIO\nmovlw 0x3B\ntris GPIO\nbsf GPIO,2\ngoto $+1\nbcf GPIO,2\nsleep\n")
        interval = p.extra["hardware"]["output_intervals"][0]
        self.assertEqual(interval["cycles"], 3)
        self.assertTrue(interval["leading_edge_proven"])
        sim = Sim(p.img)
        sim.run(100)
        events = [(cycle, level) for cycle, pin, level in sim.pin_events if pin == 2 and level is not None]
        high = next(c for c, level in events if level == 1)
        low = next(c for c, level in events if level == 0 and c > high)
        self.assertEqual(low - high, interval["cycles"])

    def test_unproven_initial_edge_is_only_a_minimum_level_duration(self):
        p = analyzed("movlw 0xDF\noption\nmovlw 0x3B\ntris GPIO\nbsf GPIO,2\ngoto $+1\nbcf GPIO,2\nsleep\n")
        interval = p.extra["hardware"]["output_intervals"][0]
        self.assertFalse(interval["leading_edge_proven"])
        self.assertIn("at least 3 cycles", " ".join(p.ann.get_before(interval["start"])))

    def test_input_pin_has_no_driven_output_interval(self):
        p = analyzed("bsf GPIO,2\nnop\nbcf GPIO,2\nsleep\n")
        self.assertEqual(p.extra["hardware"]["output_intervals"], [])

    def test_sleep_does_not_invent_enabled_wake_sources(self):
        p = analyzed("sleep\n")
        self.assertEqual(p.extra["hardware"]["sleep"][0]["sources"], [])

    def test_tris_zero_disables_pin_change_wake_even_on_gp3(self):
        p = analyzed("movlw 0x7F\noption\nmovlw 0\ntris GPIO\nsleep\n")
        self.assertEqual(p.extra["hardware"]["sleep"][0]["sources"], [])

    def test_unknown_tris_does_not_prove_pin_change_wake_is_enabled(self):
        p = analyzed("movf GPIO,W\ntris GPIO\nmovlw 0x7F\noption\nsleep\n")
        source = p.extra["hardware"]["sleep"][0]["sources"][0]
        self.assertEqual(source["pins"], [0, 1, 3])
        self.assertEqual(source["definite_pins"], [])
        self.assertFalse(source["definite_configuration"])

    def test_padded_pulse_in_the_delay_corpus(self):
        p = Program.build(assemble_file(HERE / "corpus" / "io_delay_ms.asm").image)
        row = next(r for r in p.extra["hardware"]["output_intervals"] if r["pin"] == 2)
        self.assertEqual(row["cycles"], 11)


class Idioms(unittest.TestCase):
    def test_increment16_and_wrong_skip_near_miss(self):
        good = routine("incf 7,F\nbtfsc STATUS,Z\nincf 8,F\nretlw 0")
        bad = routine("incf 7,F\nbtfss STATUS,Z\nincf 8,F\nretlw 0")
        self.assertIn("increment16", {p["kind"] for p in good.extra["patterns"]["arithmetic"]})
        self.assertNotIn("increment16", {p["kind"] for p in bad.extra["patterns"]["arithmetic"]})

    def test_math_library_add_and_subtract_are_recognized(self):
        p = Program.build(assemble_file(HERE / "corpus" / "proto_math16.asm").image)
        by_kind = {r["kind"]: r for r in p.extra["patterns"]["arithmetic"]}
        self.assertEqual((by_kind["add16"]["low"], by_kind["add16"]["high"]), (7, 8))
        self.assertEqual(by_kind["subtract16"]["address"], 0xD)

    def test_multi_byte_arithmetic_matches_integer_results_at_carry_boundaries(self):
        image = assemble_file(HERE / "corpus" / "proto_math16.asm").image
        p = Program.build(image)
        items = {r["kind"]: r for r in p.extra["patterns"]["arithmetic"]}
        boundaries = (0, 1, 0xFF, 0x100, 0x101, 0x7FFF, 0x8000, 0xFF00, 0xFFFE, 0xFFFF)
        sim = Sim(image, record=False)
        for kind in ("add16", "subtract16"):
            item = items[kind]
            for left in boundaries:
                for right in boundaries:
                    regs = {item["low"]: left & 255, item["high"]: left >> 8,
                            item["source_low"]: right & 255, item["source_high"]: right >> 8}
                    result = sim.call(item["address"], regs=regs, max_cycles=100)
                    self.assertTrue(result.returned)
                    actual = sim.regs[item["low"]] | sim.regs[item["high"]] << 8
                    expected = left + right if kind == "add16" else left - right
                    self.assertEqual(actual, expected & 65535, (kind, left, right))

    def test_zero_fill_shifts_ignore_the_entry_carry(self):
        for mnemonic, kind in (("rlf", "shift16_left"), ("rrf", "shift16_right")):
            first, second = (7, 8) if mnemonic == "rlf" else (8, 7)
            p = routine(f"bcf STATUS,C\n{mnemonic} {first},F\n{mnemonic} {second},F\nretlw 0")
            item = next(r for r in p.extra["patterns"]["arithmetic"] if r["kind"] == kind)
            for value in (0, 1, 0xFF, 0x100, 0x8000, 0xFFFF):
                for carry in (0, 1):
                    sim = Sim(p.img, record=False)
                    result = sim.call(item["address"], regs={7: value & 255, 8: value >> 8}, status=carry)
                    self.assertTrue(result.returned)
                    expected = value << 1 if mnemonic == "rlf" else value >> 1
                    self.assertEqual(sim.regs[7] | sim.regs[8] << 8, expected & 65535)

    def test_lfsr_recurrence_matches_concrete_execution(self):
        image = assemble_file(HERE / "corpus" / "proto_spi_595.asm").image
        p = Program.build(image)
        item = next(r for r in p.extra["patterns"]["arithmetic"] if r["kind"] == "galois_lfsr16")
        self.assertEqual(item["feedback_mask"], 0xB400)
        self.assertEqual(item["nonzero_seed1_period"], 65535)
        for seed in (0, 1, 0xACE1, 0xFFFF):
            sim, value = Sim(image, record=False), seed
            for _ in range(50):
                expected = (value >> 1) ^ (0xB400 if value & 1 else 0)
                result = sim.call(item["address"], regs={item["low"]: value & 255, item["high"]: value >> 8}, max_cycles=100)
                self.assertTrue(result.returned)
                value = (sim.regs[item["high"]] << 8) | sim.regs[item["low"]]
                self.assertEqual(value, expected)

    def test_pin_sample_is_not_claimed_to_be_a_specific_protocol(self):
        p = Program.build(assemble_file(HERE / "corpus" / "proto_uart_rx_echo.asm").image)
        item = p.extra["patterns"]["serial_samples"][0]
        self.assertEqual((item["pin"], item["register"], item["insert_bit"]), (3, 8, 7))
        self.assertNotIn("protocol", item)

    def test_banked_sample_uses_its_physical_ram_address(self):
        device = get_device("PIC12C509A")
        source = "movlw 0x20\nmovwf FSR\nbcf STATUS,C\nbtfsc GPIO,0\nbsf STATUS,C\nrrf 0x10,F\nsleep\n"
        p = Program.build(assemble(source, device=device).image)
        self.assertEqual(p.extra["patterns"]["serial_samples"][0]["register"], 0x30)

    def test_ambiguous_banked_sample_is_not_named_as_a_single_register(self):
        device = get_device("PIC12C509A")
        source = "movf GPIO,W\nmovwf FSR\nbcf STATUS,C\nbtfsc GPIO,0\nbsf STATUS,C\nrrf 0x10,F\nsleep\n"
        p = Program.build(assemble(source, device=device).image)
        self.assertEqual(p.extra["patterns"]["serial_samples"], [])

    def test_ambiguous_banked_clear_does_not_prove_a_sticky_latch(self):
        device = get_device("PIC12C509A")
        source = "movlw 0\nmovwf FSR\nmovlw 0xFF\nmovwf 0x10\nmovf GPIO,W\nmovwf FSR\nbtfss GPIO,4\nclrf 0x10\nsleep\n"
        p = Program.build(assemble(source, device=device).image)
        self.assertEqual(p.extra["patterns"]["input_latches"], [])

    def test_non_latch_write_prevents_sticky_latch_classification(self):
        p = analyzed("movlw 0xff\nmovwf 7\nbtfss GPIO,4\nclrf 7\nmovlw .5\nmovwf 7\nsleep\n")
        self.assertEqual(p.extra["patterns"]["input_latches"], [])


class SyntheticSampling(unittest.TestCase):
    """Public sampling coverage uses an independently authored tiny program."""

    @classmethod
    def setUpClass(cls):
        cls.p = analyzed("""goto main
sample: movwf 7
loop: btfss GPIO,1
clrf 9
decfsz 7,F
goto loop
retlw 0
main: movlw 0xFF
movwf 9
movlw .3
call sample
sleep
""")

    def test_balanced_sample_timing_under_changing_inputs(self):
        cycles = self.p.functions[1].cycles
        self.assertEqual((cycles["per_count"], cycles["constant"]), (5, 2))
        for count in (1, 7, 0):
            for inputs in (0x3F, 0, lambda c: 0x3F if c % 7 < 3 else 0):
                sim = Sim(self.p.img, inputs=inputs, record=False)
                result = sim.call(1, w=count, regs={9: 255})
                self.assertTrue(result.returned)
                self.assertEqual(result.cycles, 5 * (count or 256) + 2)

    def test_sticky_input_latch_has_conditional_writes(self):
        latch = self.p.extra["patterns"]["input_latches"][0]
        self.assertEqual((latch["register"], latch["pins"], latch["active_value"]), (9, [1], 0))
        contract = self.p.functions[1].contract
        self.assertEqual(contract["entry_inputs"]["pins"], [1])
        self.assertNotIn(9, contract["definite_writes_on_recovered_returns"]["ram"])
        for inputs, expected in ((0x3F, 255), (0, 0)):
            sim = Sim(self.p.img, inputs=inputs, record=False)
            sim.call(1, w=3, regs={9: 255})
            self.assertEqual(sim.regs[9], expected)

    def test_annotations_exports_and_reassembly(self):
        self.assertEqual(self.p.analyzer_errors, [])
        self.assertFalse(any(f.severity == "error" for f in self.p.findings))
        self.assertTrue(verify_roundtrip(self.p)[0])
        database = json.loads(json_output(self.p))
        self.assertTrue(database["functions"]["1"]["contract"]["complete"])
        self.assertIn("Sticky input latch", report(self.p))
        self.assertIn("5*N + 2", render(self.p))


if __name__ == "__main__": unittest.main()
