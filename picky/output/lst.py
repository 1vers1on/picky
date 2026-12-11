"""Compact address/opcode listing."""

from ..fmt import operands


def render(prog):
    lines = [f"; {prog.dev.name} - {prog.img.source}", "; address opcode  instruction"]
    for a, ins in sorted(prog.insns.items()):
        for text in prog.ann.get_before(a):
            lines.append("; " + text)
        if a in prog.labels:
            lines.append(prog.labels[a] + ":")
        text = " | ".join(prog.ann.get_inline(a))
        if a not in prog.code:
            text = ("speculative; " if a in prog.spec_code else "unreached/data; ") + text
        body = f"{ins.mnem:<8}{operands(prog, a, ins)}"
        lines.append(f"{a:03X}     {ins.word:03X}     {body:<32}" + (f" ; {text}" if text else ""))
    return "\n".join(lines) + "\n"
