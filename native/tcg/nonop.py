#!/usr/bin/env python3
"""nonop.py <qemu-src> (after dense.py): no NOPs in front of the jumps between blocks.

The distance of a jump that is changed later must not cross a multiple of 8 bytes.  The bytes that are missing in front of it
become a prefix of the jump, which has no effect, instead of an instruction of its own: every tenth instruction of the
guest had one of them.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("nonop.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("nonop: %s OK" % path)


sub("tcg/i386/tcg-target.c.inc", [
("""    /*
     * Jump displacement must be aligned for atomic patching;
     * see if we need to add extra nops before jump
     */
    int gap;

""", ""),
("""    gap = tcg_jmp_patch_gap(s->code_ptr + 1);
    if (gap) {
        tcg_out_nopn(s, gap);
    }
    tcg_out8(s, OPC_JMP_long); /* jmp im */
""", """    /* See tcg_jmp_patch_gap(); a prefix without effect, also for TEST: see tb_set_jmp_target(). */
    for (int i = tcg_jmp_patch_gap(s->code_ptr + 1); i > 0; i--) {
        tcg_out8(s, 0x2e);
    }
    tcg_out8(s, OPC_JMP_long); /* jmp im */
"""),
("""    int gap;

    if (args[0] & 4) {
        /* This can be part of a loop: see gen_tb_start() */
""", """
    if (args[0] & 4) {
        /* This can be part of a loop: see gen_tb_start() */
"""),
("""    gap = -((uintptr_t)s->code_ptr + 3) & 3;
    if (gap) {
        tcg_out_nopn(s, gap);
    }
    tcg_out_opc(s, OPC_CMP_GvEv + P_REXW, pc, 0, t);
""", """    for (int i = -((uintptr_t)s->code_ptr + 3) & 3; i > 0; i--) {
        tcg_out8(s, 0x2e);
    }
    tcg_out_opc(s, OPC_CMP_GvEv + P_REXW, pc, 0, t);
"""),
("""static void tcg_out_nopn(TCGContext *s, int n)
{
    int i;
    /* Emit 1 or 2 operand size prefixes for the standard one byte nop,
     * "xchg %eax,%eax", forming "xchg %ax,%ax". All cores accept the
     * duplicate prefix, and all of the interesting recent cores can
     * decode and discard the duplicates in a single cycle.
     */
    tcg_debug_assert(n >= 1);
    for (i = 1; i < n; ++i) {
        tcg_out8(s, 0x66);
    }
    tcg_out8(s, 0x90);
}

""", ""),
])
