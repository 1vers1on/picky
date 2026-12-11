"""Synthetic regressions for stack diagnostics, counter bounds and branch polarity."""

import unittest

from picky import values as V
from picky.device import DEFAULT_DEVICE as DEV
from picky.isa import encode
from picky.loader import load_words
from picky.program import Program
from picky.sim import Sim


def program(words):
    return Program.build(load_words(words, DEV), run_analyzers=False)


class StackDiagnostics(unittest.TestCase):
    def test_sequential_calls_after_two_deep_return_are_legal(self):
        p = program({0: 0x904, 1: 0xA00, 4: 0x908, 5: 0x908, 6: 0x800, 8: 0x800})
        self.assertFalse(any(f.stack_overflow for f in p.facts.values()))
        self.assertFalse(any(f.severity == "error" for f in p.findings))
        self.assertEqual(p.facts[8].live_depths, {2})

    def test_real_third_nested_call_is_still_an_error(self):
        p = program({0: 0x904, 1: 3, 4: 0x908, 5: 0x800, 8: 0x90C, 9: 0x800, 12: 0x800})
        self.assertEqual({a for a, f in p.facts.items() if f.stack_overflow}, {8})
        self.assertEqual(p.facts[8].stack_overflow, {1})
        self.assertIn((5, 5, "ret"), p.edges)
        self.assertNotIn((0, 1, "callret"), p.all_edges)
        self.assertNotIn(1, p.code)

    def test_stale_bottom_is_copied_but_not_a_live_call(self):
        p = program({0: 0x904, 1: 3, 4: 0x908, 5: 0x800, 8: 0x800})
        self.assertIn((5, 1, "ret"), p.edges)
        states = [s for (a, _stack, _live), s in p.engine.states.items() if a == 1]
        self.assertTrue(states)
        self.assertTrue(all(s.stack == (1, 1) and s.live == 0 for s in states))


class CounterRelations(unittest.TestCase):
    def test_countdown_bounds_index_across_an_outer_loop(self):
        # Two counters evolve together: index++ and remaining--. Independent
        # value sets lose this invariant and spuriously jump beyond the table.
        words = {0: 0x067, 1: 0xC04, 2: 0x028, 3: 0x207, 4: 0x910,
                 5: 0x2A7, 6: 0x2E8, 7: 0xA03, 8: 3,
                 16: 0x1E2, 17: 0x811, 18: 0x822, 19: 0x833, 20: 0x844}
        p = program(words)
        self.assertEqual(p.tables[16].targets, [17, 18, 19, 20])
        self.assertEqual(p.tables[16].method, "dataflow")
        self.assertEqual(V.values(p.w_at(16)), [0, 1, 2, 3])
        self.assertEqual(p.engine.relation_pairs, {(7, 8)})

    def test_unrelated_counter_write_drops_the_relation(self):
        words = {0: 0x067, 1: 0xC04, 2: 0x028, 3: 0x207, 4: 0x910,
                 5: 0x2A7, 6: 0x2E8, 7: 0xA03, 8: 3,
                 16: 0xC09, 17: 0x027, 18: 0x800}
        p = program(words)
        self.assertIn(8, p.code)
        self.assertTrue(any(s.r[7] & V.const(9) for (a, _, _), s in p.engine.states.items() if a == 18))


class RoutineClassification(unittest.TestCase):
    def test_delay_wrapper_is_not_classified_as_ram_initialization(self):
        words = {0: 0x904, 1: 3, 4: 0x908, 5: 0x800,
                 8: 0xC02, 9: 0x027, 10: 0x2E7, 11: 0xA0A, 12: 0x800}
        p = Program.build(load_words(words, DEV))
        self.assertTrue(p.functions[4].cycles["exact"])
        self.assertNotEqual(p.functions[4].role, "RAM initialization")


class PollingLoops(unittest.TestCase):
    def test_polling_comment_matches_skip_and_concrete_exit(self):
        for mnemonic, exit_level in (("btfsc", 0), ("btfss", 1)):
            with self.subTest(mnemonic=mnemonic):
                image = load_words({0: encode(mnemonic, f=6, b=0), 1: encode("goto", k=0),
                                    2: encode("sleep")}, DEV, config=0xFEA)
                p = Program.build(image)
                self.assertEqual(p.labels[0], f"wait_GPIO_GP0_{exit_level}")
                self.assertIn(f"Polling loop: wait until GPIO.GP0 == {exit_level}.", p.ann.get_before(0))
                sim = Sim(image, inputs=1 - exit_level, record=False)
                sim.pc = 0
                sim.step()
                self.assertEqual(sim.pc, 1)
                sim.step()
                self.assertEqual(sim.pc, 0)
                sim.inputs = exit_level
                sim.step()
                self.assertEqual(sim.pc, 2)


if __name__ == "__main__":
    unittest.main()
