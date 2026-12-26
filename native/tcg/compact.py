#!/usr/bin/env python3
"""Step 4 (after layout.py): short offsets for the most used CPU fields, conditional jumps that go straight to the next block."""
import sys,re
T=sys.argv[1]
def R(p,pairs):
    p=T+"/"+p; s=open(p).read()
    for a,b in pairs:
        assert s.count(a)==1,(p,s.count(a),a[:120]); s=s.replace(a,b)
    open(p,"w").write(s)

R("target/i386/cpu.h",[
("""typedef struct CPUArchState {
    /* standard registers */
    target_ulong regs[CPU_NB_REGS];
    target_ulong eip;
    target_ulong eflags; /* eflags register. During CPU emulation, CC
                        flags and DF are set to zero because they are
                        stored elsewhere */

    /* emulator internal eflags handling */
    target_ulong cc_dst;
    target_ulong cc_src;
    target_ulong cc_src2;
    uint32_t cc_op;
    int32_t df; /* D flag : 1 if D = 0, -1 if D = 1 */
""","""typedef struct CPUArchState {
    /*
     * Generated code uses these all the time.  With an offset below 128 the
     * instructions are three bytes shorter.
     */
    target_ulong eip;

    /* emulator internal eflags handling */
    target_ulong cc_dst;
    target_ulong cc_src;
    uint32_t cc_op;
    int32_t df; /* D flag : 1 if D = 0, -1 if D = 1 */

    /* standard registers */
    target_ulong regs[CPU_NB_REGS];

    target_ulong cc_src2;
    target_ulong eflags; /* eflags register. During CPU emulation, CC
                        flags and DF are set to zero because they are
                        stored elsewhere */
"""),
])
# the TLB of mmu_idx 0 is the closest one
p=T+"/accel/tcg/cputlb.c"; s=open(p).read()
s,n=re.subn(r"tlb(\.|->)f\[([\w>-]+)\]",r"tlb\1f[TLB_F(\2)]",s); assert n>10,n
open(p,"w").write(s)
R("include/hw/core/cpu.h",[
("""    CPUTLBDescFast f[NB_MMU_MODES];
#endif
} CPUTLB;
""","""    /* In reverse order, so that the first ones have the shortest offsets. */
    CPUTLBDescFast f[NB_MMU_MODES];
#endif
} CPUTLB;
#define TLB_F(mmu_idx) (NB_MMU_MODES - 1 - (mmu_idx))
"""),
])
R("tcg/tcg.c",[
("    return (offsetof(CPUNegativeOffsetState, tlb.f[which]) -\n","    return (offsetof(CPUNegativeOffsetState, tlb.f[TLB_F(which)]) -\n"),
("""        default:
            /* Sanity check that we've not introduced any unhandled opcodes. */
""","""        case INDEX_op_brcond_i32:
        case INDEX_op_brcond_i64:
            tcg_find_linked_goto_tb(op);
            /* fall through */
        default:
            /* Sanity check that we've not introduced any unhandled opcodes. */
"""),
("""int tcg_gen_code(TCGContext *s, TranslationBlock *tb, uint64_t pc_start)
{
""","""/*
 * If the only thing at the target of this branch is a goto_tb, then the
 * branch itself can be linked to the next TB.
 */
static void tcg_find_linked_goto_tb(TCGOp *op)
{
    TCGLabel *l = arg_label(op->args[3]);
    TCGLabelUse *use = QSIMPLEQ_FIRST(&l->branches);

    if (l->has_value || !use || QSIMPLEQ_NEXT(use, next)) {
        return;
    }
    for (int i = 0; i < 20; i++) {
        op = QTAILQ_NEXT(op, link);
        if (!op) {
            return;
        }
        if (op->opc == INDEX_op_set_label && arg_label(op->args[0]) == l) {
            TCGOp *prev = QTAILQ_PREV(op, link);

            /* Not if the code before the label goes on there (LOOPNE). */
            if (!(tcg_op_defs[prev->opc].flags & TCG_OPF_BB_EXIT) &&
                prev->opc != INDEX_op_br) {
                return;
            }
            op = QTAILQ_NEXT(op, link);
            if (op && op->opc == INDEX_op_goto_tb) {
                l->goto_tb = op->args[0] + 1;
            }
            return;
        }
    }
}

int tcg_gen_code(TCGContext *s, TranslationBlock *tb, uint64_t pc_start)
{
"""),
("""    s->in_cold = false;
    s->data_gen_ptr = NULL;
""","""    s->in_cold = false;
    s->linked_goto_tb = 0;
    s->data_gen_ptr = NULL;
"""),
])
R("include/tcg/tcg.h",[
("""    bool has_value;
    uint16_t id;
    union {
""","""    bool has_value;
    uint8_t goto_tb;    /* see tcg_find_linked_goto_tb() */
    uint16_t id;
    union {
"""),
("""    bool in_cold;
""","""    bool in_cold;
    uint8_t linked_goto_tb;
"""),
])
R("tcg/i386/tcg-target.c.inc",[
("""static void tcg_out_jxx(TCGContext *s, int opc, TCGLabel *l, bool small)
{
    int32_t val, val1;

""","""/*
 * The displacement of a jump that gets patched must not cross an aligned
 * quadword.  Return how many bytes are missing in front of it.
 */
static int tcg_jmp_patch_gap(tcg_insn_unit *disp)
{
    int ofs = (uintptr_t)disp & 7;

    return ofs > 4 ? 8 - ofs : 0;
}

static void tcg_out_jxx(TCGContext *s, int opc, TCGLabel *l, bool small)
{
    int32_t val, val1;

    if (l->goto_tb && opc != -1 && !small && !l->has_value) {
        /* This is the jump to the next TB, see tcg_out_goto_tb() */
        for (int i = tcg_jmp_patch_gap(s->code_ptr + 2); i > 0; i--) {
            tcg_out8(s, 0x2e);  /* a prefix without effect */
        }
        tcg_out_opc(s, OPC_JCC_long + opc, 0, 0, 0);
        set_jmp_insn_offset(s, l->goto_tb - 1);
        tcg_out32(s, 0);
        s->linked_goto_tb |= 1 << (l->goto_tb - 1);
        return;
    }

"""),
("""    int gap = QEMU_ALIGN_PTR_UP(s->code_ptr + 1, 4) - s->code_ptr;
    if (gap != 1) {
        tcg_out_nopn(s, gap - 1);
    }
""","""    int gap;

    if (s->linked_goto_tb & (1 << which)) {
        /* The conditional jump to here goes to the next TB directly. */
        tcg_out_section(s, true);
        set_jmp_reset_offset(s, which);
        return;
    }
    gap = tcg_jmp_patch_gap(s->code_ptr + 1);
    if (gap) {
        tcg_out_nopn(s, gap);
    }
"""),
])
