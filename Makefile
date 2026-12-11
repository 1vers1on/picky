PYTHON ?= python3

.PHONY: test roundtrip check demo assembler-test assembler-demo package

test:
	$(PYTHON) -m unittest discover -s tests -v

roundtrip:
	$(PYTHON) tests/roundtrip.py

check: test roundtrip

assembler-test:
	$(PYTHON) -m unittest discover -s tests -p test_assembler.py -v

demo:
	mkdir -p build
	$(PYTHON) -m picky asm tests/corpus/io_blink_nested.asm -o build/blinker.hex
	$(PYTHON) -m picky build/blinker.hex --verify -o build/blinker.asm
	$(PYTHON) -m picky build/blinker.hex -f report -o build/blinker.txt

assembler-demo:
	mkdir -p build
	$(PYTHON) -m picky asm examples/assembler_demo.asm -o build/assembler_demo.hex --listing build/assembler_demo.lst --map build/assembler_demo.map --expanded build/assembler_demo.expanded.asm
	$(PYTHON) -m picky build/assembler_demo.hex --verify -o build/assembler_demo.dis.asm

package:
	$(PYTHON) -m build
