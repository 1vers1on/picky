# PICky

An assembler and analysing disassembler for the **PIC12C508A-04/P**. It produces annotated,
gpasm-compatible assembly and can reassemble it to check that program words,
configuration and ID locations match the input. The `-04/P` speed/package suffix
does not change the instruction set.

## Quick start

Python 3.10 or later; no runtime Python dependencies. Tested here with Python
3.14 and gputils 1.5.2. The built-in assembler and normal verification need no external tools.
`gpasm` is used for optional independent verification and corpus comparison tests;
`gpdasm` is used for the exhaustive decoder comparison.

From a downloaded or cloned checkout:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
mkdir -p build
.venv/bin/picky-asm examples/assembler_demo.asm -o build/demo.hex
.venv/bin/picky build/demo.hex -o build/demo.asm --verify
```

On Windows, use `.venv\Scripts\python.exe`, `.venv\Scripts\picky-asm.exe` and
`.venv\Scripts\picky.exe`, and create the `build` directory with your shell.
The commands above assemble an included synthetic example, disassemble it and
verify that the rebuilt image matches.

You can also run from the source tree without installation:

```sh
python3 -m picky firmware.hex -o build/firmware.asm --verify
python3 -m picky asm source.asm -o build/program.hex
```

Replace `firmware.hex` and `source.asm` with your own input paths. Store private
inputs in `local/`; Git ignores that directory. Generated files belong in
`build/`. Neither directory is included in release archives.

Try the included blinker using only Python and Make:

```sh
make demo
```

This creates `build/blinker.hex`, `build/blinker.asm` and `build/blinker.txt`.
The completed [annotated example](examples/blinker.asm) and
[analysis report](examples/blinker.txt) are also included.

## Built-in assembler

```sh
python3 -m picky asm source.asm -o build/program.hex --listing build/program.lst --map build/program.map
python3 -m picky asm source.asm -o build/program.hex -I includes -DDEBUG=1 --verify
make assembler-demo
```

Features include all 33 instructions, forward labels and expressions, EQU/SET,
CBLOCK arrays, macros with defaults and local labels, nested includes/conditionals,
assembly loops, data/string directives, configuration and ID locations, assertions,
listings, symbol maps, flattened source, three HEX formats and binary ROM dumps.
MPASM conveniences include the special instruction mnemonics (`addcf`, `negf`,
`bz`, `skpnc`, `lcall`, `lgoto`, ...), variable updates such as `i += 1` and `i++`,
`#v(expr)` label generation and function-like `#define`. Built-in device headers remove the gputils dependency.
Errors include source locations and macro traces. Assembly failures preserve
existing output files.

See the [assembler guide](docs/ASSEMBLER.md) and
[runnable source example](examples/assembler_demo.asm). On the disassembler,
`--verify` uses the built-in assembler; choose `--verify-engine gpasm` or `both`
for independent checks. On `picky asm`, `--verify` compares with gpasm.

## What it recovers

- All 33 baseline instructions, symbolic SFRs and bit names. Reserved words
  remain `dw` so their original encodings survive.
- Calls, returns, shared tails, basic blocks, dominator-verified natural loops,
  loop nesting, conservative counter bounds and back-edge loop candidates.
  Branch comments recover unsigned equality and threshold comparisons with
  checked skip polarity. Extra entry points invalidate local pattern proofs.
  Speculative code islands are marked separately. The two-level hardware return stack is tracked
  by context, including overflow and repeated returns. Active call frames are
  distinguished from stale hardware slot contents to avoid false overflow reports.
- W/register value sets, flags, skip conditions, FSR/INDF accesses and computed
  PCL jumps. Known masks and bounds checks can restrict lookup-table targets.
  Paired index/countdown relationships also keep counted table accesses bounded.
- RETLW/GOTO tables, candidate ASCII strings, unused table entries and raw
  ASCII data. Unreferenced printable RETLW blocks are identified as possible
  literal data. Table extent inferred from an unknown index is marked heuristic.
- OPTION/TRIS settings, GPIO input/output access sites, RAM counters, GPIO
  shadow-copy idioms, polling loops, rotations and timing pads. Effective pin
  modes account for oscillator/MCLR/T0CKI overrides and GP3 being input-only.
  Configured sleep wake sources distinguish definite and possible settings.
- Routine inputs and side effects across calls, with RAM tracked by bit.
  Conditional assignments do not become guaranteed outputs; unresolved or
  recursive recovery prevents a complete routine contract.
- Verified 16-bit increments, addition/subtraction, zero-fill shifts and Galois
  feedback sequences, plus pin sampling into shift registers and sticky input
  latches. Exact patterns and their evidence sites are available in JSON.
- Exact cycle formulas for supported software delays and balanced GPIO sampling,
  including nested loops and calls. For example, the blinker delays take **500,021** and
  **49,990** cycles including CALL/RETLW. At 4 MHz these are 500.021 ms and
  49.990 ms. Unsupported control flow produces no exact timing claim.
  Straight-line repeating loops can also be timed: the blinker changes its
  output shadow every **500,027 cycles**.
- Statically timed output-level intervals through supported code and proved
  callees. An interval whose initial edge is unknown is reported as a minimum
  level duration, rather than a complete pulse width.
- Firmware checks: inescapable loops that never clear an enabled watchdog,
  OSCCAL calibration handling, RAM possibly read before it is written on a path
  from reset (resolved to the reading instruction, even inside callees), write-only
  RAM, back-to-back GPIO read-modify-write, `ADDWF PCL` tables in the upper half
  of a page or crossing a 256-word boundary, and reset-cause tests of `GPWUF`,
  `/TO` and `/PD` (their handlers are named, e.g. `on_watchdog_timeout`).
- Resource summary: program/RAM usage, erased ranges and the deepest call chain
  observed against the two-level hardware stack.
- Comments describing instruction effects, known values, routine RAM writes,
  inferred behavior and analysis findings. A rotation/GPIO pattern may suggest
  a serial routine; it does not establish a specific protocol or connected hardware.

See the [analysis guide](docs/ANALYSIS.md) for evidence, limits and JSON fields.

## Inputs and exports

Intel HEX INHX8M, INHX32 and gpasm INHX16 are supported, along with two-byte-per-word
binary dumps. Byte order is detected by plausibility; explicit overrides help
with ambiguous programmer dumps. Addresses in analysis, symbols and `--entry`
are **program word addresses**, not HEX byte addresses.

```sh
python3 -m picky dump.bin --input-format bin --byte-order little -o build/dump.asm
python3 -m picky firmware.hex -f report -o build/report.txt
python3 -m picky firmware.hex -f json -o build/analysis.json
python3 -m picky firmware.hex -f lst -o build/listing.txt
python3 -m picky firmware.hex -f dot -o build/flow.dot
python3 -m picky firmware.hex -f callgraph -o build/calls.dot
python3 -m picky firmware.hex -f xref -o build/xref.txt
python3 -m picky firmware.hex -f c -o build/explanation.c
```

The DOT export describes the basic-block CFG, with colored call, return, skip
and computed edges. Render it with `dot -Tsvg build/flow.dot -o build/flow.svg` if Graphviz
is installed. The `callgraph` export has one node per routine, with the deepest
call chain highlighted and stack-overflowing calls in red. The `xref` export lists
every read, write, bit test and INDF access of each RAM variable and SFR, and the
references to every code label. The `c` export is low-level pseudo-C with explicit jumps and a
hardware return stack; it is explanatory, not compilable source or a structured
decompiler.

JSON schema version 1 includes instruction classifications, possible W values,
register descriptions, edges, blocks, functions, variables, tables, findings and
analyzer results, including routine contracts and the structure/pattern/hardware
passes. Value sets in facts and function/table metadata are exported
as arrays. Addresses used as object keys are decimal strings.

Useful options:

```sh
python3 -m picky firmware.hex --clock 32768Hz --entry 0x100
python3 -m picky firmware.hex --hex-addressing byte --byte-order little
python3 -m picky firmware.hex --no-header --no-comments --no-addresses --upper
python3 -m picky --list-analyzers
python3 -m picky firmware.hex --analyzers behavior,timing,semantics
python3 -m picky --help
```

The default clock is **4 MHz**. Set `--clock` for a crystal or external RC
frequency; the config oscillator selection alone does not reveal its frequency.
Additional device profiles exist for 12C508, 12C509(A), and 12F508/509; the
primary, extensively tested target is **12C508A**.

## Keep your own discoveries

Pass a symbol file with `--symbols local/notes.sym`. User names override inferred
names; collisions with assembler names are resolved automatically.

```text
label   0x017  wait_half_second ; delay found during reverse engineering
var     0x0A   led_shadow       ; copy of the output latch
bit     0x0B   0 READY
comment 0x011  Main repeating output sequence
entry   0x100
clock   4MHz
```

## Accuracy and boundaries

Reassembly verification checks the normalized 12-bit program/config/ID image:
an absent program word and an explicitly erased `0xFFF` word are equivalent.
It does not compare HEX formatting or prove inferred behavior. Masked high bits
and words outside supported memory are reported and prevent an identical-image
verification claim. Bad checksums, conflicting records, incomplete words and
malformed record lengths are rejected.

Discovery starts from reset and explicit entry points. If the factory calibration
MOVLW at `0x1FF` is absent, it assumes execution starts at `0x000` with unknown W.
GPIO input levels and TMR0 reads are conservative unknowns. Discovery stops at
missing words, unknown computed targets, undefined return addresses and SLEEP;
these boundaries are reported. Reset-cause flags start unknown to cover different
reset causes, but asynchronous resets are not added to the CFG.

Unreached regions are **speculative**, and code/data separation cannot always
be proven from instruction words. Heuristic tables can miss destinations outside
the apparent table. Use additional `--entry` addresses and your own symbols when
you know more. Code-protected readbacks cannot generally recover original firmware.
Clock tolerances, pin loading, external signals and watchdog resets can change
observed timing. The simulator is a supporting model, not a silicon validation tool.

## Tests and internals

The public corpus contains synthetic programs. Install gputils before running
the complete test suite; it supplies `gpasm` and `gpdasm`. On Debian/Ubuntu:

```sh
sudo apt-get install gputils
```

```sh
python3 -m unittest discover -s tests -v
python3 tests/roundtrip.py
```

The simulator checks can take several minutes. GitHub Actions runs these checks
on Python 3.10 and 3.14, plus distribution builds and installed-command smoke tests.

The decoder is compared with gpdasm for all 4,096 opcodes. The corpus contains
35 gpasm programs covering timers, pin setup, delays, serial routines, arithmetic,
lookup tables, stack overflow, PCL writes, reserved encodings, data islands and
watchdog supervision.
Round-trip tests fail on assembler errors, image differences and analyzer crashes.
Regression checks use hand-written timing/string expectations, and abstract-state
checks compare concrete simulator executions over the corpus and randomized
programs. Simulator comparisons stop at declared analysis boundaries; they do
not establish soundness beyond unknown returns or heuristic/unknown jumps.
Advanced analysis tests also cover every byte value for comparison polarity,
dynamic GPIO timing, arithmetic recurrences and misleading near-miss patterns.
Firmware checks are compared with simulated watchdog resets and table jumps, and
corpus programs with no reported read-before-write produce identical waveforms
from different power-up RAM contents.

The [architecture notes](docs/ARCHITECTURE.md) describe the Python API and analyzer
extension contract. Hardware reference:
[Microchip PIC12C5XX datasheet, DS40139E](https://ww1.microchip.com/downloads/en/devicedoc/40139e.pdf).

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and packaging commands and
[the release guide](docs/RELEASING.md) for the first GitHub push and release checks.

## License

PICky's code, documentation and synthetic examples are licensed under
[Apache-2.0](LICENSE). See [NOTICE](NOTICE) for project attribution. Firmware you
analyze is not relicensed by this tool.
