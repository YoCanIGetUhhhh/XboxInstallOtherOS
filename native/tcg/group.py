#!/usr/bin/env python3
"""group.py <qemu-src> (after pin.py): memory accesses close to each other share one address check.

Before every memory access, generated code looks up the page in a table (ten instructions). Compiled programs access
several fields of one object or stack frame in a row, that is the same base register with different offsets. Here the
first access of such a group checks the whole range at once and leaves the distance between guest and host address in a
register; the others only test that this worked. If it did not (the range crosses a page, a clean page that will be
written, page not in the table), each access of the group makes its own check, out of line.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("group.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("group: %s OK" % path)


s = open(ROOT + "tcg/i386/tcg-target-opc.h.inc").read()
s += r'''
/*
 * Guest memory accesses in their final form, see tcg_group_guest_mem().
 * The first of a group:   outputs: distance to the host address, scratch, [data]; inputs: [data,] address;
 *                         constants: MemOpIdx, range
 * The others of a group:  outputs: [data]; inputs: [data,] address, distance; constant: MemOpIdx
 */
DEF(x86_ld, 3, 1, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_st, 2, 2, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_ldv, 3, 1, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_stv, 2, 2, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_ld_next, 1, 2, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_st_next, 0, 3, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_ldv_next, 1, 2, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_stv_next, 0, 3, 1, TCG_OPF_SIDE_EFFECTS)
'''
open(ROOT + "tcg/i386/tcg-target-opc.h.inc", "w").write(s)

sub("tcg/i386/tcg-target-con-set.h", [
("C_N1_I2(r, r, r)\n", "C_N1_I2(r, r, r)\nC_N2_I2(r, r, r, r)\nC_N2_I2(r, r, x, r)\nC_N2_O1_I1(r, r, r, r)\nC_N2_O1_I1(r, r, x, r)\n"),
("C_O0_I2(x, r)\n", "C_O0_I2(x, r)\nC_O0_I3(r, r, r)\nC_O0_I3(x, r, r)\n"),
("C_O1_I2(x, x, x)\n", "C_O1_I2(x, x, x)\nC_O1_I2(r, r, r)\nC_O1_I2(x, r, r)\n"),
])

sub("tcg/i386/tcg-target-has.h", [(
"""#define TCG_TARGET_HAS_qemu_ldst_i128 \\
    (TCG_TARGET_REG_BITS == 64 && (cpuinfo & CPUINFO_ATOMIC_VMOVDQA))
""",
"""/* Not needed any more: vectors have their own operations. */
#define TCG_TARGET_HAS_qemu_ldst_i128   0
""")])

sub("include/tcg/tcg.h", [
("""    TCGRegSet output_pref[2];
""",
"""    TCGRegSet output_pref[3];
"""),
("""    unsigned int pinned:1;
    TCGReg pin_reg:8;
""",
"""    unsigned int pinned:1;
    TCGReg pin_reg:8;
    /* For tcg_group_guest_mem(): the value is that of @ga_sym plus @ga_ofs */
    uint32_t ga_epoch;
    uint32_t ga_sym;
    int32_t ga_ofs;
"""),
("""    TCGRegSet pin_regs;
    TCGRegSet pin_dirty;
""",
"""    /* For tcg_group_guest_mem() */
    uint32_t ga_epoch;
    uint32_t ga_next_sym;
    bool guest_addr32;          /* guest addresses wrap at 32 bits */

    TCGRegSet pin_regs;
    TCGRegSet pin_dirty;
"""),
])

s = open(ROOT + "tcg/tcg.c").read()


def rep(a, b, n=1):
    global s
    if s.count(a) != n:
        sys.exit("group.py: tcg/tcg.c: expected %d match(es), found %d for:\n%s" % (n, s.count(a), a))
    s = s.replace(a, b)


rep("""#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) C_PFX6(c_n1_o1_i4_, O1, O2, I1, I2, I3, I4),
""", """#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) C_PFX6(c_n1_o1_i4_, O1, O2, I1, I2, I3, I4),
#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2),
#define C_N2_O1_I1(O1, O2, O3, I1)      C_PFX4(c_n2_o1_i1_, O1, O2, O3, I1),
""")
rep("""#undef C_N1_O1_I4
""", """#undef C_N1_O1_I4
#undef C_N2_I2
#undef C_N2_O1_I1
""", 2)
rep("""#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) { 2, 4, { "&" #O1, #O2, #I1, #I2, #I3, #I4 } },
""", """#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) { 2, 4, { "&" #O1, #O2, #I1, #I2, #I3, #I4 } },
#define C_N2_I2(O1, O2, I1, I2)         { 2, 2, { "&" #O1, "&" #O2, #I1, #I2 } },
#define C_N2_O1_I1(O1, O2, O3, I1)      { 3, 1, { "&" #O1, "&" #O2, #O3, #I1 } },
""")
rep("""#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) C_PFX6(c_n1_o1_i4_, O1, O2, I1, I2, I3, I4)
""", """#define C_N1_O1_I4(O1, O2, I1, I2, I3, I4) C_PFX6(c_n1_o1_i4_, O1, O2, I1, I2, I3, I4)
#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2)
#define C_N2_O1_I1(O1, O2, O3, I1)      C_PFX4(c_n2_o1_i1_, O1, O2, O3, I1)
""")
rep("""struct TCGLabelQemuLdst {
    bool is_ld;             /* qemu_ld: true, qemu_st: false */
""", """struct TCGLabelQemuLdst {
    bool is_ld;             /* qemu_ld: true, qemu_st: false */
    /* For tcg_group_guest_mem() */
    uint8_t group;          /* 1: other accesses follow, 2: this is such */
    bool own_check;         /* the failed check was not only for this access */
    TCGReg dist_reg;
""")
rep("""    reachable_code_pass(s);
    liveness_pass_0(s);
""", """    reachable_code_pass(s);
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
    if (tcg_use_softmmu) {
        tcg_group_guest_mem(s);
    }
#endif
    liveness_pass_0(s);
""")
a = """/*
 * Liveness analysis: Verify the lifetime of TEMP_TB, and reduce
 * to TEMP_EBB, if possible.
 */
"""
rep(a, r'''#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
/* The whole range that one check covers.  The check fails if it crosses a page. */
#define GA_MAX_SPAN     512
#define GA_MAX_GROUPS   6
/* In ga_sym: the sum has been truncated to 32 bits */
#define GA_SYM_32       0x80000000u

typedef struct {
    uint32_t sym;
    int32_t ofs;            /* of the first access */
    int lo, hi;             /* first and last byte, relative to @ofs */
    unsigned mmu_idx;
    TCGOp *first;
    TCGTemp *dist;
} GAGroup;

static void ga_new_value(TCGContext *s, TCGTemp *ts)
{
    ts->ga_epoch = s->ga_epoch;
    s->ga_next_sym = (s->ga_next_sym + 1) & ~GA_SYM_32;
    ts->ga_sym = s->ga_next_sym;
    ts->ga_ofs = 0;
}

static void ga_need_value(TCGContext *s, TCGTemp *ts)
{
    if (ts->ga_epoch != s->ga_epoch) {
        ga_new_value(s, ts);
    }
}

/* The constant of the first access: the range, and whether there is a store. */
static inline TCGArg ga_range(int lo, int hi, bool wr)
{
    return (uint16_t)lo | (uint32_t)(uint16_t)hi << 16 | (uint64_t)wr << 32;
}

static TCGTemp *ga_new_temp(void)
{
    return tcg_temp_new_internal(TCG_TYPE_I64, TEMP_EBB);
}

/*
 * Convert all guest memory accesses to x86_ld etc., and find those whose
 * addresses differ from an earlier one only by a constant.
 */
static void __attribute__((noinline))
tcg_group_guest_mem(TCGContext *s)
{
    GAGroup groups[GA_MAX_GROUPS];
    int nb_groups = 0, next_victim = 0;
    TCGTemp *unused_dist = NULL, *scratch = NULL;
    TCGOp *op, *op_next;

    s->ga_epoch++;
    QTAILQ_FOREACH_SAFE(op, &s->ops, link, op_next) {
        const TCGOpDef *def = &tcg_op_defs[op->opc];
        TCGOpcode first_opc, next_opc;
        TCGTemp *ts, *ots, *ats;
        bool is_ld;

        switch (op->opc) {
        case INDEX_op_insn_start:
        case INDEX_op_mb:
            continue;

        case INDEX_op_call:
            {
                int flags = tcg_call_flags(op);

                if (!(flags & (TCG_CALL_NO_WRITE_GLOBALS |
                               TCG_CALL_NO_READ_GLOBALS))) {
                    /* It can change registers, or even flush the TLB. */
                    s->ga_epoch++;
                    nb_groups = 0;
                }
                for (int i = 0; i < TCGOP_CALLO(op); i++) {
                    ga_new_value(s, arg_temp(op->args[i]));
                }
            }
            continue;

        case INDEX_op_mov_i64:
            ts = arg_temp(op->args[1]);
            ots = arg_temp(op->args[0]);
            if (ts->kind == TEMP_CONST) {
                ga_new_value(s, ots);
                continue;
            }
            ga_need_value(s, ts);
            ots->ga_epoch = s->ga_epoch;
            ots->ga_sym = ts->ga_sym;
            ots->ga_ofs = ts->ga_ofs;
            continue;

        case INDEX_op_add_i64:
        case INDEX_op_sub_i64:
            ts = arg_temp(op->args[2]);
            ots = arg_temp(op->args[0]);
            ats = arg_temp(op->args[1]);
            if (ts->kind == TEMP_CONST && ats->kind != TEMP_CONST) {
                int64_t ofs;

                ga_need_value(s, ats);
                ofs = op->opc == INDEX_op_add_i64 ? ats->ga_ofs + ts->val
                                                  : ats->ga_ofs - ts->val;
                if (ts->val == (int32_t)ts->val && ofs == (int32_t)ofs) {
                    ots->ga_epoch = s->ga_epoch;
                    ots->ga_sym = ats->ga_sym;
                    ots->ga_ofs = ofs;
                    continue;
                }
            }
            ga_new_value(s, ots);
            continue;

        case INDEX_op_ext32u_i64:
            ts = arg_temp(op->args[1]);
            ots = arg_temp(op->args[0]);
            if (s->guest_addr32 && ts->kind != TEMP_CONST) {
                /*
                 * If the distance of two addresses is not the difference
                 * of their offsets because one has wrapped, the check of the
                 * range fails: the range is not truncated.
                 */
                ga_need_value(s, ts);
                ots->ga_epoch = s->ga_epoch;
                ots->ga_sym = ts->ga_sym | GA_SYM_32;
                ots->ga_ofs = ts->ga_ofs;
                continue;
            }
            ga_new_value(s, ots);
            continue;

        case INDEX_op_qemu_ld_i32:
        case INDEX_op_qemu_ld_i64:
            first_opc = INDEX_op_x86_ld;
            next_opc = INDEX_op_x86_ld_next;
            is_ld = true;
            break;
        case INDEX_op_qemu_st_i32:
        case INDEX_op_qemu_st_i64:
            first_opc = INDEX_op_x86_st;
            next_opc = INDEX_op_x86_st_next;
            is_ld = false;
            break;
        case INDEX_op_x86_guest_ld_vec:
            first_opc = INDEX_op_x86_ldv;
            next_opc = INDEX_op_x86_ldv_next;
            is_ld = true;
            break;
        case INDEX_op_x86_guest_st_vec:
            first_opc = INDEX_op_x86_stv;
            next_opc = INDEX_op_x86_stv_next;
            is_ld = false;
            break;

        default:
            if (def->flags & (TCG_OPF_BB_END | TCG_OPF_BB_EXIT) &&
                !(def->flags & TCG_OPF_COND_BRANCH)) {
                s->ga_epoch++;
                nb_groups = 0;
                continue;
            }
            for (int i = 0; i < def->nb_oargs; i++) {
                ga_new_value(s, arg_temp(op->args[i]));
            }
            continue;
        }

        /* A memory access */
        {
            TCGArg data = op->args[0], addr = op->args[1], oi = op->args[2];
            int size = memop_size(get_memop(oi));
            unsigned mmu_idx = get_mmuidx(oi);
            GAGroup *g = NULL;
            TCGOp *n;
            int i, ofs, lo, hi;
            bool can_group;

            ats = arg_temp(addr);
            can_group = ats->kind != TEMP_CONST;
            if (can_group) {
                ga_need_value(s, ats);
                can_group = !s->guest_addr32 || (ats->ga_sym & GA_SYM_32);
            }
            if (can_group) {
                for (i = 0; i < nb_groups; i++) {
                    if (groups[i].sym == ats->ga_sym &&
                        groups[i].mmu_idx == mmu_idx) {
                        g = &groups[i];
                        break;
                    }
                }
            }
            if (g) {
                int64_t d = (int64_t)ats->ga_ofs - g->ofs;

                if (d > -GA_MAX_SPAN && d < GA_MAX_SPAN) {
                    ofs = d;
                    lo = MIN(g->lo, ofs);
                    hi = MAX(g->hi, ofs + size - 1);
                    if (hi - lo < GA_MAX_SPAN) {
                        TCGOp *f = g->first;
                        int nr = tcg_op_defs[f->opc].nb_oargs +
                                 tcg_op_defs[f->opc].nb_iargs + 1;
                        bool wr = !is_ld || (f->args[nr] >> 32);

                        g->lo = lo;
                        g->hi = hi;
                        if (!g->dist) {
                            g->dist = ga_new_temp();
                            f->args[0] = temp_arg(g->dist);
                        }
                        f->args[nr] = ga_range(lo, hi, wr);

                        n = tcg_op_insert_before(s, op, next_opc, 4);
                        TCGOP_TYPE(n) = TCGOP_TYPE(op);
                        n->args[0] = data;
                        n->args[1] = addr;
                        n->args[2] = temp_arg(g->dist);
                        n->args[3] = oi;
                        goto converted;
                    }
                }
            } else if (can_group) {
                if (nb_groups < GA_MAX_GROUPS) {
                    g = &groups[nb_groups++];
                } else {
                    g = &groups[next_victim++ % GA_MAX_GROUPS];
                }
            }

            /* The first of a new group, or alone */
            if (!scratch) {
                scratch = ga_new_temp();
                unused_dist = ga_new_temp();
            }
            n = tcg_op_insert_before(s, op, first_opc, 6);
            TCGOP_TYPE(n) = TCGOP_TYPE(op);
            n->args[0] = temp_arg(unused_dist);
            n->args[1] = temp_arg(scratch);
            n->args[2] = data;
            n->args[3] = addr;
            n->args[4] = oi;
            n->args[5] = ga_range(0, size - 1, !is_ld);
            if (g) {
                g->sym = ats->ga_sym;
                g->ofs = ats->ga_ofs;
                g->lo = 0;
                g->hi = size - 1;
                g->mmu_idx = mmu_idx;
                g->first = n;
                g->dist = NULL;
            }

        converted:
            if (is_ld) {
                ga_new_value(s, arg_temp(data));
            }
            tcg_op_remove(s, op);
        }
    }
}
#endif

''' + a)
open(ROOT + "tcg/tcg.c", "w").write(s)
print("group: tcg/tcg.c OK")

# ---------------------------------------------------------------------------------------------------------------------
# x86-64 backend
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""    tcg_regset_set_reg(s->reserved_regs, TCG_REG_L0);
    tcg_regset_set_reg(s->reserved_regs, TCG_REG_L1);
""",
"""    /* L0 and L1 are not reserved: memory accesses have scratch outputs. */
"""),
("""static void tcg_out_x86_guest_vec(TCGContext *s, TCGReg data, TCGReg addr, MemOpIdx oi, bool is_ld)
{
""",
r"""/*
 * Compare the page of [@addr + @lo, @addr + @hi] with its TLB entry, and the
 * alignment of @addr.  "Not equal" means that it is not there, and @g is the
 * address of the entry.
 */
static unsigned x86_align_mask(TCGContext *s, MemOp opc)
{
    return (1u << atom_and_align_for_opc(s, opc, MO_ATOM_IFALIGN, true).align) - 1;
}

static void tcg_out_tlb_cmp(TCGContext *s, TCGReg addr, TCGReg g, TCGReg t,
                            MemOpIdx oi, bool wr, int lo, int hi)
{
    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int fast_ofs = tlb_mask_table_ofs(s, get_mmuidx(oi));
    int last = hi & ~a_mask;

    /* The index fits in 32 bits. */
    if (lo) {
        tcg_out_modrm_offset(s, OPC_LEA, g, addr, lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I32, g, addr);
    }
    tcg_out_shifti(s, SHIFT_SHR, g, s->page_bits - CPU_TLB_ENTRY_BITS);
    tcg_out_modrm_offset(s, OPC_AND_GvEv + P_REXW, g, TCG_AREG0,
                         fast_ofs + offsetof(CPUTLBDescFast, mask));
    tcg_out_modrm_offset(s, OPC_ADD_GvEv + P_REXW, g, TCG_AREG0,
                         fast_ofs + offsetof(CPUTLBDescFast, table));
    if (last) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, t, addr, last);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, t, addr);
    }
    tgen_arithi(s, ARITH_AND + P_REXW, t, (int)(s->page_mask | a_mask), 0);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, g,
                         wr ? offsetof(CPUTLBEntry, addr_write)
                            : offsetof(CPUTLBEntry, addr_read));
}

/* The access itself: @g is the distance from the guest to the host address. */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld)
{
    MemOp opc = get_memop(oi);

    if (data >= TCG_REG_XMM0) {
        static const int ld_insn[] = {
            OPC_MOVD_VyEy, OPC_MOVQ_VqWq, OPC_MOVDQU_VxWx,
            OPC_MOVDQU_VxWx | P_VEXL
        };
        static const int st_insn[] = {
            OPC_MOVD_EyVy, OPC_MOVQ_WqVq, OPC_MOVDQU_WxVx,
            OPC_MOVDQU_WxVx | P_VEXL
        };
        int size = (opc & MO_SIZE) - MO_32;

        tcg_out_vex_modrm_sib_offset(s, is_ld ? ld_insn[size] : st_insn[size],
                                     data, 0, addr, g, 0, 0);
    } else {
        HostAddress h = { .base = addr, .index = g };

        if (is_ld) {
            tcg_out_qemu_ld_direct(s, data, -1, h, type, opc);
        } else {
            tcg_out_qemu_st_direct(s, data, -1, h, opc);
        }
    }
}

static void tcg_out_jcc_slow(TCGContext *s, TCGLabelQemuLdst *l, int n, int jcc)
{
    tcg_out_opc(s, OPC_JCC_long + jcc, 0, 0, 0);
    l->label_ptr[n] = s->code_ptr;
    s->code_ptr += 4;
}

static TCGLabelQemuLdst *tcg_out_x86_ldst(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                                          MemOpIdx oi, TCGType type, bool is_ld)
{
    TCGLabelQemuLdst *l = new_ldst_label(s);

    l->is_ld = is_ld;
    l->oi = oi;
    l->type = type;
    l->addr_reg = addr;
    l->datalo_reg = data;
    l->datahi_reg = -1;
    l->dist_reg = g;
    return l;
}

static void tcg_out_x86_first(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g, TCGReg t,
                              MemOpIdx oi, uint64_t range, bool more, TCGType type, bool is_ld)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
    int lo = (int16_t)range, hi = (int16_t)(range >> 16);
    bool wr = range >> 32;

    l->group = more;
    l->own_check = lo != 0 || hi != memop_size(get_memop(oi)) - 1 || wr == is_ld;
    tcg_out_tlb_cmp(s, addr, g, t, oi, wr, lo, hi);
    tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             MemOpIdx oi, TCGType type, bool is_ld)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
    unsigned a_mask = x86_align_mask(s, get_memop(oi));

    l->group = 2;
    l->own_check = true;
    /* The distance is 0 if the check of the first access failed. */
    tcg_out_modrm(s, OPC_TESTL + P_REXW, g, g);
    tcg_out_jcc_slow(s, l, 0, JCC_JE);
    if (a_mask) {
        tcg_debug_assert(a_mask < 256);
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, addr);
        tcg_out8(s, a_mask);
        tcg_out_jcc_slow(s, l, 1, JCC_JNE);
    }
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

/*
 * Checks for one access, called by the cold part of accesses in groups.
 * @g is the guest address; if the zero flag is set on return, it has become
 * the distance to the host address.  All other registers are preserved.
 */
#define X86_CHECK_REGS      6
#define X86_CHECK_MMU_IDX   8
#define X86_CHECK_KINDS     8       /* 1 to 32 bytes; 16 and 32 bytes, aligned */
static const TCGReg x86_check_regs[X86_CHECK_REGS] = {
    TCG_REG_RAX, TCG_REG_RCX, TCG_REG_RDX, TCG_REG_R8, TCG_REG_R10, TCG_REG_R11
};
static const tcg_insn_unit *
x86_check_thunk[X86_CHECK_REGS][X86_CHECK_MMU_IDX][2][X86_CHECK_KINDS];

static void tcg_out_x86_check_thunks(TCGContext *s)
{
    for (int r = 0; r < X86_CHECK_REGS; r++) {
        TCGReg g = x86_check_regs[r], t = x86_check_regs[r == 0];

        for (int m = 0; m < X86_CHECK_MMU_IDX; m++) {
            int fast_ofs = tlb_mask_table_ofs(s, m);

            for (int wr = 0; wr < 2; wr++) {
                for (int k = 0; k < X86_CHECK_KINDS; k++) {
                    int size = 1 << (k < 6 ? k : k - 2);
                    int a_mask = k < 6 ? 0 : size - 1;
                    int last = (size - 1) & ~a_mask;
                    uint8_t *miss;

                    x86_check_thunk[r][m][wr][k] = tcg_splitwx_to_rx(s->code_ptr);
                    tcg_out_push(s, t);
                    if (last) {
                        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, t, g, last);
                    } else {
                        tcg_out_mov(s, TCG_TYPE_I64, t, g);
                    }
                    tgen_arithi(s, ARITH_AND + P_REXW, t, -4096 | a_mask, 0);
                    tcg_out_shifti(s, SHIFT_SHR, g, 12 - CPU_TLB_ENTRY_BITS);
                    tcg_out_modrm_offset(s, OPC_AND_GvEv + P_REXW, g, TCG_AREG0,
                                         fast_ofs + offsetof(CPUTLBDescFast, mask));
                    tcg_out_modrm_offset(s, OPC_ADD_GvEv + P_REXW, g, TCG_AREG0,
                                         fast_ofs + offsetof(CPUTLBDescFast, table));
                    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, g,
                                         wr ? offsetof(CPUTLBEntry, addr_write)
                                            : offsetof(CPUTLBEntry, addr_read));
                    tcg_out_pop(s, t);
                    tcg_out8(s, OPC_JCC_short + JCC_JNE);
                    miss = s->code_ptr++;
                    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
                    *miss = s->code_ptr - miss - 1;
                    tcg_out_opc(s, OPC_RET, 0, 0, 0);
                }
            }
        }
    }
}

/*
 * The cold part of an access: a check for it alone if the failed one was for
 * more.  Returns after that has failed as well; the distance is marked as
 * not known for the accesses that follow.
 */
static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg g = l->dist_reg;
    bool keep = l->group && g != l->datalo_reg;

    if (l->own_check) {
        MemOp opc = get_memop(l->oi);
        unsigned a_mask = x86_align_mask(s, opc);
        unsigned m = get_mmuidx(l->oi);
        int k = opc & MO_SIZE, r;

        if (a_mask) {
            k = (k == MO_128 || k == MO_256) &&
                a_mask == memop_size(opc) - 1 ? k + 2 : -1;
        }
        for (r = 0; r < X86_CHECK_REGS && x86_check_regs[r] != g; r++) {
        }
        if (k >= 0 && r < X86_CHECK_REGS && m < X86_CHECK_MMU_IDX) {
            uint8_t *miss;

            tcg_out_mov(s, TCG_TYPE_I64, g, l->addr_reg);
            tcg_out_branch(s, 1, x86_check_thunk[r][m][!l->is_ld][k]);
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
            miss = s->code_ptr++;
            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, g, l->oi, l->type, l->is_ld);
            if (keep) {
                tgen_arithr(s, ARITH_XOR, g, g);
            }
            tcg_out_jmp(s, l->raddr);
            *miss = s->code_ptr - miss - 1;
        }
    }
    if (keep) {
        tgen_arithr(s, ARITH_XOR, g, g);
    }
}

static void tcg_out_x86_guest_vec(TCGContext *s, TCGReg data, TCGReg addr, MemOpIdx oi, bool is_ld)
{
"""),
("""static void tcg_out_ldst_patch_labels(TCGContext *s, TCGLabelQemuLdst *l)
{
""",
"""static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l);

static void tcg_out_ldst_patch_labels(TCGContext *s, TCGLabelQemuLdst *l)
{
"""),
("""    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        tcg_out_move_sp(s, -32);
""",
"""    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        tcg_out_move_sp(s, -32);
"""),
("""    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        if (lo >= TCG_REG_XMM0) {
""",
"""    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        if (lo >= TCG_REG_XMM0) {
"""),
("""static void tcg_out_ldst_thunks(TCGContext *s)
{
""",
"""static void tcg_out_x86_check_thunks(TCGContext *s);

static void tcg_out_ldst_thunks(TCGContext *s)
{
    tcg_out_x86_check_thunks(s);
"""),
("""    case INDEX_op_x86_guest_st_vec:
        tcg_out_x86_guest_vec(s, a0, a1, args[2], false);
        break;
""",
"""    case INDEX_op_x86_guest_st_vec:
        tcg_out_x86_guest_vec(s, a0, a1, args[2], false);
        break;
    case INDEX_op_x86_ld:
    case INDEX_op_x86_ldv:
        tcg_out_x86_first(s, a2, args[3], a0, a1, args[4], args[5], s->ga_more, type, true);
        break;
    case INDEX_op_x86_st:
    case INDEX_op_x86_stv:
        tcg_out_x86_first(s, a2, args[3], a0, a1, args[4], args[5], s->ga_more, type, false);
        break;
    case INDEX_op_x86_ld_next:
    case INDEX_op_x86_ldv_next:
        tcg_out_x86_next(s, a0, a1, a2, args[3], type, true);
        break;
    case INDEX_op_x86_st_next:
    case INDEX_op_x86_stv_next:
        tcg_out_x86_next(s, a0, a1, a2, args[3], type, false);
        break;
"""),
("""    case INDEX_op_x86_guest_st_vec:
        return C_O0_I2(x, r);
""",
"""    case INDEX_op_x86_guest_st_vec:
        return C_O0_I2(x, r);
    case INDEX_op_x86_ld:
        return C_N2_O1_I1(r, r, r, r);
    case INDEX_op_x86_ldv:
        return C_N2_O1_I1(r, r, x, r);
    case INDEX_op_x86_st:
        return C_N2_I2(r, r, r, r);
    case INDEX_op_x86_stv:
        return C_N2_I2(r, r, x, r);
    case INDEX_op_x86_ld_next:
        return C_O1_I2(r, r, r);
    case INDEX_op_x86_ldv_next:
        return C_O1_I2(x, r, r);
    case INDEX_op_x86_st_next:
        return C_O0_I3(r, r, r);
    case INDEX_op_x86_stv_next:
        return C_O0_I3(x, r, r);
"""),
])

s = open(ROOT + "include/tcg/tcg.h").read()
a = "    bool guest_addr32;          /* guest addresses wrap at 32 bits */\n"
assert s.count(a) == 1
s = s.replace(a, a + "    bool ga_more;               /* the current access is the first of a group */\n")
open(ROOT + "include/tcg/tcg.h", "w").write(s)

s = open(ROOT + "tcg/tcg.c").read()
a = """    default:
        if (def->flags & TCG_OPF_VECTOR) {
            tcg_out_vec_op(s, op->opc, TCGOP_TYPE(op) - TCG_TYPE_V64,
"""
assert s.count(a) == 1
s = s.replace(a, """    default:
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
        s->ga_more = !(arg_life & DEAD_ARG);
#endif
        if (def->flags & TCG_OPF_VECTOR) {
            tcg_out_vec_op(s, op->opc, TCGOP_TYPE(op) - TCG_TYPE_V64,
""")
open(ROOT + "tcg/tcg.c", "w").write(s)

sub("target/i386/tcg/translate.c", [(
"""    memset(dc->simd_next, 0, sizeof(dc->simd_next));
""",
"""    memset(dc->simd_next, 0, sizeof(dc->simd_next));
    tcg_ctx->guest_addr32 = !(flags & HF_CS64_MASK);
""")])

sub("tcg/region.c", [(
"""        size = qatomic_read(&s->code_gen_ptr) - s->code_gen_buffer;
        g_assert(size <= s->code_gen_buffer_size);
""",
"""        size = qatomic_read(&s->code_gen_ptr) - s->code_gen_buffer;
        g_assert(size <= s->code_gen_buffer_size);
        /* and the cold part */
        size += qatomic_read(&s->cold_gen_ptr) - (s->code_gen_highwater + TCG_HIGHWATER);
""")])
sub("tcg/tcg-internal.h", [(
"""#define TCG_HOT_SHARE 30
""",
"""#define TCG_HOT_SHARE 24
""")])
