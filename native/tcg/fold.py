#!/usr/bin/env python3
"""fold.py <qemu-src> (after xlink.py): shorter code for addresses, compares and copies.

  - The offset of a memory access goes into the host instruction instead of being added first; base + index * scale is
    one LEA; PUSH and POP change RSP with one addition.
  - CMP + conditional jump compares the operands again instead of testing the difference, so that the difference is not
    needed if nothing else reads the flags; 32-bit operands need no extension.
  - Copies of a guest register that stays in a host register are read from there.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("fold.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("fold: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target-opc.h.inc", [("""DEF(x86_ras_push, 0, 1, 1, TCG_OPF_SIDE_EFFECTS)
""", """DEF(x86_ras_push, 0, 1, 1, TCG_OPF_SIDE_EFFECTS)
/* base + (index << constant) */
DEF(x86_lea, 1, 2, 1, 0)
""")])
sub("include/tcg/tcg-op-common.h", [("""/* Before the jump of a call: exit 1 of the block will go to @ret. */
""", """/* ret = base + (index << shift), for x86 hosts */
void tcg_gen_x86_lea(TCGv_i64 ret, TCGv_i64 base, TCGv_i64 index, int shift);
/* Before the jump of a call: exit 1 of the block will go to @ret. */
""")])
sub("tcg/tcg-op.c", [("""void tcg_gen_push_return(TCGv_i64 ret, int slot)
{
""", """void tcg_gen_x86_lea(TCGv_i64 ret, TCGv_i64 base, TCGv_i64 index, int shift)
{
    tcg_gen_op4(INDEX_op_x86_lea, TCG_TYPE_I64, tcgv_i64_arg(ret),
                tcgv_i64_arg(base), tcgv_i64_arg(index), shift);
}

void tcg_gen_push_return(TCGv_i64 ret, int slot)
{
""")])
sub("include/tcg/tcg.h", [("""    uint32_t ga_epoch;
    uint32_t ga_sym;
    int32_t ga_ofs;
""", """    uint32_t ga_epoch;
    uint32_t ga_sym;
    int32_t ga_ofs;
    /* Maybe another one with this symbol, which is needed anyway */
    struct TCGTemp *ga_base;
""")])
sub("tcg/tcg.c", [
("""    bool own_check;         /* the failed check was not only for this access */
""", """    bool own_check;         /* the failed check was not only for this access */
    int32_t disp;           /* to add to addr_reg */
"""),
("""    ts->ga_sym = s->ga_next_sym;
    ts->ga_ofs = 0;
}
""", """    ts->ga_sym = s->ga_next_sym;
    ts->ga_ofs = 0;
    ts->ga_base = NULL;
}

/* @ts, or another temp from which its value can be made with an offset */
static TCGTemp *ga_find_base(TCGTemp *ts)
{
    TCGTemp *b = ts->ga_base;

    if (b && b->ga_epoch == ts->ga_epoch && b->ga_sym == ts->ga_sym) {
        return b;
    }
    return ts;
}
"""),
("""            ga_need_value(s, ts);
            ots->ga_epoch = s->ga_epoch;
            ots->ga_sym = ts->ga_sym;
            ots->ga_ofs = ts->ga_ofs;
            continue;
""", """            ga_need_value(s, ts);
            if (ots->ga_epoch == s->ga_epoch && ots->ga_sym == ts->ga_sym &&
                !(ts->ga_sym & GA_SYM_32)) {
                /* It has the same symbol already: only change the offset. */
                int64_t d = (int64_t)ts->ga_ofs - ots->ga_ofs;

                if (d == (int32_t)d) {
                    if (d) {
                        TCGOp *n = tcg_op_insert_before(s, op,
                                                        INDEX_op_add_i64, 3);

                        TCGOP_TYPE(n) = TCG_TYPE_I64;
                        n->args[0] = op->args[0];
                        n->args[1] = op->args[0];
                        n->args[2] = temp_arg(
                            tcg_constant_internal(TCG_TYPE_I64, d));
                    }
                    tcg_op_remove(s, op);
                    ots->ga_ofs = ts->ga_ofs;
                    continue;
                }
            }
            ats = ga_find_base(ts);
            ots->ga_epoch = s->ga_epoch;
            ots->ga_sym = ts->ga_sym;
            ots->ga_ofs = ts->ga_ofs;
            ots->ga_base = ots->pinned || ats == ots ? NULL : ats;
            continue;
"""),
("""                if (ts->val == (int32_t)ts->val && ofs == (int32_t)ofs) {
                    ots->ga_epoch = s->ga_epoch;
                    ots->ga_sym = ats->ga_sym;
                    ots->ga_ofs = ofs;
                    continue;
                }
""", """                if (ts->val == (int32_t)ts->val && ofs == (int32_t)ofs) {
                    ts = ga_find_base(ats);
                    ots->ga_epoch = s->ga_epoch;
                    ots->ga_sym = ats->ga_sym;
                    ots->ga_ofs = ofs;
                    ots->ga_base = ots->pinned || ts == ots ? NULL : ts;
                    continue;
                }
"""),
("""                ots->ga_sym = ts->ga_sym | GA_SYM_32;
                ots->ga_ofs = ts->ga_ofs;
                continue;
""", """                ots->ga_sym = ts->ga_sym | GA_SYM_32;
                ots->ga_ofs = ts->ga_ofs;
                ots->ga_base = NULL;
                continue;
"""),
("""            TCGArg data = op->args[0], addr = op->args[!fpu], oi = op->args[2 - fpu];
""", """            TCGArg data = op->args[0], addr = op->args[!fpu], oi = op->args[2 - fpu];
            TCGArg base = addr;     /* what the address is made from */
"""),
("""                can_group = !s->guest_addr32 || (ats->ga_sym & GA_SYM_32);
            }
            if (can_group) {
""", """                can_group = !s->guest_addr32 || (ats->ga_sym & GA_SYM_32);
            }
            if (can_group && !(ats->ga_sym & GA_SYM_32)) {
                TCGTemp *b = ga_find_base(ats);
                int64_t d = (int64_t)ats->ga_ofs - b->ga_ofs;

                if (b != ats && d == (int32_t)d &&
                    !(d & x86_align_mask(s, get_memop(oi)))) {
                    /* The offset is in the upper half of this argument. */
                    base = temp_arg(b);
                    oi |= (uint64_t)d << 32;
                }
            }
            if (can_group) {
"""),
("""                            n->args[0] = addr;
                            n->args[1] = temp_arg(g->dist);
                            n->args[2] = oi;
""", """                            n->args[0] = base;
                            n->args[1] = temp_arg(g->dist);
                            n->args[2] = oi;
"""),
("""                        n->args[0] = data;
                        n->args[1] = addr;
                        n->args[2] = temp_arg(g->dist);
""", """                        n->args[0] = data;
                        n->args[1] = base;
                        n->args[2] = temp_arg(g->dist);
"""),
("""                n->args[2] = addr;
                n->args[3] = oi;
                n->args[4] = ga_range(0, size - 1, !is_ld);
""", """                n->args[2] = base;
                n->args[3] = oi;
                n->args[4] = ga_range(0, size - 1, !is_ld);
"""),
("""                n->args[2] = data;
                n->args[3] = addr;
                n->args[4] = oi;
""", """                n->args[2] = data;
                n->args[3] = base;
                n->args[4] = oi;
"""),
])

s = open(ROOT + "tcg/i386/tcg-target.c.inc").read()


def rep(a, b, n=1):
    global s
    if s.count(a) != n:
        sys.exit("fold.py: tcg-target.c.inc: expected %d match(es), found %d for:\n%s" % (n, s.count(a), a))
    s = s.replace(a, b)


rep("""#define OPC_SHRX        (0xf7 | P_EXT38 | P_SIMDF2)
""", """#define OPC_SHRX        (0xf7 | P_EXT38 | P_SIMDF2)
#define OPC_RORX        (0xf0 | P_EXT3A | P_SIMDF2)
""")
rep("""static void tcg_out_tlb_cmp(TCGContext *s, TCGReg addr, TCGReg g, TCGReg t,
                            MemOpIdx oi, bool wr, int lo, int hi)
{
""", """static void tcg_out_tlb_cmp(TCGContext *s, TCGReg addr, int disp,
                            TCGReg g, TCGReg t,
                            MemOpIdx oi, bool wr, int lo, int hi)
{
""")
rep("""    /* The index fits in 32 bits. */
    if (lo) {
        tcg_out_modrm_offset(s, OPC_LEA, g, addr, lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I32, g, addr);
    }
    tcg_out_shifti(s, SHIFT_SHR, g, s->page_bits - CPU_TLB_ENTRY_BITS);
    tcg_out_modrm_offset(s, OPC_AND_GvEv + P_REXW, g, TCG_AREG0,
                         fast_ofs + offsetof(CPUTLBDescFast, mask));
""", """    /* The index fits in 32 bits. */
    if (disp + lo) {
        tcg_out_modrm_offset(s, OPC_LEA, g, addr, (int32_t)(disp + lo));
        tcg_out_shifti(s, SHIFT_SHR, g, s->page_bits - CPU_TLB_ENTRY_BITS);
    } else if (have_bmi2 && s->tlb_dyn_max_bits <= 20 && g != addr) {
        /* The lower bits of the address end up above the index. */
        tcg_out_vex_modrm(s, OPC_RORX, g, 0, addr);
        tcg_out8(s, s->page_bits - CPU_TLB_ENTRY_BITS);
    } else {
        tcg_out_mov(s, TCG_TYPE_I32, g, addr);
        tcg_out_shifti(s, SHIFT_SHR, g, s->page_bits - CPU_TLB_ENTRY_BITS);
    }
    tcg_out_modrm_offset(s, OPC_AND_GvEv + P_REXW, g, TCG_AREG0,
                         fast_ofs + offsetof(CPUTLBDescFast, mask));
""")
rep("""    if (last) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, t, addr, last);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, t, addr);
    }
    tgen_arithi(s, ARITH_AND + P_REXW, t, (int)(s->page_mask | a_mask), 0);
""", """    if ((int64_t)disp + last) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, t, addr, disp + last);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, t, addr);
    }
    tgen_arithi(s, ARITH_AND + P_REXW, t, (int)(s->page_mask | a_mask), 0);
""")
rep("""static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
""", """static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, int disp, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
""")
rep("""        tcg_out_x86_fpm(s, fpu_insn, addr, g, 0);
""", """        tcg_out_x86_fpm(s, fpu_insn, addr, g, disp);
""")
rep("""                                     data, 0, addr, g, 0, 0);
    } else {
        HostAddress h = { .base = addr, .index = g };

        if (is_ld) {
            tcg_out_qemu_ld_direct(s, data, -1, h, type, opc);
""", """                                     data, 0, addr, g, 0, disp);
    } else {
        HostAddress h = { .base = addr, .index = g, .ofs = disp };

        if (is_ld) {
            tcg_out_qemu_ld_direct(s, data, -1, h, type, opc);
""")
rep("""static void tcg_out_x86_first(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g, TCGReg t,
                              MemOpIdx oi, uint64_t range, bool more, TCGType type, bool is_ld,
                              uint32_t fpu_insn)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
""", """/* The upper half of @oid is an offset for the address, see tcg_group_guest_mem(). */
static void tcg_out_x86_first(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g, TCGReg t,
                              uint64_t oid, uint64_t range, bool more, TCGType type, bool is_ld,
                              uint32_t fpu_insn)
{
    MemOpIdx oi = oid;
    int disp = (int32_t)(oid >> 32);
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
""")
rep("""    l->fpu_insn = fpu_insn;
    l->group = more;
""", """    l->fpu_insn = fpu_insn;
    l->disp = disp;
    l->group = more;
""")
rep("""    tcg_out_tlb_cmp(s, addr, g, t, oi, wr, lo, hi);
    tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld, fpu_insn);
""", """    tcg_out_tlb_cmp(s, addr, disp, g, t, oi, wr, lo, hi);
    tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
""")
rep("""static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
""", """static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             uint64_t oid, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOpIdx oi = oid;
    int disp = (int32_t)(oid >> 32);
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
""")
rep("""    l->fpu_insn = fpu_insn;
    l->group = 2;
""", """    l->fpu_insn = fpu_insn;
    l->disp = disp;
    l->group = 2;
""")
rep("""        tcg_debug_assert(a_mask < 256);
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, addr);
""", """        tcg_debug_assert(a_mask < 256 && !(disp & a_mask));
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, addr);
""")
rep("""    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld, fpu_insn);
""", """    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
""")
rep("""            tcg_out_mov(s, TCG_TYPE_I64, g, l->addr_reg);
            tcg_out_branch(s, 1, x86_check_thunk[r][m][!l->is_ld][k]);
""", """            if (l->disp) {
                tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, l->addr_reg,
                                     l->disp);
            } else {
                tcg_out_mov(s, TCG_TYPE_I64, g, l->addr_reg);
            }
            tcg_out_branch(s, 1, x86_check_thunk[r][m][!l->is_ld][k]);
""")
rep("""            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, g, l->oi, l->type, l->is_ld,
                               l->fpu_insn);
""", """            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, l->disp, g, l->oi, l->type,
                               l->is_ld, l->fpu_insn);
""")
rep("""static void tcg_out_ldst_call_thunk(TCGContext *s, TCGLabelQemuLdst *l,
""", """static void tcg_out_push_addr(TCGContext *s, TCGLabelQemuLdst *l)
{
    tcg_out_push(s, l->addr_reg);
    if (l->disp) {
        /* add qword [rsp], disp */
        bool b = l->disp == (int8_t)l->disp;

        tcg_out_modrm_offset(s, (b ? OPC_ARITH_EvIb : OPC_ARITH_EvIz) + P_REXW,
                             ARITH_ADD, TCG_REG_ESP, 0);
        if (b) {
            tcg_out8(s, l->disp);
        } else {
            tcg_out32(s, l->disp);
        }
    }
}

static void tcg_out_ldst_call_thunk(TCGContext *s, TCGLabelQemuLdst *l,
""")
n = s.count("        tcg_out_push(s, l->addr_reg);\n") + s.count("    tcg_out_push(s, l->addr_reg);\n")
s = s.replace("static void tcg_out_push_addr(TCGContext *s, TCGLabelQemuLdst *l)\n{\n    tcg_out_push(s, l->addr_reg);\n", "@@KEEP@@")
c = s.count("tcg_out_push(s, l->addr_reg);")
if c != 7:
    sys.exit("fold.py: expected 7 pushes of the address, found %d" % c)
s = s.replace("tcg_out_push(s, l->addr_reg);", "tcg_out_push_addr(s, l);")
s = s.replace("@@KEEP@@", "static void tcg_out_push_addr(TCGContext *s, TCGLabelQemuLdst *l)\n{\n    tcg_out_push(s, l->addr_reg);\n")
rep("""    case INDEX_op_x86_ras_push:
        tcg_out_ras_push(s, a0, a1);
        break;
""", """    case INDEX_op_x86_ras_push:
        tcg_out_ras_push(s, a0, a1);
        break;
    case INDEX_op_x86_lea:
        tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, a0, a1, a2, args[3], 0);
        break;
""")
rep("""    case INDEX_op_x86_ras_push:
        return C_O0_I1(r);
""", """    case INDEX_op_x86_ras_push:
        return C_O0_I1(r);
    case INDEX_op_x86_lea:
        return C_O1_I2(r, r, r);
""")
open(ROOT + "tcg/i386/tcg-target.c.inc", "w").write(s)
print("fold: tcg/i386/tcg-target.c.inc OK")

# ---------------------------------------------------------------------------------------------------------------------
# Copies
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/optimize.c", [("""    return a->kind < b->kind ? b : a;
}
static TCGTemp *find_better_copy""" if False else """static TCGTemp *cmp_better_copy(TCGTemp *a, TCGTemp *b)
{
    return a->kind < b->kind ? b : a;
}
""", """static TCGTemp *cmp_better_copy(TCGTemp *a, TCGTemp *b)
{
    if (a->kind == b->kind) {
        /* This one is always in a register. */
        return b->pinned && !a->pinned ? b : a;
    }
    return a->kind < b->kind ? b : a;
}
""")])

# ---------------------------------------------------------------------------------------------------------------------
# Guest instructions
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/tcg/translate.c", [
("""        if (a.scale == 0) {
            ea = cpu_regs[a.index];
        } else {
            tcg_gen_shli_tl(s->A0, cpu_regs[a.index], a.scale);
            ea = s->A0;
        }
        if (a.base >= 0) {
            tcg_gen_add_tl(s->A0, ea, cpu_regs[a.base]);
            ea = s->A0;
        }
""", """#ifdef TARGET_X86_64
        if (a.scale != 0 && a.base >= 0) {
            tcg_gen_x86_lea(s->A0, cpu_regs[a.base], cpu_regs[a.index],
                            a.scale);
            ea = s->A0;
        } else
#endif
        {
            if (a.scale == 0) {
                ea = cpu_regs[a.index];
            } else {
                tcg_gen_shli_tl(s->A0, cpu_regs[a.index], a.scale);
                ea = s->A0;
            }
            if (a.base >= 0) {
                tcg_gen_add_tl(s->A0, ea, cpu_regs[a.base]);
                ea = s->A0;
            }
        }
"""),
("""    } else if (a.disp != 0) {
        tcg_gen_addi_tl(s->A0, ea, a.disp);
        ea = s->A0;
    }

    return ea;
""", """    } else if (a.disp != 0) {
        /* Not in A0: tcg_group_guest_mem() can use the sum without it. */
        TCGv t = tcg_temp_new();

        tcg_gen_addi_tl(t, ea, a.disp);
        ea = t;
    }

    return ea;
"""),
("""static inline void gen_jcc_noeob(DisasContext *s, int b, TCGLabel *l1)
{
    CCPrepare cc = gen_prepare_cc(s, b, NULL);

""", """/*
 * A jump after CMP or SUB: compare the operands, 32-bit ones without extending
 * them.  Then the difference is only needed if something else reads the flags.
 */
static bool gen_jcc_sub(DisasContext *s, int b, TCGLabel *l1)
{
#ifdef TARGET_X86_64
    TCGCond cond;

    switch ((b >> 1) & 7) {
    case JCC_B:
        cond = TCG_COND_LTU;
        break;
    case JCC_Z:
        cond = TCG_COND_EQ;
        break;
    case JCC_BE:
        cond = TCG_COND_LEU;
        break;
    case JCC_L:
        cond = TCG_COND_LT;
        break;
    case JCC_LE:
        cond = TCG_COND_LE;
        break;
    default:
        return false;
    }
    if (b & 1) {
        cond = tcg_invert_cond(cond);
    }
    if (s->cc_op == CC_OP_SUBQ) {
        tcg_gen_brcond_i64(cond, s->cc_srcT, cpu_cc_src, l1);
        return true;
    }
    if (s->cc_op == CC_OP_SUBL) {
        /* The comparison ignores the upper halves. */
        tcg_gen_brcond_i32(cond, temp_tcgv_i32(tcgv_i64_temp(s->cc_srcT)),
                           temp_tcgv_i32(tcgv_i64_temp(cpu_cc_src)), l1);
        return true;
    }
#endif
    return false;
}

static inline void gen_jcc_noeob(DisasContext *s, int b, TCGLabel *l1)
{
    CCPrepare cc;

    if (gen_jcc_sub(s, b, l1)) {
        return;
    }
    cc = gen_prepare_cc(s, b, NULL);

"""),
("""static inline void gen_jcc(DisasContext *s, int b, TCGLabel *l1)
{
    CCPrepare cc = gen_prepare_cc(s, b, NULL);

""", """static inline void gen_jcc(DisasContext *s, int b, TCGLabel *l1)
{
    CCPrepare cc;

    if (s->cc_op == CC_OP_SUBQ || s->cc_op == CC_OP_SUBL) {
        gen_update_cc_op(s);
        if (gen_jcc_sub(s, b, l1)) {
            return;
        }
    }
    cc = gen_prepare_cc(s, b, NULL);

"""),
])
