"""MPASM language extensions: special mnemonics, variable updates, #v() and function-like #define."""

import shutil
import unittest

from picky.assembler import AssemblyError, assemble
from picky.device import get_device
from picky.loader import load_hex_text
from picky.program import Program
from picky.verify import assemble as gpasm, compare_images, verify_roundtrip


def words(source, device=None):
    return [w for _, w in sorted(assemble(source, device).image.words.items()) if _ < 0x400]


class SpecialMnemonics(unittest.TestCase):
    def test_status_flag_operations_and_branches(self):
        self.assertEqual(words("clrdc\nsetdc\nskpdc\nskpndc\n"), [0x423, 0x523, 0x723, 0x623])
        # BDC/BNDC are a skip and a GOTO; B is an unconditional GOTO.
        self.assertEqual(words("t: bdc t\nbndc t\nb t\n"), [0x623, 0xA00, 0x723, 0xA00, 0xA00])

    def test_conditional_adjustments_and_negation(self):
        self.assertEqual(words("addcf 7,F\nadddcf 7,W\nsubcf 7,F\nsubdcf 7,W\n"),
                         [0x603, 0x2A7, 0x623, 0x287, 0x603, 0x0E7, 0x623, 0x0C7])
        self.assertEqual(words("negf 7,F\nnegf 8,W\nnegf 9\n"), [0x267, 0x2A7, 0x268, 0x288, 0x269, 0x2A9])

    def test_negf_matches_twos_complement_in_the_simulator(self):
        from picky.sim import Sim
        image = assemble("negf 7,F\nsleep\n").image
        for value in (0, 1, 0x7F, 0x80, 0xFF):
            sim = Sim(image, record=False, ram_init=value)
            sim.pc, sim._reset_movlw = 0, False
            sim.step(); sim.step()
            self.assertEqual(sim.regs[7], (-value) & 0xFF)

    def test_long_calls_select_the_page_only_on_paged_devices(self):
        self.assertEqual(words("lcall t\nlgoto t\nt: retlw 0\n"), [0x902, 0xA02, 0x800])
        source = "org 0\nlcall far\nlgoto near\nnear: retlw 0\norg 0x200\nfar: retlw 1\n"
        self.assertEqual(words(source, "12c509a")[:5], [0x5A3, 0x900, 0x4A3, 0xA04, 0x800])

    def test_column_one_symbols_may_spell_pseudo_instructions(self):
        result = assemble("b equ 3\nbc set 4\nnegf equ 5\n movlw b+bc+negf\n")
        self.assertEqual(result.symbols["b"], 3)
        self.assertEqual(words("b equ 3\nbc set 4\nnegf equ 5\n movlw b+bc+negf\n"), [0xC0C])

    def test_disassembler_never_emits_pseudo_instruction_symbols(self):
        prog = Program.build(assemble("movlw 1\nmovwf 7\nmovwf 8\nsleep\n").image)
        prog.suggest_var_name(7, "negf", 100)
        prog.suggest_var_name(8, "lcall", 100)
        prog.finalize_names()
        self.assertNotIn(prog.variables[7].name.lower(), ("negf", "lcall"))
        self.assertNotIn(prog.variables[8].name.lower(), ("negf", "lcall"))
        self.assertTrue(verify_roundtrip(prog)[0])


class VariableUpdates(unittest.TestCase):
    def test_compound_assignment_and_increments(self):
        source = """j = 3
j++
j--
j *= 3
j <<= 1
j |= 1
j ^= 4
j -= 2
j /= 2
j += 1 + 1
j %= 7
j &= 6
j >>= 1
 movlw j
"""
        # ((((((3*3)<<1)|1)^4)-2)/2 + 2) % 7 = 4, & 6 = 4, >> 1 = 2
        self.assertEqual(words(source), [0xC02])

    def test_update_applies_to_the_whole_right_hand_side(self):
        self.assertEqual(words("k = .10\nk -= 2 + 3\n movlw k\n"), [0xC05])
        self.assertEqual(words("k = 3\nk *= 1 + 1\n movlw k\n"), [0xC06])

    def test_update_in_assembly_loop(self):
        source = "i = 0\n while i < 4\n retlw i\ni += 1\n endw\n"
        self.assertEqual(words(source), [0x800, 0x801, 0x802, 0x803])

    def test_updating_an_undefined_or_constant_symbol_fails(self):
        with self.assertRaises(AssemblyError):
            assemble("x += 1\n")
        with self.assertRaises(AssemblyError):
            assemble("c equ 1\nc += 1\n")


class ValueSubstitution(unittest.TestCase):
    def test_hash_v_builds_labels_and_operands(self):
        source = "i = 0\n while i < 3\nentry#v(i): retlw i\ni += 1\n endw\n goto entry#v(1+1)\n"
        result = assemble(source)
        self.assertEqual({k: v for k, v in result.symbols.items() if k.startswith("entry")},
                         {"entry0": 0, "entry1": 1, "entry2": 2})
        self.assertEqual(result.image.words[3], 0xA02)

    def test_hash_v_inside_quotes_is_literal_text(self):
        self.assertEqual(words('dt "#v(1)"\n'), [0x800 | ord(c) for c in "#v(1)"])

    def test_hash_v_inside_macros_and_errors(self):
        source = "make macro n\nitem#v(n): retlw n\n endm\n make 4\n make 2+3\n goto item5\n"
        self.assertEqual(words(source), [0x804, 0x805, 0xA01])
        with self.assertRaises(AssemblyError):
            assemble(" movlw #v(1\n")

    def test_expanded_source_with_new_features_reassembles(self):
        source = """#define DOUBLE(x) ((x)*2)
i = 0
 rept 2
cell#v(i): retlw DOUBLE(i)
i++
 endr
 lgoto cell1
 negf 7,W
"""
        result = assemble(source)
        again = assemble(result.expanded_text())
        self.assertEqual(again.image.words, result.image.words)


class FunctionDefines(unittest.TestCase):
    def test_parameters_nesting_and_zero_arguments(self):
        source = """#define ADD(a, b) ((a)+(b))
#define QUAD(x) ADD(ADD(x, x), ADD(x, x))
#define FIVE() 5
 movlw ADD(1, 2)
 movlw QUAD(3)
 movlw FIVE()
 movlw ADD((1, 2) + 0, 4)
"""
        with self.assertRaises(AssemblyError):
            assemble(source)   # "(1, 2)" is a parenthesized pair, not one argument expression
        self.assertEqual(words(source.rsplit("\n", 2)[0] + "\n"), [0xC03, 0xC0C, 0xC05])

    def test_name_without_parentheses_and_quoted_text_are_not_expanded(self):
        source = '#define G(x) x+1\nG equ 7\n movlw G\n movlw G(1)\n dt "G(1)"\n'
        self.assertEqual(words(source)[:2], [0xC07, 0xC02])
        self.assertEqual(words(source)[2:], [0x800 | ord(c) for c in "G(1)"])

    def test_undefine_and_defined(self):
        # (F itself is the built-in destination symbol, so these tests use other names.)
        source = "#define G(x) x\n ifdef G\n movlw 1\n endif\n#undefine G\n ifndef G\n movlw 2\n endif\n"
        self.assertEqual(words(source), [0xC01, 0xC02])
        self.assertEqual(words("#define G(x) x\n if defined(G)\n movlw 3\n endif\n"), [0xC03])

    def test_argument_and_parameter_errors(self):
        for source in ("#define F(a,a) a\n", "#define F(1) 1\n", "#define F(a) a\n movlw F(1,2)\n",
                       "#define F(a) a\n movlw F(1\n", "#define F(a) F(a)\n movlw F(1)\n"):
            with self.subTest(source=source), self.assertRaises(AssemblyError):
                assemble(source)

    def test_object_define_replaced_by_function_define(self):
        self.assertEqual(words("#define G 9\n#define G(x) x\n movlw G(4)\n"), [0xC04])


@unittest.skipUnless(shutil.which("gpasm"), "gpasm is not installed")
class AgainstGpasm(unittest.TestCase):
    def check(self, body, device="12c508a"):
        source = f"list p={device}\n#include <p{device}.inc>\n{body}\nend\n"
        text, message = gpasm(source, device)
        self.assertIsNotNone(text, message)
        self.assertEqual(compare_images(load_hex_text(text, get_device(device)), assemble(source).image), [])

    def test_special_mnemonics(self):
        self.check("t: addcf 7,F\n adddcf 7,W\n subcf 7,F\n subdcf 7,W\n negf 7,F\n negf 8,W\n b t\n"
                   " bdc t\n bndc t\n clrdc\n setdc\n skpdc\n skpndc\n lcall t\n lgoto t\n")

    def test_long_branches_on_a_paged_device(self):
        self.check("org 0\n lcall far\n lgoto far\n lcall near\nnear: retlw 0\n org 0x200\nfar: lgoto near\n",
                   "12c509a")

    def test_variable_updates_hash_v_and_function_defines(self):
        self.check("""#define ADD(a,b) ((a)+(b))
#define SQ(x) ((x)*(x))
i set 0
 while i < 4
lab#v(i) movlw ADD(i, 1)
i += 1
 endw
j = 3
j++
j--
j *= 3
j <<= 1
j |= 1
j ^= 4
j -= 2
j /= 2
j %= 5
j &= 7
j >>= 1
 movlw j
 movlw SQ(3)
 goto lab#v(2)
""")


if __name__ == "__main__": unittest.main()
