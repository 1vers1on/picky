"""Low-level pseudo-C; explicit skips and the hardware return stack are retained."""

from ..fmt import reg


def render(prog):
    out = ["/* PICky low-level pseudo-C: explanatory output, not compilable C.",
           " * File accesses, STATUS flags, 8-bit wrapping and PCL are hardware operations.",
           " * push_return/pop_return use the PIC's two-level hardware stack.",
           " * Addresses are program WORD addresses. Speculative code is marked.",
           " */", "void firmware(void) {", f"    goto L_{prog.reset_entry if prog.reset_entry is not None else 0:03X};"]
    for a in sorted(prog.code | prog.spec_code):
        i = prog.insns[a]
        m, f, k = i.mnem, i.f, i.k
        out += ["", f"L_{a:03X}: /* {prog.labels.get(a, '')}" +
                ("; speculative" if a in prog.spec_code else "") + " */"]
        for comment in prog.ann.get_before(a):
            out.append("    /* " + comment.replace("*/", "* /") + " */")
        successors = prog.succ.get(a, [])
        fall = (a + 1) & prog.dev.pc_mask
        r = f"read_file({reg(prog, f)})" if f is not None else ""
        result = None
        if not i.valid:
            out.append(f"    invalid_opcode(0x{i.word:03X});")
            continue
        if m == "goto":
            targets = [d for d, kind in successors if kind == "goto"]
            out.append(f"    goto L_{targets[0]:03X};" if len(targets) == 1 else f"    goto_indirect(page_base() | 0x{k:03X});")
            continue
        if m == "call":
            out.append(f"    push_return(L_{fall:03X});")
            targets = [d for d, kind in successors if kind == "call"]
            out.append(f"    goto L_{targets[0]:03X};" if len(targets) == 1 else f"    goto_indirect(page_base() | 0x{k:02X});")
            continue
        if m == "retlw":
            out += [f"    W = 0x{k:02X};", "    goto_indirect(pop_return());"]
            continue
        if m == "sleep":
            out.append("    sleep_until_reset();")
            continue
        if m in ("btfsc", "btfss"):
            out.append(f"    if (bit({r}, {i.b}) == {0 if m == 'btfsc' else 1}) goto L_{(a + 2) & prog.dev.pc_mask:03X};")
        elif m in ("bcf", "bsf"):
            out.append(f"    write_file({reg(prog, f)}, {r} {'& ~' if m == 'bcf' else '|'}(1 << {i.b}));")
        elif m in ("movlw", "clrw"):
            out.append(f"    W = 0x{k if m == 'movlw' else 0:02X};" + (" Z = 1;" if m == "clrw" else ""))
        elif m in ("andlw", "iorlw", "xorlw"):
            op = {"andlw": "&", "iorlw": "|", "xorlw": "^"}[m]
            out.append(f"    W {op}= 0x{k:02X}; Z = (W == 0);")
        elif m in ("movwf", "clrf"):
            out.append(f"    write_file({reg(prog, f)}, {'W' if m == 'movwf' else '0'});" + (" Z = 1;" if m == "clrf" else ""))
        elif m == "option":
            out.append("    OPTION = W;")
        elif m == "tris":
            out.append(f"    write_tris({f}, W);")
        elif m == "clrwdt":
            out.append("    clear_watchdog(); NOT_TO = 1; NOT_PD = 1;")
        elif m == "nop":
            out.append("    nop();")
        else:
            result = {"movf": r, "incf": f"u8({r} + 1)", "incfsz": f"u8({r} + 1)",
                      "decf": f"u8({r} - 1)", "decfsz": f"u8({r} - 1)", "comf": f"u8(~{r})",
                      "swapf": f"swap_nibbles({r})", "addwf": f"add8({r}, W)", "subwf": f"sub8({r}, W)",
                      "andwf": f"({r} & W)", "iorwf": f"({r} | W)", "xorwf": f"({r} ^ W)",
                      "rrf": f"rotate_right_carry({r})", "rlf": f"rotate_left_carry({r})"}.get(m)
            if result:
                out.append(f"    tmp = {result};")
                out.append(f"    write_file({reg(prog, f)}, tmp);" if i.d else "    W = tmp;")
                if m in ("decfsz", "incfsz"):
                    if f != 2:
                        out.append(f"    if (tmp == 0) goto L_{(a + 2) & prog.dev.pc_mask:03X};")
                elif m not in ("swapf", "rrf", "rlf"):
                    out.append("    Z = (tmp == 0); /* arithmetic helpers also update C/DC */")
        fx = prog.facts.get(a)
        if i.writes_f() and (f == 2 or (fx and fx.pcl_result)):
            offset = " + (tmp == 0)" if m in ("decfsz", "incfsz") else ""
            out.append(f"    goto_indirect((page_base() | read_written_PCL()){offset});")
        else:
            out.append(f"    goto L_{fall:03X};")
    out += ["    /* Labels outside the recovered code refer to missing/unresolved instructions. */", "}", ""]
    return "\n".join(out)
