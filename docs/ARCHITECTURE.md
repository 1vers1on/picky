# PICky architecture (for contributors / analyzer authors)

PICky is a pure-Python (3.10+, tested on 3.14, stdlib only) analysing disassembler for 12-bit
baseline PICs, primarily the **PIC12C508A**. Run: `python3 -m picky file.hex [--verify]`.

It also includes an absolute assembler: `python3 -m picky asm source.asm -o output.hex`.
The [assembler guide](ASSEMBLER.md) documents its supported language and CLI.

## Assembler pipeline

`assembler.core.assemble()` / `assemble_file()` return an `AssemblyResult` whose
`image` is the existing loader Image type. Each pass has independent macro,
definition, symbol, memory and expansion state. Layout/symbol/memory signatures
must stabilize before a final strict validation pass returns a result. Pending
symbols propagate through expressions and layout; unresolved/circular dependencies
and phase changes are errors. Emission rejects overlaps and out-of-device addresses.

`assembler.expr` uses a lexer/precedence parser and bounded integer evaluation,
with no Python eval. `assembler.model` stores source locations, macro/include
traces, diagnostics and listing rows, and writes INHX8M, INHX32, INHX16 and ROM
binary dumps. The CLI prepares output files before replacing their destinations.

`verify_roundtrip()` now defaults to the built-in assembler. Its `assembler`
keyword accepts `builtin`, `gpasm` or `both`; the disassembler exposes this through
`--verify-engine`. The existing `verify.assemble()` helper still runs gpasm for
independent corpus checks, with optional include paths, definitions, radix and
case mode. Device header constants are supplied by the built-in profiles during
native assembly, so regular use has no dependency on gputils files.

## Pipeline

```
loader.load()            -> Image        (words, config, idlocs)          picky/loader.py
Program.build(image)     -> Program      (the analysis database)          picky/program.py
  _discover()            Engine: abstract interpretation + code discovery picky/absint.py
  _detect_data()         candidate raw ASCII in unreached words
  _speculate()           explore unreached words (dead code vs data)
  _build_cfg/_functions/_tables/_blocks/_loops/_variables/_core_findings
  _default_names()
  analyzers.run_all()    every module in picky/analyzers/ (ORDER, run(prog))
  finalize_names()       unique, assembler-safe labels/variable names
output.asm.render(prog)  -> gpasm source that re-assembles bit-identically  picky/output/asm.py
```

## Key facts about the abstract interpreter (absint.py)

* Program points are keyed by `(address, hardware stack, live slots)`; the stack holds 2
  concrete return addresses (or UNK = -1). CALL pushes and RETLW copies the lower slot
  into both slots as on silicon. A separate two-bit `State.live` mask records outstanding
  CALLs: a stale copied address is not an occupied call frame. Only overwriting a live
  lower slot diagnoses nesting overflow. Known stale return addresses remain executable.
  `Facts.live_depths` records observed outstanding-call depths.
* Values are **sets of 8-bit values** encoded as 256-bit ints (see values.py: `V.single(m)`,
  `V.values(m)`, `V.describe(m)`, `V.TOP`). Flags are 2-bit masks (`V.F0`, `V.F1`, `V.FT`).
* `State.rels` preserves selected modular sum equalities between RAM counters. Concrete
  assignments establish them; increment/decrement update them; unknown writes drop them;
  joins retain common equalities only. Reducing value sets with `index + remaining = N`
  keeps counted lookup indices bounded without assuming a table's extent.
* `State` fields: `w`, `r[0..31]` (GPRs, FSR at r[4] (5 bits), OSCCAL r[5], GPIO output latch r[6]),
  `c dc z pd to pa0 gpwuf` flags, `option`, `tris`, `stack`, `prov` (flag provenance).
* Skips are pruned when the condition is known, and refine the tested register on each path.
* Writes to PCL are computed jumps; targets come from the value set of the result
  (masking with ANDLW, bounds checks via SUBWF/BTFSC C are understood). Unknown index after
  `addwf PCL,F` falls back to a RETLW/GOTO run heuristic.
* SLEEP has no successor (wake-up = reset on baseline parts).

## Program database (program.py) - what analyzers can read

| attribute | meaning |
|---|---|
| `prog.dev`, `prog.img`, `prog.clock_hz` | device profile, image, oscillator Hz (4 cycles/instruction) |
| `prog.insns[a]` | decoded `Insn` (isa.py): `.mnem .fmt .f .d .b .k .valid .word`, `.is_skip`, `.cycles(skipped)` |
| `prog.code` / `prog.spec_code` | reachable code / unreached-but-code-like words |
| `prog.succ[a]`, `prog.pred[a]` | lists of `(addr, kind)`; kinds: fall skip goto call ret computed wrap callret |
| `prog.states[a]` | joined abstract `State` *before* `a`; `prog.post_state(a)` = after (fall-through) |
| `prog.facts[a]` | `Facts`: `.skip` (1 may-not-skip, 2 may-skip), `.targets`, `.stack_overflow`, `.contexts`, `.indirect` |
| `prog.functions[entry]` | `Function`: `kind` (main/sub/table/unreferenced/entry), `addrs`, `callers`, `callees`, `exits`, `ret_values`, `returns`, `summary`, `role`, `cycles`, `contract` |
| `prog.owner[a]` / `prog.primary_owner(a)` | functions containing `a` |
| `prog.tables[dispatch]` | `Table`: `targets`, `first`, `kind` (retlw/goto/mixed/code), `method`, `values`, `padding`, `notes` |
| `prog.table_entries[t]` | `(dispatch, index)` |
| `prog.blocks[start]`, `prog.block_of[a]` | basic blocks |
| `prog.loops` | back-edge candidates `{head, tail, body, kind}`; structure adds `natural` |
| `prog.variables[f]` | `Variable`: `reads writes bit_reads bit_writes indirect roles bit_names notes name` |
| `prog.findings` | `Finding(addr, severity, text, source)` |

## How analyzers contribute

```
prog.ann.add_inline(addr, text, prio)   # end-of-line comment; lower prio prints first.
                                        # semantics.py uses prio 10 (pseudo-C); use 30-70.
prog.ann.add_before(addr, text, prio)   # full comment line(s) above the instruction (after its label)
prog.ann.add_header(text, prio)         # "Program overview" lines in the file header
prog.suggest_name(addr, name, prio)     # label; defaults use 1-10; weak guess 20-40; strong 50-80; user 100
prog.suggest_var_name(f, name, prio)    # same scale
prog.variables[f].roles.append("...")   # short role strings (shown in the RAM table)
prog.variables[f].bit_names[b] = "NAME" # emits NAME equ b and uses it as operand (must be unique)
fn.role = "..."; fn.summary.append("...")  # routine banner text
prog.literal_style[addr] = 'bin'|'dec'|'char'|'hex'
prog.add_finding(addr, 'error'|'warning'|'info', text, source=NAME)
prog.extra['<analyzer>'] = {...}        # JSON-serialisable structured results
```

Analyzer module contract: `NAME = "x"`, `ORDER = int`, `def run(prog) -> None`. Never raise
(run_all catches and records exceptions, but a crash loses all of that analyzer's output).
Comments must be TRUE statements derived from the code; hedge ("probably", "looks like")
when inferring intent. Keep inline comments short (< ~70 chars); put explanations in
`add_before` lines or function summaries.

Built-ins run in this order: `structure` (15), `behavior` (20), `patterns` (25),
`timing` (30), `contracts` (60), `hardware` (70), `checks` (75), `details` (80),
`resources` (85), `semantics` (90).
Names are finalized before each analyzer and again at the end; semantics comments
therefore use inferred names. The global symbol namespace includes RAM names,
RAM bit names and code labels, and reserves SFR/include names and instructions.

`structure.py` computes dominators within each recovered function and takes
dominated back edges as natural loops. It merges equivalent loop bodies, records
nesting/exits and distinguishes backward shared-tail transfers from loops.
`patterns.py` matches exact idioms with no external entry into their interiors;
physical RAM operands must be unambiguous. Sticky latches require checking all
recovered writes and rejecting possible indirect interference.

`contracts.py` computes transitive may-effects, then solves bit-granular definite
assignment over each function's CFG. Caller inputs include callee read-before-write
inputs, and only assignments guaranteed on recovered returns satisfy later reads.
Incomplete/recursive functions have conservative unknown effects and no guaranteed
assignments. `entry_input_sites` maps each instruction (or CALL) to the RAM bits it
reads before a definite assignment; `checks.py` uses the main routine's sites for
its read-before-write report and follows CALL sites into callee contracts. GPIO reads use pin resources; writes use distinct latch resources.
These contracts describe recovered paths and exclude asynchronous resets.

`timing.py` proves affine cycle formulas for a restricted set of software
delay instructions. It collapses DECFSZ/INCFSZ back-edge loops only when the body
leaves the controlling counter unchanged and repeated body evaluation reaches the
same state and cost. A bit test followed by a RAM clear is supported because both
outcomes take two cycles; the potentially cleared byte is merged conservatively.
Unsupported instructions/branches/peripheral accesses abort the proof. Nested CALLs
must fit the two-level hardware stack. `fn.cycles` contains `per_count`, `constant`, `exact`, and explicit
CALL/RETLW inclusion metadata. N means entry W with zero interpreted as 256.
This proof assumes no asynchronous reset; it is not a simulator measurement.
Proved execution time alone does not classify a routine as a delay. Delay names
require a counting loop or timing padding; constant RAM setup remains initialization.

`hardware.py` combines config, OPTION and TRIS into effective pin modes. It
records configured wake sources and proves short output-level intervals through
supported straight-line code and exactly timed callees with safe side effects.
`checks.py` produces lint-style findings: watchdog service (strongly connected
components of the recovered CFG with no exit and no CLRWDT, directly or via callee
contracts), OSCCAL handling, reset-cause tests, read-before-write and write-only
RAM, back-to-back GPIO read-modify-write and `ADDWF PCL` page hazards.
`resources.py` summarizes ROM/RAM usage and reconstructs the deepest call chain
from the engine's `(address, stack, live)` context keys.
`details.py` renders structural/pattern/hardware evidence using finalized names
and adds conservative loop-counter bounds. The [analysis guide](ANALYSIS.md)
documents the exported fields and the scope of these claims.

Writers: `asm`, `json` (schema version 1), `report`, `lst`, `dot` (basic-block CFG),
`callgraph` (routine call graph), `xref` (cross-reference) and `c` (low-level pseudo-C). JSON value sets in metadata become value arrays;
RAM state descriptions are human-readable strings. Output order is deterministic.

## Simulator (sim.py)

Cycle-accurate concrete simulator: `Sim(image, inputs=0x3F|callable(cycle), ram_init='zero'|'random'|int,
clock_hz=..)`, `.run(max_cycles)` records `.pin_events` `[(cycle, pin, 0/1/None)]` and `.resets`;
`.call(entry, w=, regs=)` times a subroutine; `call_is_deterministic(image, entry, w=...)` runs
it under random RAM/inputs and only returns a result if the cycle count is stable.

## Tests

* `python3 tests/roundtrip.py` - every `tests/corpus/*.asm` is assembled with gpasm,
  disassembled, re-assembled, compared word-for-word. Must stay 100% green.
* `python3 -m unittest discover -s tests` - unit tests (stdlib unittest only).
* `tests/test_features.py` - gpasm format fixtures, timing/string ground truth,
  input errors, symbols, output writers and architectural regressions.
* `tests/test_advanced_analysis.py` - natural loops, branch polarity across all
  byte values, contracts, pin overrides, latch/sample patterns, LFSRs, timing
  against dynamic simulator inputs and adversarial near misses.
* `tests/test_checks.py` - firmware checks against simulated watchdog resets and
  computed jumps, read-before-write against RAM-independent corpus waveforms,
  resources and the callgraph/xref writers.
* `tests/test_assembler_extensions.py` - special mnemonics, variable updates,
  `#v()` and function-like `#define`, compared with gpasm when installed.
* `tests/corpus/*.expect.json` - hand-written reference descriptions; selected
  timing/string expectations are tested, not all described high-level behaviors.

Soundness comparisons supply erased words for absent program addresses and stop
at undefined hardware returns or unknown/heuristic computed dispatches. Production
discovery instead stops at absent words and reports them. The concrete model
shares architectural assumptions with the interpreter, so cross-checks are
regression evidence, not an independent proof of the full silicon behavior.

Hardware reference: [Microchip DS40139E](https://ww1.microchip.com/downloads/en/devicedoc/40139e.pdf),
especially sections 4.3 (STATUS write protection), 4.6 (PCL/page selection),
4.7 (stack), 5 (GPIO/TRIS), 8.9 (SLEEP), and 9 (instruction set).
