"""Soundness of the abstract interpreter, checked against the concrete simulator.

Every concrete state the simulator reaches must be contained in the abstract
state PICky computed for that address (W, RAM, FSR, flags, OPTION, TRIS, GPIO
latch), and every executed address must have been classified as code.
Runs on the corpus and on random programs.
"""

from __future__ import annotations

import glob
import os
import random
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from picky import values as V  # noqa: E402
from picky.device import get_device  # noqa: E402
from picky.isa import decode  # noqa: E402
from picky.loader import load_hex, load_words  # noqa: E402
from picky.program import Program  # noqa: E402
from picky.sim import C, DC, PA0, Z, Sim, SimHalt, OP_CALL, OP_RETLW  # noqa: E402

DEV = get_device("PIC12C508A")


class Violation(Exception):
    pass


def check_program(testcase, img, seeds=(1, 2), cycles=150_000, input_patterns=None):
    # Production discovery intentionally stops at absent input words. Supply
    # erased words here so that random jumps and wraparound can be checked too.
    full_image = replace(img, words={a: img.words.get(a, 0xFFF) for a in range(img.device.rom_words)})
    prog = Program.build(full_image, run_analyzers=False)
    states = prog.states
    code = prog.code
    if input_patterns is None:
        input_patterns = [0x3F, 0x00, lambda c: 0x3F if (c // 3000) % 2 else 0x00,
                          lambda c: (c * 2654435761 >> 13) & 0x3F]
    problems: list[str] = []
    stack_defined = [False, False]

    def hook(sim, pc):
        if len(problems) > 5:
            return
        if pc == prog.dev.reset_vector and sim._reset_movlw:
            return
        op = sim.prog[pc][0]
        if op == OP_CALL:
            stack_defined[:] = [True, stack_defined[0]]
        elif op == OP_RETLW:
            if not stack_defined[0]:
                # The simulator picks zero for an uninitialized stack slot;
                # silicon does not promise that address, so discovery stops.
                raise SimHalt("undefined hardware return address")
            stack_defined[:] = [stack_defined[1], stack_defined[1]]
        if pc not in code:
            problems.append(f"executed 0x{pc:03X} which the analysis did not mark as code")
            return
        st = states.get(pc)
        if st is None:
            problems.append(f"no abstract state at 0x{pc:03X}")
            return

        def chk(name, conc, absval):
            if not (absval >> conc) & 1:
                problems.append(f"0x{pc:03X}: {name} = 0x{conc:02X} not in {V.describe(absval)}")

        chk("W", sim.w, st.w)
        for a in DEV.gpr_addresses():
            chk(f"r{a:02X}", sim.regs[a], st.r[a])
        chk("FSR", sim.fsr, st.r[4])
        chk("GPIO latch", sim.latch, st.r[6])
        chk("OPTION", sim.option, st.option)
        chk("TRIS", sim.tris, st.tris)
        for nm, bit in (("c", C), ("dc", DC), ("z", Z), ("pa0", PA0)):
            fv = getattr(st, nm)
            want = V.F1 if sim.status & bit else V.F0
            if not fv & want:
                problems.append(f"0x{pc:03X}: flag {nm} = {int(bool(sim.status & bit))} not possible per analysis")
        fx = prog.facts.get(pc)
        if fx and fx.notes & {"heuristic-table", "unresolved-computed-jump"}:
            raise SimHalt("computed target is outside the analysis proof")

    for seed in seeds:
        for inputs in input_patterns:
            stack_defined[:] = [False, False]
            sim = Sim(img, inputs=inputs, ram_init="random", seed=seed, record=False)
            sim.on_step = hook
            sim.run(cycles, stop_on_sleep_forever=True)
            if problems:
                testcase.fail(f"{img.source}: seed {seed}: " + "; ".join(problems[:6]))


def corpus_images():
    tmp = tempfile.mkdtemp(prefix="picky_snd_")
    for path in sorted(glob.glob(os.path.join(HERE, "corpus", "*.asm"))):
        name = os.path.splitext(os.path.basename(path))[0]
        out = os.path.join(tmp, name + ".hex")
        r = subprocess.run(["gpasm", "-o", out, os.path.basename(path)], cwd=os.path.dirname(path),
                           capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(out):
            img = load_hex(out, DEV)
            img.source = name
            yield name, img


# random programs: weighted towards realistic instruction mixes but including PCL/STATUS/INDF/FSR games
def random_program(rng: random.Random, size: int) -> dict[int, int]:
    words = {}
    for a in range(size):
        r = rng.random()
        if r < 0.10:
            w = 0xA00 | rng.randrange(size)                       # goto in range
        elif r < 0.16:
            w = 0x900 | rng.randrange(min(size, 256))              # call
        elif r < 0.22:
            w = 0x800 | rng.randrange(256)                         # retlw
        elif r < 0.30:
            w = 0xC00 | rng.randrange(256)                         # movlw
        elif r < 0.33:
            w = rng.choice([0x002, 0x006, 0x004, 0x000, 0x040])   # option/tris/clrwdt/nop/clrw
        elif r < 0.36:
            w = rng.choice([0x1E2, 0x022, 0x2A2, 0x0E2, 0x5E2, 0x462, 0x202])  # PCL games (addwf, movwf, incf...)
        else:
            while True:
                w = rng.randrange(0x020, 0x800)
                f = w & 0x1F
                if decode(w).valid and (f >= 7 or rng.random() < 0.35):
                    break
        words[a] = w
    return words


class Soundness(unittest.TestCase):
    def test_corpus(self):
        n = 0
        for name, img in corpus_images():
            with self.subTest(program=name):
                check_program(self, img)
                n += 1
        self.assertGreater(n, 0)

    def test_random_programs(self):
        rng = random.Random(12345)
        for i in range(int(os.environ.get("PICKY_FUZZ", "60"))):
            size = rng.choice([16, 32, 64, 128])
            words = random_program(rng, size)
            img = load_words(words, DEV, config=0xFEA, source=f"random#{i}")
            with self.subTest(program=i):
                check_program(self, img, seeds=(i,), cycles=20_000,
                              input_patterns=[0x3F, lambda c: (c * 7919 >> 5) & 0x3F])


if __name__ == "__main__":
    unittest.main()
