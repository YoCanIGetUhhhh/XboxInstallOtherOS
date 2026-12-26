#!/usr/bin/env python3
"""near.py <qemu-src> (after stack.py): the fields of the CPU state that generated code uses most are within 128 bytes of its base register.

An offset of one byte makes an instruction three bytes shorter than one of four bytes. R12 to R15 of the guest, the TLB of
user programs and the remembered stack pages were too far away. The register now points 32 bytes into CPUX86State.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("near.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("near: %s OK" % path)


sub("include/hw/core/cpu.h", [
("""    /* In reverse order, so that the first ones have the shortest offsets. */
    CPUTLBDescFast f[NB_MMU_MODES];
""", """    /*
     * In reverse order, so that the first ones have the shortest offsets, and
     * of eight the even ones first: 0 and 2 are the kernel and user programs.
     */
    CPUTLBDescFast f[NB_MMU_MODES];
"""),
("""#define TLB_F(mmu_idx) (NB_MMU_MODES - 1 - (mmu_idx))
""", """#define TLB_F(mmu_idx) \\
    (NB_MMU_MODES - 1 - ((mmu_idx) >= 8 ? (mmu_idx) : \\
                         ((mmu_idx) & 1) * 4 + (mmu_idx) / 2))
"""),
("""    uintptr_t c_sp;
    CPUTLB tlb;
#ifdef CONFIG_PLUGIN
    /*
     * The callback pointer are accessed via TCG (see gen_empty_mem_helper).
     */
    GArray *plugin_mem_cbs;
    uint64_t plugin_mem_value_low;
    uint64_t plugin_mem_value_high;
#endif
""", """    uintptr_t c_sp;
#ifdef CONFIG_PLUGIN
    /*
     * The callback pointer are accessed via TCG (see gen_empty_mem_helper).
     */
    GArray *plugin_mem_cbs;
    uint64_t plugin_mem_value_low;
    uint64_t plugin_mem_value_high;
#define CPU_NEG_FIRST   (6 * 8)
#else
#define CPU_NEG_FIRST   (3 * 8)
#endif
    /* What follows must end at the end: it has the shortest offsets. */
    uint8_t pad[63 - (CPU_NEG_FIRST + sizeof(CPUTLB) + 63) % 64];
    CPUTLB tlb;
"""),
])
s = open(ROOT + "include/hw/core/cpu.h").read()
a = """    uint32_t host_fpcsr_live;   /* the host uses host_fpcsr */
"""
assert s.count(a) == 1
s = s.replace(a, a + """    uint32_t unused[3];
""")
a = """} CPUNegativeOffsetState;
"""
assert s.count(a) == 1
s = s.replace(a, a + """QEMU_BUILD_BUG_ON(sizeof(CPUNegativeOffsetState) -
                  offsetof(CPUNegativeOffsetState, stack_page) != 64);
""")
open(ROOT + "include/hw/core/cpu.h", "w").write(s)

sub("tcg/i386/tcg-target.c.inc", [
("""static void tcg_out_sib_offset(TCGContext *s, int r, int rm, int index,
                               int shift, intptr_t offset)
{
    int mod, len;

""", """/*
 * TCG_AREG0 points this many bytes into CPUArchState, so that more of what is
 * in front of it and at its start can be reached with an offset of one byte.
 */
#define AREG0_BIAS  32

static void tcg_out_sib_offset(TCGContext *s, int r, int rm, int index,
                               int shift, intptr_t offset)
{
    int mod, len;

    tcg_debug_assert(index != TCG_AREG0);
    if (rm == TCG_AREG0) {
        offset -= AREG0_BIAS;
    }
"""),
("""    if (arg == ret) {
        return true;
    }
    switch (type) {
    case TCG_TYPE_I64:
        rexw = P_REXW;
        /* fallthru */
    case TCG_TYPE_I32:
        if (ret < 16) {
            if (arg < 16) {
""", """    if (arg == ret) {
        return true;
    }
    if (arg == TCG_AREG0 || ret == TCG_AREG0) {
        tcg_debug_assert(type == TCG_TYPE_PTR && (arg | ret) < 16);
        tcg_out_opc(s, OPC_LEA + P_REXW, ret, arg, 0);
        tcg_out_sib_offset(s, ret, arg, -1, 0, ret == TCG_AREG0 ? AREG0_BIAS : 0);
        return true;
    }
    switch (type) {
    case TCG_TYPE_I64:
        rexw = P_REXW;
        /* fallthru */
    case TCG_TYPE_I32:
        if (ret < 16) {
            if (arg < 16) {
"""),
("""            if (const_a2) {
                c3 = a2, a2 = -1;
            } else if (a0 == a2) {
""", """            if (const_a2) {
                c3 = a2, a2 = -1;
            } else if (a2 == TCG_AREG0) {
                a2 = a1, a1 = TCG_AREG0;
            } else if (a0 == a2 && a1 != TCG_AREG0) {
"""),
])
# In the version with internal checks: no other operation may use the register as a number.
sub("tcg/tcg.c", [
("""    /* emit instruction */
    switch (op->opc) {
    case INDEX_op_ext8s_i32:
""", """#if defined(CONFIG_DEBUG_TCG) && defined(__x86_64__)
    for (k = nb_oargs; k < nb_oargs + nb_iargs; k++) {
        if (!const_args[k] && arg_temp(op->args[k])->kind == TEMP_FIXED) {
            switch (op->opc) {
            case INDEX_op_add_i64:
            case INDEX_op_ld8u_i32: case INDEX_op_ld8s_i32:
            case INDEX_op_ld16u_i32: case INDEX_op_ld16s_i32:
            case INDEX_op_ld_i32:
            case INDEX_op_ld8u_i64: case INDEX_op_ld8s_i64:
            case INDEX_op_ld16u_i64: case INDEX_op_ld16s_i64:
            case INDEX_op_ld32u_i64: case INDEX_op_ld32s_i64:
            case INDEX_op_ld_i64:
            case INDEX_op_ld_vec: case INDEX_op_dupm_vec:
                break;
            case INDEX_op_st8_i32: case INDEX_op_st16_i32:
            case INDEX_op_st_i32:
            case INDEX_op_st8_i64: case INDEX_op_st16_i64:
            case INDEX_op_st32_i64: case INDEX_op_st_i64:
            case INDEX_op_st_vec:
                if (k == nb_oargs + 1) {
                    break;
                }
                /* fall through */
            default:
                error_report("env is an operand of %s", tcg_op_defs[op->opc].name);
                g_assert_not_reached();
            }
        }
    }
#endif
    /* emit instruction */
    switch (op->opc) {
    case INDEX_op_ext8s_i32:
"""),
])
