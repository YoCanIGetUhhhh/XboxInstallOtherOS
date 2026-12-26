#!/usr/bin/env python3
"""bail.py <qemu-src> (after near.py, tags.py): only the first access of a group is checked.

Accesses close to each other share one address check, but each of the others still had to look whether that check had
failed: 9 bytes and two instructions for each, a twentieth of all generated code.  Now they are just the access.  If the
range of a group is in two pages, or a page needs the slow path, the current instruction of the guest starts again in
another version of the block that has no groups.  This is like an exception: nothing has happened yet, because the first
access of a group is also the first one of its instruction.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("bail.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("bail: %s OK" % path)


sub("include/exec/translation-block.h", [
("""#define CF_CLUSTER_MASK  0xff000000 /* Top 8 bits are cluster ID */
""", """#define CF_NO_GROUP      0x00080000 /* Check each memory access, see tcg_bail_slot */
#define CF_CLUSTER_MASK  0xff000000 /* Top 8 bits are cluster ID */
"""),
])
sub("include/tcg/tcg.h", [
("""    bool ga_more;               /* the current access is the first of a group */
""", """    bool ga_more;               /* the current access is the first of a group */
    /*
     * If the accesses of a group cannot share a check, the instruction starts
     * again in a block with CF_NO_GROUP: the slot of the jump cache for it, or
     * -1 if there can be no groups in this block.
     */
    int bail_slot;
    uint64_t bail_pc, bail_cc;  /* of the current instruction */
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# The jump cache also has the blocks without groups
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/tb-jmp-cache.h", [
("""extern uint32_t tb_jc_private_flags;
""", """/*
 * Blocks with CF_NO_GROUP are in the same jump cache.  This bit of their pc is
 * inverted, so it is not a possible address.
 */
#define TB_JC_NO_GROUP_BIT  62

static inline vaddr tb_jc_key(const TranslationBlock *tb, vaddr pc)
{
    return tb_cflags(tb) & CF_NO_GROUP ? pc ^ (UINT64_C(1) << TB_JC_NO_GROUP_BIT) : pc;
}

extern uint32_t tb_jc_private_flags;
"""),
])
s = open(ROOT + "accel/tcg/tb-jmp-cache.c").read()
a = s.index("void tb_jc_insert(CPUState *cpu, int slot, vaddr pc, TranslationBlock *tb)")
b = s.index("\n}\n", a)
f = s[a:b]
i = f.index("    e2 = jc->l2[set];")
g = f[i:]
for old, n in (("!= pc", 2), ("== pc", 1), ("->pc, pc)", 2)):
    assert g.count(old) == n, (old, g.count(old))
    g = g.replace(old, old.replace("pc)", "key)") if old.endswith(")") else old.replace("pc", "key"))
f = f[:i] + "    key = tb_jc_key(tb, pc);\n" + g
assert f.count("    uint32_t bits, set;\n") == 1
f = f.replace("    uint32_t bits, set;\n", "    uint32_t bits, set;\n    vaddr key;\n")
s = s[:a] + f + s[b:]
for old, new in (
    ("            if (((e[j].pc ^ p) & TARGET_PAGE_MASK) == 0) {\n",
     "            if (((e[j].pc ^ p) & TARGET_PAGE_MASK &\n"
     "                 ~(UINT64_C(1) << TB_JC_NO_GROUP_BIT)) == 0) {\n"),
    ("                TBJumpEntry *e = jc->l2[tb_jc_l2_hash(tb->pc)];\n",
     "                TBJumpEntry *e = jc->l2[tb_jc_l2_hash(tb->pc)];\n"
     "                vaddr key = tb_jc_key(tb, tb->pc);\n"),
    ("                    if (qatomic_read(&e[j].pc) == tb->pc) {\n",
     "                    if (qatomic_read(&e[j].pc) == key) {\n"),
    ("                tb_jc_remove_l1(jc, tb->pc);\n",
     "                tb_jc_remove_l1(jc, key);\n"),
):
    assert s.count(old) == 1, old
    s = s.replace(old, new)
open(ROOT + "accel/tcg/tb-jmp-cache.c", "w").write(s)
print("bail: accel/tcg/tb-jmp-cache.c OK")

sub("include/tcg/tcg.h", [
("""void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
""", """const void *tb_lookup_no_group(CPUArchState *env);
void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
"""),
])
sub("accel/tcg/cpu-exec.c", [
("""static inline void tb_add_jump(TranslationBlock *tb, int n,
                               TranslationBlock *tb_next);
""", """/*
 * A group of memory accesses cannot share a check: go on at the current
 * instruction in a block without groups.  It is not in the jump cache.
 */
const void *tb_lookup_no_group(CPUArchState *env)
{
    CPUState *cpu = env_cpu(env);
    TranslationBlock *tb;
    vaddr pc;
    uint64_t cs_base;
    uint32_t flags, cflags;
    int slot;

    /* See helper_lookup_tb_ptr() */
    cpu->neg.can_do_io = true;
    if (unlikely((int32_t)qatomic_read(&cpu->neg.icount_decr.u32) < 0)) {
        return tcg_code_gen_epilogue;
    }
    cpu_get_tb_cpu_state(env, &pc, &cs_base, &flags);
    cflags = curr_cflags(cpu);
    if (check_for_breakpoints(cpu, pc, &cflags)) {
        cpu_loop_exit(cpu);
    }
    tb = tb_htable_lookup(cpu, pc, cs_base, flags, cflags | CF_NO_GROUP);
    if (tb == NULL) {
        cpu->cflags_next_tb = cflags | CF_NO_GROUP;
        return tcg_code_gen_epilogue;
    }
    slot = tb_jc_find(flags);
    if (cs_base == 0 && cflags == cpu->tcg_cflags && slot >= 0 &&
        !qemu_loglevel_mask(CPU_LOG_TB_CPU | CPU_LOG_EXEC)) {
        tb_jc_insert(cpu, slot, pc, tb);
    }
    return tb->tc.ptr;
}

static inline void tb_add_jump(TranslationBlock *tb, int n,
                               TranslationBlock *tb_next);
"""),
])
sub("accel/tcg/translate-all.c", [
("""        cflags == cpu->tcg_cflags && !cpu->singlestep_enabled) {
""", """        (cflags & ~CF_NO_GROUP) == cpu->tcg_cflags && !cpu->singlestep_enabled) {
"""),
("""    tcg_ctx->gen_tb = tb;
    tcg_ctx->addr_type""", """    tcg_ctx->gen_tb = tb;
    tcg_ctx->bail_slot = -1;
    tcg_ctx->addr_type"""),
])
s = open(ROOT + "target/i386/tcg/translate.c").read()
a = """        tb_cflags(tb) == tcg_ctx->cpu->tcg_cflags) {
        return tb_jc_slot(tb->flags);
"""
assert s.count(a) == 1
s = s.replace(a, """        (tb_cflags(tb) & ~CF_NO_GROUP) == tcg_ctx->cpu->tcg_cflags) {
        return tb_jc_slot(tb->flags);
""")
a = """static void i386_tr_tb_start(DisasContextBase *db, CPUState *cpu)
{
"""
assert s.count(a) == 1
s = s.replace(a, a + """#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    DisasContext *dc = container_of(db, DisasContext, base);

    if (!(tb_cflags(db->tb) & CF_NO_GROUP) && (tb_cflags(db->tb) & CF_PCREL)) {
        tcg_ctx->bail_slot = gen_goto_eip_slot(dc);
    }
#endif
""")
a = "const intptr_t tcg_guest_pc_ofs = offsetof(CPUX86State, eip);\n"
assert s.count(a) == 1
s = s.replace(a, a + "const intptr_t tcg_guest_cc_ofs = offsetof(CPUX86State, cc_op);\n"
              "const uint32_t tcg_guest_cc_dynamic = CC_OP_DYNAMIC;\n")
open(ROOT + "target/i386/tcg/translate.c", "w").write(s)
print("bail: target/i386/tcg/translate.c OK")
s = open(ROOT + "include/tcg/tcg.h").read()
a = "extern const intptr_t tcg_guest_pc_ofs;\n"
assert s.count(a) == 1, s.count(a)
s = s.replace(a, a + "extern const intptr_t tcg_guest_cc_ofs;\n"
              "extern const uint32_t tcg_guest_cc_dynamic;   /* it is in memory already */\n")
open(ROOT + "include/tcg/tcg.h", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# Which accesses can begin a group
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/tcg.c", [
("""    GAGroup groups[GA_MAX_GROUPS];
    int nb_groups = 0, next_victim = 0;
""", """    GAGroup groups[GA_MAX_GROUPS];
    int nb_groups = 0, next_victim = 0;
    bool restart_ok = false;    /* nothing of this instruction has happened */
"""),
("""        switch (op->opc) {
        case INDEX_op_insn_start:
        case INDEX_op_mb:
            continue;

        case INDEX_op_call:
            {
                int flags = tcg_call_flags(op);

""", """        switch (op->opc) {
        case INDEX_op_insn_start:
            restart_ok = s->bail_slot >= 0;
            continue;
        case INDEX_op_mb:
            continue;

        case INDEX_op_call:
            {
                int flags = tcg_call_flags(op);

                if (!(flags & TCG_CALL_NO_SIDE_EFFECTS)) {
                    restart_ok = false;
                }
"""),
("""            } else if (can_group) {
                if (nb_groups < GA_MAX_GROUPS) {
""", """            } else if (can_group && restart_ok &&
                       x86_group_first_ok(s, get_memop(oi))) {
                if (nb_groups < GA_MAX_GROUPS) {
"""),
("""        converted:
""", """        converted:
            restart_ok = false;
"""),
])
s = open(ROOT + "tcg/tcg.c").read()
# "d" out of range of a group that exists: that is an access alone, as before; it does not replace the group.
a = """        case INDEX_op_insn_start:
            if (num_insns >= 0) {
                size_t off = tcg_current_code_size(s);
"""
assert s.count(a) == 1
i = s.index(a)
b = """                    tcg_get_insn_start_param(op, i);
            }
            break;
"""
j = s.index(b, i)
assert j - i < 900
s = s[:j] + """                    tcg_get_insn_start_param(op, i);
            }
            s->bail_pc = s->gen_insn_data[num_insns * start_words];
            s->bail_cc = start_words > 1 ? s->gen_insn_data[num_insns * start_words + 1] : 0;
            break;
""" + s[j + len(b):]
a = """    const tcg_insn_unit *stack_back;
"""
assert s.count(a) == 1
s = s.replace(a, a + """    const tcg_insn_unit *check;   /* start of the check of a group */
    uint32_t bail_pc, bail_cc;
""")
open(ROOT + "tcg/tcg.c", "w").write(s)
print("bail: tcg/tcg.c OK")

# ---------------------------------------------------------------------------------------------------------------------
# Code
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""#define X86_SLOW_LAZY    32     /* a list of values to store first */
""", """#define X86_SLOW_LAZY    32     /* a list of values to store first */
#define X86_SLOW_FILL    64     /* only the TLB, see tcg_out_x86_group_slow() */
"""),
("""static bool tcg_out_x86_slow_rec(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg lo = l->datalo_reg;
    int fl = 0, n = 0;
    uint8_t *nb;

    if (l->fpu_insn || !have_avx1 ||
        ((get_memop(l->oi) & MO_SIZE) >= MO_128 && lo < TCG_REG_XMM0)) {
        return false;
    }
""", """static bool tcg_out_x86_slow_rec(TCGContext *s, TCGLabelQemuLdst *l, tcg_insn_unit **fill)
{
    TCGReg lo = l->datalo_reg;
    int fl = 0, n = 0;
    uint8_t *nb;

    if (fill) {
        fl = X86_SLOW_FILL;
        lo = 0;
    } else if (l->fpu_insn || !have_avx1 ||
               ((get_memop(l->oi) & MO_SIZE) >= MO_128 && lo < TCG_REG_XMM0)) {
        return false;
    }
"""),
("""    tcg_out_branch(s, 1, x86_slow_stub);
    tcg_out_jmp(s, l->raddr);
""", """    tcg_out_branch(s, 1, x86_slow_stub);
    tcg_out_jmp(s, fill ? l->check : l->raddr);
"""),
("""    } else if (fl & X86_SLOW_DISP32) {
        tcg_out32(s, l->disp);
    }
    if (!l->nb_lazy) {
""", """    } else if (fl & X86_SLOW_DISP32) {
        tcg_out32(s, l->disp);
    }
    if (fill) {
        /* The distance from here to the code that starts again */
        *fill = s->code_ptr;
        tcg_out32(s, 0);
    }
    if (!l->nb_lazy) {
"""),
("""static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
""", """static const tcg_insn_unit *tcg_bail;
static const tcg_insn_unit *x86_check_thunk_for(TCGContext *s, TCGLabelQemuLdst *l);

/*
 * The check for a group has failed.  Is the first access possible?  If it is
 * not in the TLB, get it from the page tables (or cause an exception) and try
 * again.  Otherwise the accesses need checks of their own.
 */
static void tcg_out_x86_group_slow(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg g = l->dist_reg;
    tcg_insn_unit *bail = NULL, *fill;

    if (l->own_check) {
        if (l->disp) {
            tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, l->addr_reg, l->disp);
        } else {
            tcg_out_mov(s, TCG_TYPE_I64, g, l->addr_reg);
        }
        tcg_out_branch(s, 1, x86_check_thunk_for(s, l));
        tcg_out_opc(s, OPC_JCC_long + JCC_JE, 0, 0, 0);
        bail = s->code_ptr;
        s->code_ptr += 4;
    }
    tcg_out_x86_slow_rec(s, l, &fill);
    if (bail) {
        tcg_patch32(bail, s->code_ptr - bail - 4);
    }
    tcg_patch32(fill, s->code_ptr - fill);
    tcg_out_x86_lazy(s, l);
    if (l->bail_cc != tcg_guest_cc_dynamic) {
        tcg_out_sti(s, TCG_TYPE_I32, l->bail_cc, TCG_AREG0, tcg_guest_cc_ofs);
    }
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_ECX, l->bail_pc);
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_EAX, s->bail_slot);
    tcg_out_jmp(s, tcg_bail);
}

static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
"""),
("""    tcg_out_x86_stack_refill(s, l);
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
""", """    tcg_out_x86_stack_refill(s, l);
    if (l->group) {
        tcg_out_x86_group_slow(s, l);
        return true;
    }
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l, NULL)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
"""),
("""    tcg_out_x86_stack_refill(s, l);
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /*
""", """    tcg_out_x86_stack_refill(s, l);
    if (l->group) {
        tcg_out_x86_group_slow(s, l);
        return true;
    }
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l, NULL)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /*
"""),
# the first and the next accesses
("""    l->fpu_insn = fpu_insn;
    l->disp = disp;
    l->group = more;
""", """    tcg_debug_assert(!more || s->bail_slot >= 0);
    l->fpu_insn = fpu_insn;
    l->disp = disp;
    l->group = more;
    l->check = tcg_splitwx_to_rx(s->code_ptr);
    l->bail_pc = s->bail_pc;
    l->bail_cc = s->bail_cc;
"""),
("""    MemOpIdx oi = oid;
    int disp = (int32_t)(oid >> 32);
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
    unsigned a_mask = x86_align_mask(s, get_memop(oi));

    l->fpu_insn = fpu_insn;
    l->disp = disp;
    l->group = 2;
    l->own_check = true;
    /* The distance is 0 if the check of the first access failed. */
    tcg_out_modrm(s, OPC_TESTL + P_REXW, g, g);
    tcg_out_jcc_slow(s, l, 0, JCC_JE);
    if (a_mask) {
        tcg_debug_assert(a_mask < 256 && !(disp & a_mask));
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, addr);
        tcg_out8(s, a_mask);
        tcg_out_jcc_slow(s, l, 1, JCC_JNE);
    }
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}
""", """    MemOpIdx oi = oid;
    int disp = (int32_t)(oid >> 32);
    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    TCGLabelQemuLdst *l = NULL;

    if (a_mask) {
        l = tcg_out_x86_ldst(s, data, addr, g, oi, type, is_ld);
        l->fpu_insn = fpu_insn;
        l->disp = disp;
        tcg_debug_assert(a_mask < 256 && !(disp & a_mask));
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, addr);
        tcg_out8(s, a_mask);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    }
    /* Otherwise the check of the first access cannot fail for this one. */
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
    if (l) {
        l->raddr = tcg_splitwx_to_rx(s->code_ptr);
    }
}
"""),
# the check of one access alone
("""static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l)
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
""", """/* The routine for this access alone, or NULL */
static const tcg_insn_unit *x86_check_thunk_for(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    unsigned a_mask = x86_align_mask(s, opc);
    unsigned m = get_mmuidx(l->oi);
    int k = opc & MO_SIZE, r;

    if (a_mask) {
        k = (k == MO_128 || k == MO_256) &&
            a_mask == memop_size(opc) - 1 ? k + 2 : -1;
    }
    for (r = 0; r < X86_CHECK_REGS && x86_check_regs[r] != l->dist_reg; r++) {
    }
    if (k >= 0 && r < X86_CHECK_REGS && m < X86_CHECK_MMU_IDX) {
        return x86_check_thunk[r][m][!l->is_ld][k];
    }
    return NULL;
}

static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg g = l->dist_reg;

    if (l->own_check) {
        const tcg_insn_unit *thunk = x86_check_thunk_for(s, l);

        if (thunk) {
            uint8_t *miss;
"""),
("""            tcg_out_branch(s, 1, x86_check_thunk[r][m][!l->is_ld][k]);
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
""", """            tcg_out_branch(s, 1, thunk);
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
"""),
("""            if (keep) {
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
""", """            tcg_out_jmp(s, l->raddr);
            *miss = s->code_ptr - miss - 1;
        }
    }
}
"""),
# the common code
("""static void tcg_out_goto_pc_miss(TCGContext *s)
{
""", """/*
 * @no_group: the block is one with CF_NO_GROUP.  If it has been removed, the
 * main loop would only start the same block as before again.
 */
static const tcg_insn_unit *tcg_out_goto_pc_miss(TCGContext *s, bool no_group)
{
    const tcg_insn_unit *start = tcg_splitwx_to_rx(s->code_ptr);
"""),
("""    tcg_insn_unit *found, *slow, *undo;

""", """    tcg_insn_unit *found, *slow, *undo, *gone = NULL;

"""),
("""    tcg_out_ld(s, TCG_TYPE_PTR, code, e2, offsetof(TBJumpEntry, code));
    tcg_out_st(s, TCG_TYPE_PTR, pc, e1, offsetof(TBJumpEntry, pc));
""", """    tcg_out_ld(s, TCG_TYPE_PTR, code, e2, offsetof(TBJumpEntry, code));
    if (no_group) {
        tcg_out_lea_code(s, t, tcg_code_gen_epilogue);
        tgen_arithr(s, ARITH_CMP + P_REXW, code, t);
        tcg_out_opc(s, OPC_JCC_short + JCC_JE, 0, 0, 0);
        gone = s->code_ptr++;
    }
    tcg_out_st(s, TCG_TYPE_PTR, pc, e1, offsetof(TBJumpEntry, pc));
"""),
("""    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);

    /* e2 = tb_jc_l2_hash(pc) * sizeof(jc->l2[0]) */
""", """    /* e2 = tb_jc_l2_hash(pc) * sizeof(jc->l2[0]) */
"""),
("""    tcg_patch8(slow, s->code_ptr - slow - 1);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
}
""", """    tcg_patch8(slow, s->code_ptr - slow - 1);
    if (gone) {
        tcg_patch8(gone, s->code_ptr - gone - 1);
    }
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
    return start;
}

/* The rest of it: a function returns the address of the code. */
static void tcg_out_goto_pc_lookup(TCGContext *s, const void *func)
{
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_call_begin(s);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)func);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);
}

/*
 * Start the current instruction again, in a block without groups of accesses.
 * ECX is its offset in the page, EAX the slot of the jump cache.
 */
static void tcg_out_bail_stub(TCGContext *s)
{
    const TCGReg pc = TCG_REG_ECX, t = TCG_REG_EAX, jc = TCG_REG_EDX;
    const TCGReg code = TCG_REG_R10;
    const tcg_insn_unit *miss = tcg_out_goto_pc_miss(s, true);

    tcg_out_goto_pc_lookup(s, tb_lookup_no_group);

    tcg_bail = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_ld(s, TCG_TYPE_I64, jc, TCG_AREG0, tcg_guest_pc_ofs);
    tgen_arithi(s, ARITH_AND + P_REXW, jc, -(1 << TB_JC_PAGE_SHIFT), 0);
    tgen_arithr(s, ARITH_OR + P_REXW, pc, jc);
    tcg_out_st(s, TCG_TYPE_I64, pc, TCG_AREG0, tcg_guest_pc_ofs);
    tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0,
                         NEG_OFS(icount_decr.u32));
    tcg_out8(s, 0);
    tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
    tcg_out32(s, tcg_pcrel_diff(s, tcg_code_gen_epilogue) - 4);
    /* btc pc, TB_JC_NO_GROUP_BIT: see tb_jc_key() */
    tcg_out_modrm(s, 0xba | P_EXT | P_REXW, 7, pc);
    tcg_out8(s, TB_JC_NO_GROUP_BIT);
    tcg_out_modrm_sib_offset(s, OPC_MOVL_GvEv + P_REXW, jc, TCG_AREG0, t, 3,
                             (intptr_t)offsetof(CPUState, tb_jmp_cache) -
                             (intptr_t)sizeof(CPUState));
    tcg_out_modrm(s, OPC_IMUL_GvEvIz, t, pc);
    tcg_out32(s, TB_JC_HASH_MUL);
    tcg_out_shifti(s, SHIFT_SHR, t, 32 - TB_JC_L1_BITS - TB_JC_ENTRY_BITS);
    tgen_arithi(s, ARITH_AND, t,
                ((1 << TB_JC_L1_BITS) - 1) << TB_JC_ENTRY_BITS, 0);
    tgen_arithr(s, ARITH_ADD + P_REXW, t, jc);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, pc, t,
                         offsetof(TBJumpEntry, pc));
    tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
    tcg_out32(s, tcg_pcrel_diff(s, miss) - 4);
    tcg_out_ld(s, TCG_TYPE_PTR, code, t, offsetof(TBJumpEntry, code));
    tcg_out_lea_code(s, jc, tcg_code_gen_epilogue);
    tgen_arithr(s, ARITH_CMP + P_REXW, code, jc);
    tcg_out_opc(s, OPC_JCC_long + JCC_JE, 0, 0, 0);
    tcg_out32(s, tcg_pcrel_diff(s, miss) - 4);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, code);
}
"""),
("""    tcg_out_goto_pc_miss(s);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_call_begin(s);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);
""", """    tcg_goto_pc_miss = tcg_out_goto_pc_miss(s, false);
    tcg_out_goto_pc_lookup(s, helper_lookup_tb_ptr);
    tcg_out_bail_stub(s);
"""),
])
s = open(ROOT + "tcg/tcg.c").read()
a = "static void __attribute__((noinline))\ntcg_group_guest_mem(TCGContext *s)\n"
if s.count(a) != 1:
    a = s[s.rfind("\n", 0, s.index("tcg_group_guest_mem(TCGContext *s)")) + 1:s.index("tcg_group_guest_mem(TCGContext *s)")]
    b = s[s.rfind("\n", 0, s.index(a) - 1) + 1 if False else s.index("tcg_group_guest_mem(TCGContext *s)") - len(a):]
    p = s.rfind("static", 0, s.index("tcg_group_guest_mem(TCGContext *s)"))
else:
    p = s.index(a)
s = s[:p] + """/*
 * Can the first access of a group be of this kind?  There must be a routine for
 * a check of it alone, see x86_check_thunk_for().
 */
static bool x86_group_first_ok(TCGContext *s, MemOp opc)
{
    unsigned a_mask = x86_align_mask(s, opc);

    return !a_mask || ((opc & MO_SIZE) >= MO_128 && a_mask == memop_size(opc) - 1);
}

""" + s[p:]
open(ROOT + "tcg/tcg.c", "w").write(s)

sub("accel/tcg/cputlb.c", [
("""void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                         uint8_t (*vregs)[32])
{
    uintptr_t ra = (uintptr_t)rec + 5 + (int32_t)ldl_he_p(rec + 1);
""", """/*
 * The check for a group of accesses has failed, and the first of them was not
 * in the TLB.  Do what this access would do without doing it; return whether
 * the TLB has it now, without flags.
 */
static bool x86_group_fill(CPUArchState *env, uint64_t addr, MemOpIdx oi, bool is_st, uintptr_t ra)
{
    CPUState *cpu = env_cpu(env);
    int size = memop_size(get_memop(oi)), mmu_idx = get_mmuidx(oi);
    int first = MIN(size, -(addr | TARGET_PAGE_MASK));
    MMUAccessType type = is_st ? MMU_DATA_STORE : MMU_DATA_LOAD;

    if (memop_alignment_bits(get_memop(oi)) &&
        (addr & ((1 << memop_alignment_bits(get_memop(oi))) - 1))) {
        return false;
    }
    probe_access(env, addr, first, type, mmu_idx, ra);
    if (first < size) {
        probe_access(env, addr + first, size - first, type, mmu_idx, ra);
        return false;
    }
    return tlb_read_idx(tlb_entry(cpu, mmu_idx, addr), type) == (addr & TARGET_PAGE_MASK);
}

void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                         uint8_t (*vregs)[32])
{
    uintptr_t ra = (uintptr_t)rec + 5 + (int32_t)ldl_he_p(rec + 1);
    const uint8_t *bail = NULL;
"""),
("""        addr += (int32_t)ldl_he_p(rec);
        rec += 4;
    }
    if (fl & 32) {
""", """        addr += (int32_t)ldl_he_p(rec);
        rec += 4;
    }
    if (fl & 64) {
        bail = rec + (int32_t)ldl_he_p(rec);
        rec += 4;
    }
    if (fl & 32) {
"""),
("""    if (fl & 8) {
        /* The helpers need an aligned buffer. */
""", """    if (fl & 64) {
        /*
         * @ra is where the check starts, which is not yet inside of the code
         * of the instruction for cpu_restore_state().
         */
        if (!x86_group_fill(env, addr, oi, fl & 16, ra + 4)) {
            regs[16] = (uintptr_t)bail;     /* the return address */
        }
        return;
    }

    if (fl & 8) {
        /* The helpers need an aligned buffer. */
"""),
])
