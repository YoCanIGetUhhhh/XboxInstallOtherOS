#!/usr/bin/env python3
"""envcmp.py <qemu-src> (after near.py): comparisons with a value of the CPU state read it directly from memory.

The check for interrupts in each loop, and jumps that depend on R8 to R15, were a load, a test and a jump.  If nothing else
needs the value, the load becomes part of the comparison.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("envcmp.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("envcmp: %s OK" % path)


sub("include/tcg/tcg.h", [("""    uint8_t linked_goto_tb;
""", """    uint8_t linked_goto_tb;

    /* The last load from the CPU state, see tcg_env_operand() */
    struct {
        tcg_insn_unit *start, *end;
        intptr_t ofs;
        int reg;
        bool is_64;
    } env_ld;
""")])
sub("tcg/i386/tcg-target.c.inc", [
("""static void tcg_out_ld(TCGContext *s, TCGType type, TCGReg ret,
                       TCGReg arg1, intptr_t arg2)
{
    switch (type) {
    case TCG_TYPE_I32:
""", """static void tcg_out_ld(TCGContext *s, TCGType type, TCGReg ret,
                       TCGReg arg1, intptr_t arg2)
{
    tcg_insn_unit *start = s->code_ptr;

    switch (type) {
    case TCG_TYPE_I32:
"""),
("""        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL,
                                 ret, 0, arg1, arg2);
        break;
    default:
        g_assert_not_reached();
    }
}

""", """        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL,
                                 ret, 0, arg1, arg2);
        break;
    default:
        g_assert_not_reached();
    }
    if (arg1 == TCG_AREG0 && type <= TCG_TYPE_I64) {
        s->env_ld.start = start;
        s->env_ld.end = s->code_ptr;
        s->env_ld.ofs = arg2;
        s->env_ld.reg = ret;
        s->env_ld.is_64 = type == TCG_TYPE_I64;
    }
}

"""),
("""static void tcg_out_brcond(TCGContext *s, int rexw, TCGCond cond,
                           TCGArg arg1, TCGArg arg2, int const_arg2,
                           TCGLabel *label, bool small)
{
    int jcc = tcg_out_cmp(s, cond, arg1, arg2, const_arg2, rexw);
    tcg_out_jxx(s, jcc, label, small);
}
""", """/*
 * If @r was loaded from the CPU state just now and nothing else needs it, take
 * this instruction back: the next one can use the memory.
 */
static bool tcg_env_operand(TCGContext *s, TCGReg r, int rexw)
{
    /* Those that never belong to a register of the guest */
    const TCGRegSet temps = 1u << TCG_REG_EAX | 1u << TCG_REG_ECX | 1u << TCG_REG_EDX |
                            1u << TCG_REG_R10 | 1u << TCG_REG_R11;

    if (s->env_ld.end != s->code_ptr || s->env_ld.reg != r || r >= 16 ||
        !(temps >> r & 1) || s->reg_to_temp[r] || (rexw && !s->env_ld.is_64)) {
        return false;
    }
    s->code_ptr = s->env_ld.start;
    s->env_ld.end = NULL;
    return true;
}

static void tcg_out_brcond(TCGContext *s, int rexw, TCGCond cond,
                           TCGArg arg1, TCGArg arg2, int const_arg2,
                           TCGLabel *label, bool small)
{
    int jcc;

    if (!is_tst_cond(cond) && (!const_arg2 || arg2 == (int32_t)arg2) &&
        (const_arg2 || arg1 != arg2) && tcg_env_operand(s, arg1, rexw)) {
        if (!const_arg2) {
            /* cmp [env + ofs], arg2 */
            tcg_out_modrm_offset(s, 0x01 + (ARITH_CMP << 3) + rexw, arg2,
                                 TCG_AREG0, s->env_ld.ofs);
        } else if (arg2 == (int8_t)arg2) {
            tcg_out_modrm_offset(s, OPC_ARITH_EvIb + rexw, ARITH_CMP, TCG_AREG0, s->env_ld.ofs);
            tcg_out8(s, arg2);
        } else {
            tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_CMP, TCG_AREG0, s->env_ld.ofs);
            tcg_out32(s, arg2);
        }
        jcc = tcg_cond_to_jcc[cond];
    } else if (!is_tst_cond(cond) && !const_arg2 && arg1 != arg2 && tcg_env_operand(s, arg2, rexw)) {
        tcg_out_modrm_offset(s, OPC_ARITH_GvEv + (ARITH_CMP << 3) + rexw, arg1,
                             TCG_AREG0, s->env_ld.ofs);
        jcc = tcg_cond_to_jcc[cond];
    } else {
        jcc = tcg_out_cmp(s, cond, arg1, arg2, const_arg2, rexw);
    }
    tcg_out_jxx(s, jcc, label, small);
}
"""),
])
sub("tcg/tcg.c", [("""    s->linked_goto_tb = 0;
""", """    s->linked_goto_tb = 0;
    s->env_ld.end = NULL;
""")])
