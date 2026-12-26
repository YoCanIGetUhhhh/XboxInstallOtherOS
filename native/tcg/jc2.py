#!/usr/bin/env python3
"""jc2.py <qemu-src> (after pin.py): the second level of the block lookup without a function call.

A block that is not in the first jump cache is mostly in the second one. The common stub now looks there itself, with
the registers of the guest left where they are. The second level is also larger, so fewer blocks are pushed out.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("jc2.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("jc2: %s OK" % path)


sub("accel/tcg/tb-jmp-cache.h", [
("""#define TB_JC_L2_BITS    13     /* sets with two ways */
""", """#define TB_JC_L2_BITS    15     /* sets with two ways */
#define TB_JC_PAGE_SHIFT 12     /* TARGET_PAGE_BITS, for tcg.c */
"""),
])

sub("accel/tcg/tb-jmp-cache.c", [
("""    CPUJumpCache *jc = qemu_memalign(64, sizeof(*jc));
""", """    /* The stub for goto_pc finds the start from the address of an l1 entry. */
    CPUJumpCache *jc = qemu_memalign(sizeof(jc->l1), sizeof(*jc));

    QEMU_BUILD_BUG_ON(offsetof(CPUJumpCache, l1) != 0);
    assert(TARGET_PAGE_BITS == TB_JC_PAGE_SHIFT);
"""),
("""    if (n > TB_JC_GROUPS / 4) {
""", """    if (n > TB_JC_GROUPS / 2) {
"""),
])

sub("tcg/i386/tcg-target-con-set.h", [
("C_O0_I1(r)\n", "C_O0_I1(r)\nC_O0_I1(c)\n"),
])

sub("tcg/i386/tcg-target.c.inc", [
("""    case INDEX_op_goto_pc:
        return C_O0_I1(r);
""", """    case INDEX_op_goto_pc:
        return C_O0_I1(c);
"""),
("""            TCGReg t = a0 == TCG_REG_EAX ? TCG_REG_ECX : TCG_REG_EAX;

            /* This can be part of a loop: see gen_tb_start() */
""", """            /* Also see tcg_out_goto_pc_miss() */
            TCGReg t = TCG_REG_EAX;

            /* This can be part of a loop: see gen_tb_start() */
"""),
("""            tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
            tcg_out32(s, tcg_pcrel_diff(s, tcg_goto_pc_miss) - 4);

            /* t = tb_jc_l1_hash(pc) << TB_JC_ENTRY_BITS */
""", """            tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
            tcg_out32(s, tcg_pcrel_diff(s, tcg_code_gen_epilogue) - 4);

            /* t = tb_jc_l1_hash(pc) << TB_JC_ENTRY_BITS */
"""),
("""    /* goto_pc comes here if the block is not in the first jump cache. */
    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
""", """    tcg_out_goto_pc_miss(s);
"""),
("""static void tcg_target_qemu_prologue(TCGContext *s)
{
""", """/*
 * goto_pc comes here if the block is not in the first jump cache: RCX is the
 * address, RAX its entry in jc->l1.  Try the second one, as tb_jc_lookup_l2()
 * does.  RAX, RCX, RDX, R8, R10 and R11 are free.
 */
static void tcg_out_goto_pc_miss(TCGContext *s)
{
    const TCGReg pc = TCG_REG_ECX, e1 = TCG_REG_EAX, e2 = TCG_REG_R8;
    const TCGReg t = TCG_REG_EDX, code = TCG_REG_R10, t2 = TCG_REG_R11;
    tcg_insn_unit *found, *slow, *undo;

    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);

    /* e2 = tb_jc_l2_hash(pc) * sizeof(jc->l2[0]) */
    tcg_out_mov(s, TCG_TYPE_I64, e2, pc);
    tcg_out_shifti(s, SHIFT_SHR + P_REXW, e2, TB_JC_PAGE_SHIFT);
    tcg_out_modrm(s, OPC_IMUL_GvEvIz, e2, e2);
    tcg_out32(s, TB_JC_HASH_MUL);
    tcg_out_shifti(s, SHIFT_SHR, e2, 32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS);
    tcg_out_shifti(s, SHIFT_SHL, e2, TB_JC_PAGE_BITS);
    tcg_out_mov(s, TCG_TYPE_I32, t, pc);
    tcg_out_shifti(s, SHIFT_SHR, t, 5);
    tgen_arithr(s, ARITH_XOR, t, pc);
    tgen_arithi(s, ARITH_AND, t, (1 << TB_JC_PAGE_BITS) - 1, 0);
    tgen_arithr(s, ARITH_OR, e2, t);
    tcg_out_shifti(s, SHIFT_SHL, e2, TB_JC_ENTRY_BITS + 1);
    /* + jc->l2 */
    tcg_out_mov(s, TCG_TYPE_I64, t, e1);
    tgen_arithi(s, ARITH_AND + P_REXW, t,
                -(1 << (TB_JC_L1_BITS + TB_JC_ENTRY_BITS)), 0);
    tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, e2, t, e2, 0,
                             offsetof(CPUJumpCache, l2));

    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, pc, e2,
                         offsetof(TBJumpEntry, pc));
    tcg_out_opc(s, OPC_JCC_short + JCC_JE, 0, 0, 0);
    found = s->code_ptr++;
    tgen_arithi(s, ARITH_ADD + P_REXW, e2, sizeof(TBJumpEntry), 0);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, pc, e2,
                         offsetof(TBJumpEntry, pc));
    tcg_out_opc(s, OPC_JCC_short + JCC_JNE, 0, 0, 0);
    slow = s->code_ptr++;
    tcg_patch8(found, s->code_ptr - found - 1);

    tcg_out_ld(s, TCG_TYPE_PTR, code, e2, offsetof(TBJumpEntry, code));
    tcg_out_st(s, TCG_TYPE_PTR, pc, e1, offsetof(TBJumpEntry, pc));
    tcg_out_mov(s, TCG_TYPE_PTR, t2, code);
    /* A memory barrier: tb_jc_invalidate() removes from l2 first. */
    tcg_out_modrm_offset(s, OPC_XCHG_EvGv + P_REXW, t2, e1,
                         offsetof(TBJumpEntry, code));
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, code, e2,
                         offsetof(TBJumpEntry, code));
    tcg_out_opc(s, OPC_JCC_short + JCC_JNE, 0, 0, 0);
    undo = s->code_ptr++;
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, code);

    tcg_patch8(undo, s->code_ptr - undo - 1);
    tcg_out_movi(s, TCG_TYPE_PTR, t2, (uintptr_t)tcg_code_gen_epilogue);
    tcg_out_st(s, TCG_TYPE_PTR, t2, e1, offsetof(TBJumpEntry, code));

    tcg_patch8(slow, s->code_ptr - slow - 1);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
}

static void tcg_target_qemu_prologue(TCGContext *s)
{
"""),
])
