# Changelog

## Unreleased

- Add a `checks` analyzer: watchdog loops that never execute CLRWDT, OSCCAL
  calibration handling, reset-cause tests with named handlers, RAM possibly read
  before it is written, write-only RAM, back-to-back GPIO read-modify-write and
  `ADDWF PCL` page/256-word boundary hazards.
- Add a `resources` analyzer: program/RAM usage, erased ranges and the deepest
  call chain recovered from return-stack contexts.
- Add `callgraph` (Graphviz) and `xref` (cross-reference) output formats and
  report sections for resources and firmware checks.
- Prove timing for delay loops that execute CLRWDT.
- Routine contracts record where each entry input is read (`entry_input_sites`).
- Assembler: MPASM special mnemonics (`addcf`, `adddcf`, `subcf`, `subdcf`,
  `negf`, `b`, `bdc`, `bndc`, `clrdc`, `setdc`, `skpdc`, `skpndc`, `lcall`,
  `lgoto`), SET-variable updates (`+=`, `++`, ...), `#v()` substitution and
  function-like `#define`, all matching gpasm.
- Add the `flow_wdt_supervisor` corpus program.

## 1.0.0

- Assemble and disassemble PIC12C508A baseline instructions without runtime dependencies.
- Support macros, includes, expressions, conditional assembly, data directives,
  device headers, listings and symbol maps in the built-in assembler.
- Read Intel HEX INHX8M/INHX16/INHX32 and raw binary images.
- Recover control flow, return-stack contexts, lookup tables, natural loops,
  branch conditions and bit-granular routine inputs and effects.
- Annotate GPIO configuration, arithmetic idioms, input latches and supported
  timing formulas with explicit analysis limits.
- Export annotated assembly, reports, JSON, listings, DOT and low-level pseudo-C.
- Verify rebuilt images with the built-in assembler or an independent gpasm check.
- Include 34 synthetic corpus programs and concrete simulator regression checks.
