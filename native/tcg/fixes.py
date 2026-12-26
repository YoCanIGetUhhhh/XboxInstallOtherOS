#!/usr/bin/env python3
"""fixes.py <qemu-src>: errors in QEMU 10.0 itself that a program in the guest can run into.

MOV to a segment register: CS and the numbers 6 and 7 are invalid instructions. QEMU loaded CS, which made the guest's
kernel crash, or wrote behind the table of segments.

IRET: only the kernel can switch to virtual 8086 mode. QEMU let every program do it, and the kernel never got out.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("fixes.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("fixes: %s OK" % path)


sub("target/i386/tcg/decode-new.c.inc", [
("""    case X86_TYPE_S:  /* reg selects a segment register */
        op->unit = X86_OP_SEG;
        goto get_reg;
""", """    case X86_TYPE_S:  /* reg selects a segment register */
        op->unit = X86_OP_SEG;
        op->n = (get_modrm(s, env) >> 3) & 7;
        if (op->n > R_GS || (op->n == R_CS && op == &decode->op[0])) {
            return false;
        }
        break;
"""),
])

sub("target/i386/tcg/seg_helper.c", [
("""                if (new_eflags & VM_MASK) {
                    goto return_to_vm86;
                }
""", """                if ((new_eflags & VM_MASK) &&
                    (env->hflags & HF_CPL_MASK) == 0) {
                    goto return_to_vm86;
                }
"""),
])
