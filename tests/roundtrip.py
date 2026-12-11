"""Round-trip every corpus program: gpasm -> hex -> picky -> asm -> gpasm -> hex, compare.

usage: python3 tests/roundtrip.py [-v] [names...]
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from picky.device import get_device  # noqa: E402
from picky.loader import load_hex  # noqa: E402
from picky.output.asm import render  # noqa: E402
from picky.program import Program  # noqa: E402
from picky.verify import assemble, compare_images  # noqa: E402
from picky.loader import load_hex_text  # noqa: E402


def build_corpus_hex(asm_path: str, outdir: str) -> str | None:
    name = os.path.splitext(os.path.basename(asm_path))[0]
    out = os.path.join(outdir, name + ".hex")
    proc = subprocess.run(["gpasm", "-o", out, os.path.basename(asm_path)], cwd=os.path.dirname(asm_path),
                          capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.exists(out):
        print(f"  [skip] {name}: does not assemble:\n{proc.stdout}{proc.stderr}")
        return None
    return out


def main() -> int:
    verbose = "-v" in sys.argv
    names = [a for a in sys.argv[1:] if not a.startswith("-")]
    files = sorted(glob.glob(os.path.join(HERE, "corpus", "*.asm")))
    if names:
        files = [f for f in files if any(n in os.path.basename(f) for n in names)]
    if not files:
        print("No corpus files matched.")
        return 1
    dev = get_device("PIC12C508A")
    tmp = tempfile.mkdtemp(prefix="picky_rt_")
    fails = 0
    for f in files:
        hx = build_corpus_hex(f, tmp)
        if hx is None:
            fails += 1
            continue
        img = load_hex(hx, dev)
        t0 = time.time()
        prog = Program.build(img)
        dt = time.time() - t0
        text = render(prog)
        hex2, msgs = assemble(text, dev.gpasm_name, workdir=tempfile.mkdtemp(dir=tmp))
        name = os.path.basename(f)
        if hex2 is None:
            print(f"FAIL {name}: re-assembly failed\n{msgs}")
            fails += 1
            continue
        diffs = compare_images(img, load_hex_text(hex2, dev, "little", False))
        errs = prog.analyzer_errors
        status = "ok  " if not diffs and not errs else "FAIL"
        if diffs or errs:
            fails += 1
        print(f"{status} {name:40s} {len(img.programmed()):4d} words  {dt*1000:7.1f} ms"
              + (f"  [{len(errs)} analyzer errors]" if errs else ""))
        for d in diffs[:10]:
            print("      " + d)
        if verbose:
            for e in errs:
                print("      " + e)
            if msgs:
                print("      gpasm: " + msgs.replace("\n", "\n      gpasm: "))
    print(f"\n{len(files)} files, {fails} failures")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
