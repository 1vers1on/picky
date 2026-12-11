# Built-in assembler

PICky assembles absolute source for its baseline 12-bit PIC profiles without
running gpasm or importing external Python packages. It can assemble the existing
35-program corpus and its own disassembly output. The main target is PIC12C508A,
including the PIC12C508A-04/P package; the other listed device profiles use the
same baseline instruction encoder.

## Commands

```sh
python3 -m picky asm source.asm -o program.hex
python3 -m picky asm source.asm -o program.hex --listing program.lst --map program.map
python3 -m picky asm source.asm -o program.hex --expanded expanded.asm
python3 -m picky asm source.asm -I includes -DDEBUG=1 --verify
```

`assemble` is an alias for `asm`. `python3 -m picky.assembler` also runs the
assembler directly. After installing the package, `picky-asm` is available.
Run `python3 -m picky asm --help` for the full option list.

Without `-o`, output uses the input basename with `.hex` or `.bin`. Use `-` for
standard input or output. Listings contain source file/line locations and macro
expansion traces. Maps contain user symbols. `--expanded` writes flattened source
with includes, macros and conditional branches resolved; it can be assembled again.

```sh
python3 -m picky asm source.asm -f inhx16 -o programmer.hex
python3 -m picky asm source.asm -f inhx8m -o programmer.hex
python3 -m picky asm source.asm -f bin -o rom.bin --byte-order little
python3 -m picky asm source.asm -f bin --binary-config -o rom-and-config.bin
```

The default is INHX32. All HEX formats preserve program words, configuration and
ID locations. Binary output contains the full program ROM with erased words
filled as `0xFFF`, stored in two-byte words. `--binary-config` appends the config
word after ROM. ID locations are not included in a binary ROM dump; choose HEX
to preserve the complete image. Output files are prepared before being replaced;
assembly/verification failures leave existing outputs untouched. The root input
file and duplicate output paths are protected against accidental overwriting.

## Instructions and targets

All 33 documented baseline instructions are supported. Numeric file operands are
limited to `0..31`, bit operands to `0..7`, and destinations to `W/F` or `0/1`.
The optional destination defaults to F. Destination tokens W/F ignore case;
user symbols are case-sensitive by default, matching gpasm. `--ignore-case`
selects case-insensitive symbols and text definitions.

```asm
        list p=12c508a
        #include <p12c508a.inc>
        movlw d'42'
        movwf GPIO
        btfsc GPIO,GP0
        goto  ready
        sleep
ready:  goto  ready
```

LIST/PROCESSOR selects the device; `-d`/`-p` overrides it and diagnoses a conflicting
source selection. Built-in versions of all six supported device headers provide
registers, bit names, configuration symbols and ID addresses. No gputils include
directory is needed. The built-in symbols are also available without an INCLUDE;
including the device header keeps source portable to gpasm.

CALL targets must fit the device and have bit 8 clear. Upper-page CALL/GOTO uses
STATUS.PA0; a direct branch does not automatically change it. PAGESEL emits the
page-selection bit operation on 509 profiles and no code on single-page profiles.
BANKSEL similarly selects FSR bit 5 on banked profiles. TRIS 5/7 is accepted to
preserve documented encodings and produces a warning about the unimplemented port.

The MPASM special instruction mnemonics are supported:

| Mnemonic | Expansion |
| --- | --- |
| `movfw f`, `tstf f` | `movf f,W`, `movf f,F` |
| `return` | `retlw 0` |
| `clrc`, `setc`, `clrz`, `setz`, `clrdc`, `setdc` | `bcf`/`bsf STATUS,C/Z/DC` |
| `skpc`, `skpnc`, `skpz`, `skpnz`, `skpdc`, `skpndc` | `btfss`/`btfsc STATUS,C/Z/DC` |
| `b k` | `goto k` |
| `bc`, `bnc`, `bz`, `bnz`, `bdc`, `bndc k` | skip on the STATUS bit, then `goto k` |
| `addcf f,d`, `adddcf f,d` | `btfsc STATUS,C/DC`, `incf f,d` |
| `subcf f,d`, `subdcf f,d` | `btfsc STATUS,C/DC`, `decf f,d` |
| `negf f,d` | `comf f,F`, `incf f,d` (two's complement) |
| `lcall k`, `lgoto k` | `pagesel k`, then `call`/`goto k` |

Multi-instruction expansions match gpasm word for word. A column-one symbol
defined with EQU, SET or MACRO may still spell one of these names (`b equ 3`). `$` is evaluated at
the emitted instruction using it, including inside multi-instruction expansions;
use an explicit label when referring to the beginning of an expansion matters.

## Labels, constants and expressions

Labels may end with `:`; a label before an instruction is also accepted. Use a
colon for clarity. EQU constants support forward references and may not be
redefined. SET variables can be reassigned. CONSTANT and VARIABLE accept lists.

```asm
MASK    equ (1<<GP0)|(1<<GP1)
value   set 0
        constant FIRST=.1, LAST=.4
        variable index=0
        cblock 0x07
counter
buffer:.4
scratch
        endc
alias   equ buffer+1
```

SET variables also accept the MPASM update forms `i += n`, `-=`, `*=`, `/=`,
`%=`, `<<=`, `>>=`, `&=`, `|=`, `^=`, `i++` and `i--`. The right-hand side is
evaluated as one parenthesized expression, so `i *= 1 + 1` doubles `i`.

CBLOCK assigns constants without emitting memory. `name:size` reserves consecutive
constant addresses. ORG sets a program **word** address. Labels, operands, maps and
the current location `$` all use word addresses; the HEX writer handles byte
addressing for INHX8M/INHX32.

Default numbers are hexadecimal. `RADIX dec` or `--radix dec` changes the default.
Explicit forms include `0xFF`, `H'FF'`, `D'255'`, `.255`, `B'11111111'`, `0b1111`,
`O'377'`, and `0o377`. `10d` is a hexadecimal number under the default radix, not
a decimal suffix. Characters use `'A'` or `A'A'`. Strings/characters support
`\n`, `\r`, `\t`, `\0`, `\\`, escaped quotes and `\xNN`.

Expressions support parentheses, `$`, LOW/HIGH/UPPER, unary `+ - ~ !`, multiplication,
division, remainder, addition/subtraction, shifts, comparisons, equality,
bitwise operations and boolean operations. DEFINED(symbol) tests a definition.
Division truncates toward zero. Precedence follows gpasm: `&`, `|` and `^` share
one left-associative level; write parentheses when mixing them. LOW/HIGH bind
as unary operators: `low label+1` means `(low label)+1`.

## Source expansion

INCLUDE searches the including file's directory, then each `-I` directory.
`#define NAME replacement` / `#undefine NAME` provide object-like text substitutions;
`-DNAME=VALUE` defines one on the command line. Quoted strings and numeric radix
literals are left intact. Function-like definitions take arguments:
`#define ADD(a, b) ((a)+(b))` replaces `ADD(1, 2)` with `((1)+(2))`. A name
written without parentheses is not expanded, nested invocations are expanded
repeatedly, and an argument-count mismatch is an error. Use MACRO for
multi-line parameterized expansion.

`#v(expression)` is replaced by the expression's decimal value before a line is
parsed, so assembly loops can generate labels and operands:

```asm
i = 0
        while i < 4
row#v(i): retlw 1 << i          ; defines row0..row3
i += 1
        endw
        goto row#v(2)           ; goto row2
```

```asm
WAIT    macro count=.10
        local again
        movlw count
        movwf counter
again:  decfsz counter,F
        goto again
        endm

        WAIT .20
        WAIT
```

Macros support named parameters, default arguments, nested invocation, LOCAL
labels and EXITM, including EXITM inside a conditional. Each invocation gets
unique local names. Macro names/parameters ignore case. Named arguments are
substituted as text outside quoted literals.

IF/IFDEF/IFNDEF, ELSEIF (or ELIF), ELSE and ENDIF support nested conditionals.
WHILE/ENDW loops can update SET variables. REPT/ENDR repeats a block a fixed
number of times. Backslash continuations join source lines.

```asm
        #define ENABLED
        ifdef ENABLED
index   set 0
        while index < .4
        retlw 1<<index
index   set index+1
        endw
        endif
```

## Data, checks and diagnostics

| Directive | Behavior |
| --- | --- |
| `DT values` | Emits one RETLW per byte/string character. |
| `DW values`, `DATA values` | Emits numeric words; double-quoted strings pack two characters per word, high byte first. |
| `DB values` | Packs bytes high-byte first; pads an odd final byte with zero. |
| `DE values` | Emits one byte per program word. |
| `FILL value,count` | Repeats a word value. |
| `FILL (instruction),count` | Repeats an instruction, evaluating `$` at each emission. |
| `RES count` | Emits erased words, as gpasm does for absolute baseline source. |
| `ALIGN boundary` | Pads with erased words to the next word boundary. |
| `__CONFIG expression` | Writes the configuration word; CONFIG accepts the same expression. |
| `__IDLOCS value` | Splits a 16-bit value into the four ID nibbles. |
| `ASSERT expression[,message]` | Rejects a false assertion during final validation. |
| `ERROR message` | Rejects assembly with a user message. |
| `WARNING message`, `MESSG message` | Records a warning or informational diagnostic. |

Only 12 bits fit in a baseline word. DW/DB packing can truncate high bits, with
a diagnostic; use DT for byte-readable string tables. Raw ID/config words can
also be placed with ORG/DW at their device addresses. Duplicate writes and output
outside program/ID/config memory are errors. Instructions may only be emitted
inside program memory. Literal instruction operands outside `-128..255` are
errors rather than silently wrapping.

Undefined/circular symbols, duplicate labels, invalid operands, mismatched blocks,
failed assertions, conflicting processors and nonconverging layouts report errors.
Diagnostics include source locations; macro/include errors retain expansion traces.
`--warnings-as-errors` prevents output when warnings occur. Cosmetic listing
directives are accepted but do not change the generated listing format.
`__MAXRAM`, `__MAXROM`, `__BADRAM` and `__BADROM` are accepted as advisory declarations;
the device profile governs memory limits.

Assembly uses at most 16 passes including final validation. Expansion is limited
to 100,000 lines, nesting to 64, and assembly loops to 10,000 iterations.
Expressions use a dedicated parser and bounded integer arithmetic; source is not
executed as Python or shell code.

## Verification and scope

Normal assembly and disassembly verification do not require gpasm:

```sh
python3 -m picky firmware.hex --verify
python3 -m picky firmware.hex --verify --verify-engine both
python3 -m picky asm source.asm -o program.hex --verify
```

The first command uses the built-in assembler. `--verify-engine gpasm` selects
the external assembler; `both` compares both rebuilds with the input. On the
assembler command, `--verify` independently runs gpasm on the original source with
the selected includes, definitions, radix and case mode before writing outputs.

This is an absolute assembler for the listed baseline devices. It does not emit
COFF/ELF objects, link relocatable sections, or assemble PIC16/PIC18 instruction
sets. ALIGN, ASSERT, REPT, and macro default arguments are convenience extensions;
gpasm may reject source using extensions during independent verification.
Function-like `#define`, `#v()`, variable updates and the special mnemonics are
MPASM features that gpasm also accepts. It is
not a complete MPASM replacement. Portable source in the test corpus matches
gpasm word-for-word, including configuration and ID locations.

Syntax reference: [Microchip MPASM quick reference](https://ww1.microchip.com/downloads/en/devicedoc/MPASM_Quick_Ref_Card_30400g.pdf).
Data packing and precedence are also checked directly against the installed gpasm.

## Python API

```python
from picky.assembler import assemble, assemble_file, AssemblyError

result = assemble_file("source.asm", include_paths=["includes"], defines={"DEBUG": "1"})
hex_text = result.to_hex("inhx32")
rom = result.to_binary("little", include_config=False)
symbols = result.symbols
image = result.image  # pass directly to Program.build(image)

result = assemble("start: movlw .42\n sleep\n", "12c508a")
```

AssemblyResult also exposes `listing`, `diagnostics`, `expanded`, `passes`,
`listing_text()`, `map_text()` and `expanded_text()`. Errors raise AssemblyError
with a message and optional SourceLine. The text API accepts `filename`,
`include_paths`, `defines`, `radix`, `ignore_case`, `max_passes` and `max_lines`.

Run the focused tests with `make assembler-test`. They include all 4,096 word
encodings, language/diagnostic tests, all corpus sources versus gpasm, disassembly
rebuilds, device profiles, programmer formats, and synthetic corpus programs.
