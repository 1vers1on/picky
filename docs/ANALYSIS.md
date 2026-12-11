# Reading PICky's analysis

All analyzers run by default. Generate assembly, a readable report or structured
data from the same analysis:

```sh
python3 -m picky firmware.hex -o build/firmware.asm --verify --verify-engine both
python3 -m picky firmware.hex -f report -o build/firmware.report.txt
python3 -m picky firmware.hex -f json -o build/analysis.json
python3 -m picky --list-analyzers
```

Program addresses are word addresses. RAM addresses are physical file-register
addresses; on banked profiles the bank must be known for a local pattern to name
one register. Your `--symbols` names take priority over inferred names.
The Python API stores analyzer metadata in `Program.extra`; JSON exports it
under the `analysis` key.

## Structure and comparisons

Natural loops require a back edge whose destination dominates its source in a
recovered function. The destination must be visited before the source on every
recovered path from that function's entry. This finds loops with headers above
their tails in memory and avoids calling every backward GOTO a loop. Nesting,
loop bodies, exits and shared tails are recorded in `analysis.structure`.

A counter bound requires a recognized zero-count exit, a known entry value and
no other possible writer of the counter, including callees. It bounds completed
counted passes; an early exit or a path that stalls inside the loop remains
possible. Zero initially means 256 counts for an eight-bit counter.

Branch comments recognize unsigned comparisons produced by subtraction,
exclusive-OR and zero tests. For example:

```asm
movlw .42
subwf count,W
btfsc STATUS,C
goto large_enough       ; branch if count >= 42
```

BTFSC executes the GOTO when C=1; BTFSS executes it when C=0. A different entry
into the test invalidates this comparison proof. Raw bit conditions remain
available when no higher-level comparison is proved.

## Routine contracts

Each `functions[entry].contract` contains:

| Field | Meaning |
|---|---|
| `entry_inputs` | Values potentially read before the routine or a callee assigns them |
| `may_read` / `may_write` | Possible explicit accesses, including callees |
| `definite_writes_on_recovered_returns` | Resources assigned on every recovered returning path |
| `gpio_write_mask` | GPIO latch bits potentially written |
| `complete` | Whether the recovered paths support a complete contract |
| `unknown_indirect` | A memory operand may address multiple registers, locally or in a callee |
| `scope` | Explicit control-flow and reset assumptions |

Resource groups contain `ram` (address to bit numbers), `registers` and `pins`.
JSON object keys are decimal strings. A BCF/BSF assignment initializes only the
selected RAM bit. Conditional writes do not become definite assignments.
Read-modify-write on GPIO reads pin levels and rewrites the latch, so these
are separate resources. Inputs describe possible reads during execution;
GP4 being an input does not mean its level stays constant after entry.

These are contracts for the recovered CFG, which can have paths pruned by known
call contexts. They are not guarantees for arbitrary new callers. Unknown jumps,
speculative recovery, recursion and unresolved returns prevent complete contracts;
such routines supply no definite assignments to their callers. A listed input
is not an uninitialized-memory warning. Effects describe explicit instructions,
not elapsed-time changes in a running peripheral.

## Arithmetic and input patterns

`analysis.patterns` records exact local idioms and their instruction addresses:
16-bit increments, carry/borrow-propagating addition and subtraction, zero-fill
shifts and right-shifting Galois feedback. A maximal LFSR period is reported only
when the recognized recurrence actually visits all 65,535 nonzero states.

Sticky low-sample latches require both an arming write of `0xFF` and a conditional
clear when a GPIO bit is low. All recovered writes must agree, and a possible
indirect writer prevents classification. Pin-to-shift-register patterns identify
the sampled pin, polarity and destination bit. They do not establish UART, SPI,
a connected device or the chronological order of an entire serial message.

## Hardware and timing

`analysis.hardware` contains pin access sites, effective modes after OPTION/TRIS,
configured SLEEP wake/reset sources and statically timed output-level intervals.
Unknown configurations produce alternatives. Pin modes include oscillator and
MCLR overrides, T0CKI and GP3's input-only restriction. TRIS gates pin-change
wake-up even on GP3. These rules follow the
[Microchip PIC12C5XX datasheet](https://ww1.microchip.com/downloads/en/devicedoc/40139e.pdf).

Exact routine timing uses supported loops, calls and balanced tests. A bit test
followed by a one-cycle RAM clear costs two cycles for either outcome; the value
of the potentially cleared byte is merged before further proof. Unsupported
branches, computed jumps or dependencies stop the proof. CALL nesting must fit
the hardware stack. Formula metadata states whether CALL and RETLW are included.

Output intervals require a definite GPIO output, a supported path between
opposite writes and callees with proved timing and compatible effects. If the
prior latch state does not prove an initial transition, the annotation says
**at least** the interval's duration. It does not claim a complete pulse width
or repetition period. No timing claim includes asynchronous resets, oscillator
tolerances or analog pin loading; watchdog timing is nominal, not cycle-exact.

## Firmware checks

`analysis.checks` collects lint-style results; each also appears in `findings`
with source `checks`:

| Field | Meaning |
|---|---|
| `watchdog` | Configured state, CLRWDT/SLEEP sites and `unserviced_loops`: strongly connected parts of the recovered CFG with no exit that never execute CLRWDT, directly or in a callee |
| `osccal` | Whether OSCCAL is written while W still holds the reset-vector calibration value, constant loads, and the reset-vector MOVLW value |
| `reset_causes` | BTFSC/BTFSS tests of `GPWUF`, `/TO` and `/PD`, their meaning and any GOTO handler |
| `uninitialized_reads` | RAM bits read before any write on a recovered path from reset, with the reading instructions (`reads`), call sites in the main routine (`sites`) and `rotation_only` |
| `write_only_ram` | RAM written but never read, directly or through INDF |
| `gpio_rmw_after_write` | GPIO read-modify-writes immediately after another GPIO write |
| `computed_jump_hazards` | `ADDWF PCL` tables in the upper half of a page, or RETLW/GOTO runs crossing a 256-word boundary |

The watchdog time-out in the message comes from the OPTION values recovered at
the loop. OPTION resets to `0xFF`, which assigns a 1:128 prescaler to the watchdog
(about 2.3 s nominal); moving the prescaler to TMR0 leaves the 18 ms base period.
A single-instruction `goto $` loop is reported only as information because a
watchdog reset can be its intended exit. No watchdog claim is made without a
configuration word.

The read-before-write check reuses the bit-granular definite assignment from
routine contracts. It requires a complete main-routine contract, ignores registers
that a possible INDF write may reach and does not check branch correlations, so a
reported path can be infeasible; such reads are information, not errors. A register
read only by RRF/RLF before its first write is the usual shift-in idiom and is
recorded with `rotation_only` but not reported. RAM is retained across wake-up and
watchdog resets, so programs that test reset causes get that reminder.

`ADDWF PCL` keeps the page bit but clears PC bit 8. A table following a dispatch at
`0x100`-`0x1FF` therefore jumps into `0x000`-`0x0FF`, and an index past a 256-word
boundary wraps to the start of the block. The table-boundary warning requires a
recovered index that reaches the wrapped entries; an unknown index gives information.

## Resources

`analysis.resources` contains `rom` (programmed, reachable, speculative and erased
words, with erased ranges), `ram` (accessed and never-accessed general-purpose
registers) and `stack`. The deepest call chain is reconstructed from the
interpreter's return-stack contexts: a live return address identifies an
outstanding CALL. A chain deeper than the hardware stack corresponds to a stack
overflow finding. The per-routine table lists sizes and callees.

## Confidence and checks

The annotations carry evidence of differing strengths: instruction semantics,
local idioms, all recovered writes, dominance in a recovered CFG, or static cycle
proofs. Unknown table extents and speculative code remain explicitly marked.
Image verification establishes that reassembly preserves the firmware, not that
every behavioral inference describes the external system.

`tests/test_advanced_analysis.py` checks these claims against concrete execution
and near misses: every byte value for comparison polarity, dynamic pin levels,
LFSR recurrence, partial assignments, extra entry points, banked RAM and hardware
overrides. The simulator shares architectural assumptions with the interpreter;
these tests provide regression evidence rather than full silicon validation.
