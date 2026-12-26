#!/usr/bin/env python3
"""dense.py <qemu-src>: blocks follow each other without gaps, and a jump to the block that follows directly in memory is not taken.

With 4 bytes for an offset that nobody uses any more and the alignment to 16 bytes, 7 % of the memory with generated code
was empty.  Two of three jumps between blocks go to the one that follows in memory: its jump becomes TEST EAX, which has
the same length and needs no entry in the branch prediction.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("dense.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("dense: %s OK" % path)


sub("accel/tcg/translate-all.c", [
("""    gen_code_buf = (void *)ROUND_UP((uintptr_t)tcg_ctx->code_gen_ptr + 4,
                                    CODE_GEN_ALIGN);
    ((int32_t *)gen_code_buf)[-1] = (void *)tb - (void *)gen_code_buf;
""", """    gen_code_buf = tcg_ctx->code_gen_ptr;
"""),
])
sub("accel/tcg/cpu-exec.c", [
("""    uintptr_t jmp_rw = jmp_rx - tcg_splitwx_diff;

    qatomic_set((int32_t *)jmp_rw, addr - (jmp_rx + 4));
""", """    uintptr_t jmp_rw = jmp_rx - tcg_splitwx_diff;
    int32_t disp = addr - (jmp_rx + 4);
#ifdef __x86_64__
    /*
     * The block follows directly: go on there with TEST EAX, imm32 instead of
     * JMP.  Both are correct with either displacement while this changes, and
     * the flags have no value between two blocks.
     */
    const uint8_t op_jmp = 0xe9, op_test = 0xa9;
    uint8_t *op = (uint8_t *)jmp_rw - 1;

    qatomic_set((int32_t *)jmp_rw, disp);
    if (disp == 0 && *op == op_jmp) {
        qatomic_set(op, op_test);
    } else if (disp != 0 && *op == op_test) {
        qatomic_set(op, op_jmp);
    }
#else
    qatomic_set((int32_t *)jmp_rw, disp);
#endif
"""),
])
sub("accel/tcg/tb-jmp-cache.h", [
("""/* The distance to the TranslationBlock is stored in front of its code. */
""", ""),
("""    return tcg_splitwx_to_rw(code) + *(const int32_t *)((uintptr_t)code - 4);
""", """    return tcg_tb_lookup((uintptr_t)code);
"""),
])
