"""Round-trip verification with the built-in assembler and optional independent gpasm checks."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

def assemble(asm_text: str, device_gpasm: str, workdir: str | None = None, *,
             include_paths=(), defines=None, radix=None, ignore_case=False) -> tuple[str | None, str]:
    """Assemble text with gpasm. Returns (hex text or None, gpasm messages)."""
    gpasm = shutil.which("gpasm")
    if gpasm is None:
        return None, "gpasm not found on PATH"
    if workdir is None:
        with tempfile.TemporaryDirectory(prefix="picky_") as tmp:
            return assemble(asm_text, device_gpasm, tmp, include_paths=include_paths, defines=defines,
                            radix=radix, ignore_case=ignore_case)
    tmp = workdir
    src = os.path.join(tmp, "roundtrip.asm")
    out = os.path.join(tmp, "roundtrip.hex")
    with open(src, "w") as fh:
        fh.write(asm_text)
    command = [gpasm, "-p", device_gpasm, "-o", out]
    for path in include_paths: command += ["-I", str(path)]
    for name, value in (defines or {}).items(): command += ["-D", f"{name}={value}"]
    if radix: command += ["-r", radix]
    if ignore_case: command.append("-i")
    command.append(src)
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    msgs = "\n".join(line for line in (proc.stdout + proc.stderr).splitlines()
                     if "Warning[215] Processor superseded by command line." not in line).strip()
    if proc.returncode != 0 or not os.path.exists(out):
        return None, msgs
    with open(out) as fh:
        return fh.read(), msgs


def compare_images(a, b) -> list[str]:
    diffs = []
    na, nb = a.normalised(), b.normalised()
    wa, wb = na["words"], nb["words"]
    for addr in sorted(set(wa) | set(wb)):
        x, y = wa.get(addr), wb.get(addr)
        if x != y:
            diffs.append(f"word 0x{addr:03X}: original {x if x is None else hex(x)} vs reassembled "
                         f"{y if y is None else hex(y)}")
    if na["config"] != nb["config"]:
        diffs.append(f"config: {na['config']} vs {nb['config']}")
    if na["idlocs"] != nb["idlocs"]:
        diffs.append(f"idlocs: {na['idlocs']} vs {nb['idlocs']}")
    return diffs


def verify_roundtrip(prog, asm_text: str | None = None, *, assembler="builtin") -> tuple[bool, str]:
    if prog.img.raw_widths or prog.img.extra:
        return False, "verify: input contains masked high bits or words outside supported memory; cannot claim an identical image"
    if asm_text is None:
        from .output.asm import render
        asm_text = render(prog)
    if assembler not in ("builtin", "gpasm", "both"):
        raise ValueError(f"unknown verification assembler {assembler!r}")
    if assembler in ("builtin", "both"):
        from .assembler import AssemblyError, assemble as builtin_assemble
        try:
            rebuilt = builtin_assemble(asm_text, prog.dev).image
        except (AssemblyError, OSError) as exc:
            return False, f"verify: built-in assembler failed:\n{exc}"
        diffs = compare_images(prog.img, rebuilt)
        if diffs:
            return False, "verify: built-in assembler MISMATCH\n  " + "\n  ".join(diffs[:50])
        if assembler == "builtin":
            return True, "verify: OK - re-assembled image is identical (built-in assembler)"
    hex_text, msgs = assemble(asm_text, prog.dev.gpasm_name)
    if hex_text is None:
        return False, f"verify: gpasm failed:\n{msgs}"
    from .loader import load_hex_text
    re_img = load_hex_text(hex_text, prog.dev, byte_order="little", word_addressed=False)
    diffs = compare_images(prog.img, re_img)
    if diffs:
        return False, "verify: MISMATCH\n  " + "\n  ".join(diffs[:50])
    warn = f" (gpasm messages: {msgs})" if msgs else ""
    return True, f"verify: OK - re-assembled image is identical{warn}"
