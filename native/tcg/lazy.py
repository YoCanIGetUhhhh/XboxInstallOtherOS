#!/usr/bin/env python3
"""lazy.py <qemu-src> (after jc2.py): flags and XMM/YMM registers of the guest stay in host registers across memory accesses.

A guest memory access can end in a page fault, and then CPUX86State must have the current registers. So far every new
flag value and every result of a vector instruction was stored at once, mostly for nothing. Now the slow path of the
access stores what is not in memory yet. The vector registers become globals for the code generator, so the
instructions of a loop use host registers directly and only the last values of a block are stored.

If a fault happens where the flags or a vector register get a new value before anything reads them, the old value
that the guest's kernel sees can be wrong. That changes nothing for the program: it is the same as for the CPU's
"undefined" flags.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("lazy.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("lazy: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Common code
# ---------------------------------------------------------------------------------------------------------------------
sub("include/tcg/tcg.h", [
("""    int64_t val;
    struct TCGTemp *mem_base;
""", """    int64_t val;
    /* A bit for each global that is not stored before guest memory accesses */
    uint64_t lazy;
    uint64_t lazy_dep;          /* if lazy_insn is the current instruction */
    int lazy_insn;
    struct TCGTemp *mem_base;
"""),
("""    bool ga_more;               /* the current access is the first of a group */
""", """    bool ga_more;               /* the current access is the first of a group */

    /* See tcg_lazy_global(): first those that are always used, then vectors */
#define TCG_MAX_LAZY 40
    uint8_t nb_lazy, nb_lazy_int, nb_lazy_dirty;
    bool lazy_vec_used;         /* the block has vector globals */
    uint8_t lazy_temp[TCG_MAX_LAZY];
    struct TCGLazy {
        uint8_t temp;
        int8_t reg;             /* or -1: a constant */
        int64_t val;
    } lazy_dirty[TCG_MAX_LAZY];
    /* Of instruction n - 1, see lazy_dep() */
    uint64_t lazy_reads[TCG_MAX_INSNS + 1];
    uint64_t lazy_must[TCG_MAX_INSNS + 1];
    uint64_t lazy_removed;
"""),
("""    /* Lifetime data of the operands.  */
    TCGLifeData life;

    /* Next and previous opcodes.  */
""", """    /* Lifetime data of the operands.  */
    TCGLifeData life;

    /* The lazy globals that the result depends on, see lazy_dep() */
    uint64_t lazy;

    /* Next and previous opcodes.  */
"""),
])

s = open(ROOT + "include/tcg/tcg.h").read()
a = "void tcg_pin_global(TCGTemp *ts, int n);\n"
assert s.count(a) == 1
s = s.replace(a, a + """/*
 * tcg_lazy_global:
 * @ts: a global
 *
 * The register allocator does not store a new value of @ts before a guest
 * memory access.  If that needs the slow path, it is done there.  A value that
 * is not used any more is not stored at all, so after an exception @ts can be
 * wrong if it would have been overwritten.
 */
void tcg_lazy_global(TCGTemp *ts);
TCGv_vec tcg_global_mem_new_vec(TCGType type, TCGv_ptr reg, intptr_t off,
                                const char *name);
""")
open(ROOT + "include/tcg/tcg.h", "w").write(s)

s = open(ROOT + "tcg/i386/tcg-target-opc.h.inc").read()
s += r'''
/* The vector globals are in memory, and what follows can change them there. */
DEF(x86_vec_flush, 0, 0, 0, TCG_OPF_NOT_PRESENT)
'''
open(ROOT + "tcg/i386/tcg-target-opc.h.inc", "w").write(s)

sub("include/tcg/x86-simd.h", [
("""#define XS_IMM8(i)      ((uint32_t)((i) & 0xff) << 24 | XS_IMM)
""", """#define XS_FP           (1u << 20)              /* can set flags in MXCSR, so it is needed for that as well */
#define XS_IMM8(i)      ((uint32_t)((i) & 0xff) << 24 | XS_IMM)
"""), (
"""#ifdef __x86_64__
/* Bring the state into the CPU,""",
"""#ifdef __x86_64__
/*
 * Between instructions that use different vector globals for the same
 * registers, and before those that use the copy in CPUArchState.
 */
void tcg_gen_x86_vec_flush(void);

/* Bring the state into the CPU,""")])

s = open(ROOT + "tcg/tcg-op-vec.c").read()
a = "void tcg_gen_x86_fpu_host(intptr_t ofs)\n"
assert s.count(a) == 1
s = s.replace(a, """void tcg_gen_x86_vec_flush(void)
{
    tcg_emit_op(INDEX_op_x86_vec_flush, 0);
}

""" + a)
open(ROOT + "tcg/tcg-op-vec.c", "w").write(s)

sub("tcg/optimize.c", [
("""        /* Calls are special. */
        if (opc == INDEX_op_call) {
            fold_call(&ctx, op);
            continue;
        }

        def = &tcg_op_defs[opc];
""", """        if (opc == INDEX_op_insn_start) {
            s->lazy_reads[nb_insns] = lazy;
            s->lazy_must[nb_insns++] = has_label ? lazy : must;
            lazy = must = 0;
            has_label = false;
        } else if (opc == INDEX_op_set_label) {
            has_label = true;
        }

        /* Calls are special. */
        if (opc == INDEX_op_call) {
            nb_oargs = TCGOP_CALLO(op);
            op->lazy = lazy_dep(op, nb_oargs, TCGOP_CALLI(op), nb_insns);
            lazy |= op->lazy;
            fold_call(&ctx, op);
            continue;
        }

        def = &tcg_op_defs[opc];
        /* Now: later it might be a constant. */
        nb_oargs = def->nb_oargs;
        op->lazy = lazy_dep(op, nb_oargs, def->nb_iargs, nb_insns);
        lazy |= op->lazy;
        keep = nb_oargs ? 0 : -1;
        for (i = 0; i < nb_oargs; i++) {
            TCGTemp *ts = arg_temp(op->args[i]);

            if (ts->kind == TEMP_GLOBAL) {
                /* If it is a copy of itself, it is needed only if it is used. */
                keep = ~ts->lazy;
            }
        }
        s->lazy_removed = 0;
"""),
("""    TCGOp *op, *op_next;
    OptContext ctx = { .tcg = s };
""", """    int nb_oargs, nb_insns = 0;
    uint64_t lazy = 0, must = 0, keep;
    bool has_label = false;
    TCGOp *op, *op_next;
    OptContext ctx = { .tcg = s };
"""),
("""        case INDEX_op_x86_fpu_insn_env:
""", """        case INDEX_op_x86_vec_flush:
            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                if (test_bit(s->lazy_temp[i], ctx.temps_used.l)) {
                    reset_ts(&ctx, &s->temps[s->lazy_temp[i]]);
                }
            }
            remove_mem_copy_all(&ctx);
            done = true;
            break;
        case INDEX_op_x86_fpu_insn_env:
"""),
])
s = open(ROOT + "tcg/optimize.c").read()
i = s.index("void tcg_optimize(TCGContext *s)")
j = s.index("\n}\n", i)
s = s[:j] + "\n    s->lazy_reads[nb_insns] = lazy;\n    s->lazy_must[nb_insns] = has_label ? lazy : must;" + s[j:]
a = """        tcg_debug_assert(done);
    }
"""
assert s.count(a) == 1
s = s.replace(a, """        tcg_debug_assert(done);
        /* If the operation is not there any more */
        must |= s->lazy_removed & keep;
    }
""")
a = "/* Propagate constants and copies, fold constant expressions. */\nvoid tcg_optimize(TCGContext *s)\n"
assert s.count(a) == 1
s = s.replace(a, """/*
 * After an exception, the block will not go on where it was: an instruction
 * finds only what is in CPUArchState.  So a lazy global must exist until the
 * last operation that needs its value, even if this operation got a constant
 * or uses a copy.  Find the globals on which the outputs of @op depend, from
 * the start of the current instruction on.
 */
static uint64_t lazy_dep(TCGOp *op, int nb_oargs, int nb_iargs, int insn)
{
    uint64_t dep = 0;
    int i;

    for (i = nb_oargs; i < nb_oargs + nb_iargs; i++) {
        TCGTemp *ts = arg_temp(op->args[i]);

        dep |= ts->lazy_insn == insn ? ts->lazy_dep : ts->lazy;
    }
    for (i = 0; i < nb_oargs; i++) {
        TCGTemp *ts = arg_temp(op->args[i]);

        ts->lazy_insn = insn;
        ts->lazy_dep = dep;
    }
    return dep;
}

""" + a)
a = """        s->temps[i].state_ptr = NULL;
"""
assert s.count(a) == 1
s = s.replace(a, a + """        s->temps[i].lazy_insn = 0;
""")
open(ROOT + "tcg/optimize.c", "w").write(s)
print("lazy: tcg/optimize.c end OK")

sub("tcg/tcg.c", [
("""struct TCGLabelQemuLdst {
""", """struct TCGLabelQemuLdst {
    /* Globals to be stored first */
    struct TCGLazy *lazy;
    int nb_lazy;
"""),
("""    memset(l, 0, sizeof(*l));
    QSIMPLEQ_INSERT_TAIL(&s->ldst_labels, l, next);
""", """    memset(l, 0, sizeof(*l));
    if (s->nb_lazy_dirty) {
        size_t size = s->nb_lazy_dirty * sizeof(l->lazy[0]);

        l->nb_lazy = s->nb_lazy_dirty;
        l->lazy = tcg_malloc(size);
        memcpy(l->lazy, s->lazy_dirty, size);
    }
    QSIMPLEQ_INSERT_TAIL(&s->ldst_labels, l, next);
"""),
("""static inline TCGTemp *pin_owner(TCGContext *s, TCGReg reg)
{
""", """void tcg_lazy_global(TCGTemp *ts)
{
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
    TCGContext *s = tcg_ctx;

    assert(ts->kind == TEMP_GLOBAL && !ts->indirect_reg && !ts->pinned);
    assert(s->nb_lazy < TCG_MAX_LAZY);
    ts->lazy = 1ull << s->nb_lazy;
    s->lazy_temp[s->nb_lazy++] = temp_idx(ts);
    if (ts->type <= TCG_TYPE_I64) {
        assert(s->nb_lazy_int == s->nb_lazy - 1);
        s->nb_lazy_int++;
    }
#endif
}

static inline TCGTemp *pin_owner(TCGContext *s, TCGReg reg)
{
"""),
("""TCGv_ptr tcg_global_mem_new_ptr(TCGv_ptr reg, intptr_t off, const char *name)
{
""", """TCGv_vec tcg_global_mem_new_vec(TCGType type, TCGv_ptr reg, intptr_t off,
                                const char *name)
{
    TCGTemp *ts = tcg_global_mem_new_internal(reg, off, name, type);
    return temp_tcgv_vec(ts);
}

TCGv_ptr tcg_global_mem_new_ptr(TCGv_ptr reg, intptr_t off, const char *name)
{
"""),
("""    s->nb_ops = 0;
    s->nb_labels = 0;
    s->current_frame_offset = s->frame_start;
""", """    s->nb_ops = 0;
    s->nb_labels = 0;
    s->lazy_vec_used = false;
    s->current_frame_offset = s->frame_start;
"""),
("""    QTAILQ_REMOVE(&s->ops, op, link);
    QTAILQ_INSERT_TAIL(&s->free_ops, op, link);
""", """    s->lazy_removed |= op->lazy;
    QTAILQ_REMOVE(&s->ops, op, link);
    QTAILQ_INSERT_TAIL(&s->free_ops, op, link);
"""),
# liveness
("""/*
 * liveness analysis: conditional branch: all temps are dead unless
 * explicitly live-across-conditional-branch, globals and local temps
 * should be synced.
 */
""", """#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
/* Guest memory accesses whose slow path takes care of the lazy globals */
static inline bool op_stores_lazy(TCGOpcode opc)
{
    switch (opc) {
    case INDEX_op_x86_ld:
    case INDEX_op_x86_st:
    case INDEX_op_x86_ldv:
    case INDEX_op_x86_stv:
    case INDEX_op_x86_fpm:
    case INDEX_op_x86_ld_next:
    case INDEX_op_x86_st_next:
    case INDEX_op_x86_ldv_next:
    case INDEX_op_x86_stv_next:
    case INDEX_op_x86_fpm_next:
        return true;
    default:
        return false;
    }
}

/* The flags in MXCSR stay even if the result is not used. */
static bool op_sets_fp_flags(const TCGOp *op, int nb_args)
{
    switch (op->opc) {
    case INDEX_op_x86_simd1:
    case INDEX_op_x86_simd2:
    case INDEX_op_x86_simd3:
    case INDEX_op_x86_simd_vr:
    case INDEX_op_x86_simd_rx:
    case INDEX_op_x86_simd_flags:
        return op->args[nb_args] & XS_FP;
    default:
        return false;
    }
}

/* These lazy globals are needed as well, see lazy_dep(). */
static void la_lazy_reads(TCGContext *s, uint64_t reads, int state)
{
    for (; reads; reads &= reads - 1) {
        TCGTemp *ts = &s->temps[s->lazy_temp[ctz64(reads)]];

        if ((ts->state & (TS_DEAD | TS_MEM)) == TS_DEAD ||
            (ts->state & state)) {
            ts->state &= ~TS_DEAD;
            la_reset_pref(ts);
        }
    }
}

/*
 * As la_global_sync(), but leave out the lazy globals.  Only those that the
 * instruction reads must have their old value until here, because it will be
 * restarted.
 */
static void la_global_sync_lazy(TCGContext *s, int ng, uint64_t reads)
{
    if (!s->lazy_vec_used) {
        ng -= s->nb_lazy - s->nb_lazy_int;
    }
    for (int i = 0; i < ng; ++i) {
        TCGTemp *ts = &s->temps[i];
        int state = ts->state;

        if (ts->lazy) {
            continue;
        }
        ts->state = state | TS_MEM;
        if (state == TS_DEAD) {
            la_reset_pref(ts);
        }
    }
    la_lazy_reads(s, reads, 0);
}
#else
static bool op_sets_fp_flags(const TCGOp *op, int nb_args)
{
    return false;
}

static void la_lazy_reads(TCGContext *s, uint64_t reads, int state)
{
}

static inline bool op_stores_lazy(TCGOpcode opc)
{
    return false;
}

static void la_global_sync_lazy(TCGContext *s, int ng, uint64_t reads)
{
}
#endif

/*
 * liveness analysis: conditional branch: all temps are dead unless
 * explicitly live-across-conditional-branch, globals and local temps
 * should be synced.
 */
"""),
("""        case TEMP_EBB:
        case TEMP_CONST:
            continue;
        default:
            g_assert_not_reached();
        }
        la_reset_pref(&s->temps[i]);
""", """        case TEMP_EBB:
        case TEMP_CONST:
        case TEMP_GLOBAL:       /* a vector global that is not used */
            continue;
        default:
            g_assert_not_reached();
        }
        la_reset_pref(&s->temps[i]);
"""),
("""    /* ??? Should be redundant with the exit_tb that ends the TB.  */
    la_func_end(s, nb_globals, nb_temps);
    s->pin_claims = 0;
""", """    if (!s->lazy_vec_used) {
        /* The vector globals are the last ones: do not look at them. */
        nb_globals -= s->nb_lazy - s->nb_lazy_int;
    }

    /* ??? Should be redundant with the exit_tb that ends the TB.  */
    la_func_end(s, nb_globals, nb_temps);
    s->pin_claims = 0;
"""),
("""            if (!(def->flags & TCG_OPF_SIDE_EFFECTS) && nb_oargs != 0) {
""", """            if (!(def->flags & TCG_OPF_SIDE_EFFECTS) && nb_oargs != 0 &&
                !op_sets_fp_flags(op, nb_oargs + nb_iargs)) {
"""),
("""            }
            break;
        case INDEX_op_insn_start:
            break;
        case INDEX_op_discard:
            /* mark the temporary as dead */
""", """            }
            la_lazy_reads(s, op->lazy, TS_DEAD);
            break;
        case INDEX_op_insn_start:
            la_lazy_reads(s, s->lazy_must[nb_insns--], TS_DEAD);
            break;
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
        case INDEX_op_x86_vec_flush:
            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                ts = &s->temps[s->lazy_temp[i]];
                ts->state = TS_DEAD | TS_MEM;
                la_reset_pref(ts);
            }
            break;
#endif
        case INDEX_op_discard:
            /* mark the temporary as dead */
"""),
("""                    *la_temp_pref(ts) = tcg_target_available_regs[ts->type];
                    ts->state &= ~TS_DEAD;
                }
            }

            /* Incorporate constraints for this operand.  */
""", """                    *la_temp_pref(ts) = tcg_target_available_regs[ts->type];
                    ts->state &= ~TS_DEAD;
                }
            }
            la_lazy_reads(s, op->lazy, TS_DEAD);

            /* Incorporate constraints for this operand.  */
"""),
("""            } else if (def->flags & TCG_OPF_SIDE_EFFECTS) {
                la_global_sync(s, nb_globals);
                if (def->flags & TCG_OPF_CALL_CLOBBER) {
""", """            } else if (op_stores_lazy(opc)) {
                la_global_sync_lazy(s, s->nb_globals,
                                    s->lazy_reads[nb_insns]);
            } else if (def->flags & TCG_OPF_SIDE_EFFECTS) {
                la_global_sync(s, nb_globals);
                if (def->flags & TCG_OPF_CALL_CLOBBER) {
"""),
("""    TCGOp *op, *op_prev;
    TCGRegSet *prefs;
    int i;

    prefs = tcg_malloc(sizeof(TCGRegSet) * nb_temps);
""", """    TCGOp *op, *op_prev;
    TCGRegSet *prefs;
    int i, nb_insns = s->gen_tb->icount;

    prefs = tcg_malloc(sizeof(TCGRegSet) * nb_temps);
"""),
# register allocator
("""static void sync_globals(TCGContext *s, TCGRegSet allocated_regs)
{
    int i, n;

    for (i = 0, n = s->nb_globals; i < n; i++) {
        TCGTemp *ts = &s->temps[i];
""", """static void sync_globals(TCGContext *s, TCGRegSet allocated_regs, bool lazy)
{
    int i, n;

    for (i = 0, n = s->nb_globals; i < n; i++) {
        TCGTemp *ts = &s->temps[i];
        if (lazy && ts->lazy) {
            continue;
        }
"""),
("""static void tcg_reg_alloc_cbranch(TCGContext *s, TCGRegSet allocated_regs)
{
    sync_globals(s, allocated_regs);
""", """static void tcg_reg_alloc_cbranch(TCGContext *s, TCGRegSet allocated_regs)
{
    sync_globals(s, allocated_regs, false);
"""),
("""            sync_globals(s, allocated_regs);
        } else {
            save_globals(s, allocated_regs);
""", """            sync_globals(s, allocated_regs, false);
        } else {
            save_globals(s, allocated_regs);
"""),
("""            sync_globals(s, i_allocated_regs);
        }
""", """            sync_globals(s, i_allocated_regs, op_stores_lazy(op->opc));
        }
"""),
("""    /* emit instruction */
    switch (op->opc) {
    case INDEX_op_ext8s_i32:
        tcg_out_ext8s(s, TCG_TYPE_I32, new_args[0], new_args[1]);
""", """    s->nb_lazy_dirty = 0;
    if (op_stores_lazy(op->opc)) {
        tcg_find_lazy_dirty(s, op, nb_oargs);
    }

    /* emit instruction */
    switch (op->opc) {
    case INDEX_op_ext8s_i32:
        tcg_out_ext8s(s, TCG_TYPE_I32, new_args[0], new_args[1]);
"""),
("""static void tcg_reg_alloc_op(TCGContext *s, const TCGOp *op)
{
""", """/* Find the globals which the slow path has to store. */
static void tcg_find_lazy_dirty(TCGContext *s, const TCGOp *op, int nb_oargs)
{
    int n = s->lazy_vec_used ? s->nb_lazy : s->nb_lazy_int;

    for (int i = 0; i < n; i++) {
        TCGTemp *ts = &s->temps[s->lazy_temp[i]];
        struct TCGLazy *l = &s->lazy_dirty[s->nb_lazy_dirty];

        if (ts->mem_coherent ||
            (ts->val_type != TEMP_VAL_REG && ts->val_type != TEMP_VAL_CONST)) {
            continue;
        }
        for (int k = 0; k < nb_oargs; k++) {
            if (arg_temp(op->args[k]) == ts) {
                /* The old value is not needed. */
                goto next;
            }
        }
        l->temp = temp_idx(ts);
        l->reg = ts->val_type == TEMP_VAL_REG ? ts->reg : -1;
        l->val = ts->val;
        s->nb_lazy_dirty++;
    next:;
    }
}

static void tcg_reg_alloc_op(TCGContext *s, const TCGOp *op)
{
"""),
("""    args_ct = opcode_args_ct(op);

    /* satisfy input constraints */
""", """    args_ct = opcode_args_ct(op);

    if (s->lazy_vec_used && op_stores_lazy(op->opc)) {
        /* The slow path cannot store vector constants. */
        for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
            ts = &s->temps[s->lazy_temp[i]];
            if (ts->val_type == TEMP_VAL_CONST && !ts->mem_coherent) {
                temp_load(s, ts, tcg_target_available_regs[ts->type],
                          s->reserved_regs, 0);
            }
        }
    }

    /* satisfy input constraints */
"""),
("""        case INDEX_op_discard:
            temp_dead(s, arg_temp(op->args[0]));
            break;
        case INDEX_op_set_label:
""", """        case INDEX_op_discard:
            temp_dead(s, arg_temp(op->args[0]));
            break;
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
        case INDEX_op_x86_vec_flush:
            /* As save_globals() */
            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                temp_save(s, &s->temps[s->lazy_temp[i]], s->reserved_regs);
            }
            break;
#endif
        case INDEX_op_set_label:
"""),
])

s = open(ROOT + "tcg/tcg.c").read()
a = "    TCGOP_TYPE(new_op) = TCGOP_TYPE(old_op);\n"
assert s.count(a) == 2                                   # tcg_op_insert_before(), tcg_op_insert_after()
s = s.replace(a, a + "    new_op->lazy = old_op->lazy;\n")
open(ROOT + "tcg/tcg.c", "w").write(s)

sub("tcg/tcg.c", [
("""       in memory. Keep an tcg_debug_assert for safety. */
    tcg_debug_assert(ts->val_type == TEMP_VAL_MEM || temp_readonly(ts));
""", """       in memory. Keep an tcg_debug_assert for safety. */
    if (ts->lazy && ts->val_type != TEMP_VAL_MEM) {
        /* la_lazy_reads() can keep a value that no operation uses. */
        temp_sync(s, ts, allocated_regs, 0, -1);
    }
    tcg_debug_assert(ts->val_type == TEMP_VAL_MEM || temp_readonly(ts));
"""),
("""    /* Mark dead temporaries and free the associated registers.  */
    for (i = nb_oargs; i < nb_iargs + nb_oargs; i++) {
        if (IS_DEAD_ARG(i)) {
            temp_dead(s, arg_temp(op->args[i]));
        }
    }

    /* Clobber call registers.  */
""", """    /* Mark dead temporaries and free the associated registers.  */
    for (i = nb_oargs; i < nb_iargs + nb_oargs; i++) {
        if (IS_DEAD_ARG(i)) {
            temp_dead(s, arg_temp(op->args[i]));
        }
    }
    if (!(info->flags & (TCG_CALL_NO_READ_GLOBALS |
                         TCG_CALL_NO_WRITE_GLOBALS))) {
        int n = s->lazy_vec_used ? s->nb_lazy : s->nb_lazy_int;

        for (i = 0; i < n; i++) {
            temp_save(s, &s->temps[s->lazy_temp[i]], allocated_regs);
        }
    }

    /* Clobber call registers.  */
"""),
# save_globals: skip the vector globals if they are not used
(
"""static void save_globals(TCGContext *s, TCGRegSet allocated_regs)
{
    int i, n;

    for (i = 0, n = s->nb_globals; i < n; i++) {
""",
"""static void save_globals(TCGContext *s, TCGRegSet allocated_regs)
{
    int i, n = s->nb_globals;

    if (!s->lazy_vec_used) {
        n -= s->nb_lazy - s->nb_lazy_int;
    }
    for (i = 0; i < n; i++) {
""")])

# ---------------------------------------------------------------------------------------------------------------------
# 2. The slow paths
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
""", """/* An exception must find the current values. */
static void tcg_out_x86_lazy(TCGContext *s, TCGLabelQemuLdst *l)
{
    for (int i = 0; i < l->nb_lazy; i++) {
        const struct TCGLazy *z = &l->lazy[i];
        TCGTemp *ts = &s->temps[z->temp];

        if (z->reg >= 0) {
            tcg_out_st(s, ts->type, z->reg, TCG_AREG0, ts->mem_offset);
        } else if (!tcg_out_sti(s, ts->type, z->val,
                                TCG_AREG0, ts->mem_offset)) {
            tcg_debug_assert(ts->type == TCG_TYPE_I64);
            tcg_out_sti(s, TCG_TYPE_I32, z->val, TCG_AREG0, ts->mem_offset);
            tcg_out_sti(s, TCG_TYPE_I32, z->val >> 32,
                        TCG_AREG0, ts->mem_offset + 4);
        }
    }
}

static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
"""),
("""        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
""", """        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
"""),
("""    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if (l->fpu_insn) {
        /*
         * A page fault has to come before""", """    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /*
         * A page fault has to come before"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# 3. The guest
# ---------------------------------------------------------------------------------------------------------------------
s = open(ROOT + "target/i386/tcg/cc_helper.c").read()
a = """target_ulong helper_cc_compute_all(target_ulong dst, target_ulong src1,
                                   target_ulong src2, int op)
{
"""
assert s.count(a) == 1
s = s.replace(a, """static target_ulong cc_compute_all(target_ulong dst, target_ulong src1,
                                   target_ulong src2, int op)
{
""")
a = "(dst * CC_C)"
assert s.count(a) >= 1
s = s.replace(a, "((dst & 1) * CC_C)")
t = open(ROOT + "target/i386/tcg/cc_helper_template.h.inc").read()
b = "    cf = src1;\n"
assert t.count(b) == 2                                   # INC and DEC: only this bit depends on it, also if it is old
t = t.replace(b, "    cf = src1 & CC_C;\n")
open(ROOT + "target/i386/tcg/cc_helper_template.h.inc", "w").write(t)
a = "\nuint32_t cpu_cc_compute_all(CPUX86State *env)\n"
assert s.count(a) == 1
s = s.replace(a, """
target_ulong helper_cc_compute_all(target_ulong dst, target_ulong src1,
                                   target_ulong src2, int op)
{
    /*
     * If there was an exception where the flags were not needed any more, the
     * values can be old ones that do not belong to @op, see tcg_lazy_global().
     * They must not change anything else in EFLAGS.
     */
    return cc_compute_all(dst, src1, src2, op) &
           (CC_O | CC_S | CC_Z | CC_A | CC_P | CC_C);
}
""" + a)
open(ROOT + "target/i386/tcg/cc_helper.c", "w").write(s)
print("lazy: target/i386/tcg/cc_helper.c OK")

sub("target/i386/tcg/translate.c", [
("""    for (i = 0; i < TCG_MAX_PINS; ++i) {
        tcg_pin_global(tcgv_tl_temp(cpu_regs[pinned_regs[i]]), i);
    }
""", """    for (i = 0; i < TCG_MAX_PINS; ++i) {
        tcg_pin_global(tcgv_tl_temp(cpu_regs[pinned_regs[i]]), i);
    }
    tcg_lazy_global(tcgv_tl_temp(cpu_cc_dst));
    tcg_lazy_global(tcgv_tl_temp(cpu_cc_src));
    tcg_lazy_global(tcgv_tl_temp(cpu_cc_src2));
"""),
("""#define SIMD_RING 32
    uint8_t simd_next[2];
""", """#define SIMD_RING 32
    uint8_t simd_next[2];
    /* The XMM/YMM registers are used as 0: env, 1: cpu_xmm, 2: cpu_ymm */
    uint8_t simd_mode;
"""),
("""    memset(dc->simd_next, 0, sizeof(dc->simd_next));
""", """    memset(dc->simd_next, 0, sizeof(dc->simd_next));
    dc->simd_mode = 0;
"""),
# An instruction that reads the flags and stores the result (SETcc) must leave them as they were until the store is
# done.  (QEMU lost them if the store had a page fault.)
("""/* compute eflags.P, trying to store it in reg if not NULL */
static CCPrepare gen_prepare_eflags_p(DisasContext *s, TCGv reg)
{
    gen_compute_eflags(s);
    return (CCPrepare) { .cond = TCG_COND_TSTNE, .reg = cpu_cc_src,
""", """/* The flags for a condition, in cc_src if possible */
static TCGv gen_eflags_for_cc(DisasContext *s)
{
    if (s->cc_op != CC_OP_EFLAGS && s->has_modrm && (s->modrm >> 6) != 3) {
        /* A page fault can still restart the instruction. */
        TCGv flags = tcg_temp_new();

        gen_mov_eflags(s, flags);
        return flags;
    }
    gen_compute_eflags(s);
    return cpu_cc_src;
}

/* compute eflags.P, trying to store it in reg if not NULL */
static CCPrepare gen_prepare_eflags_p(DisasContext *s, TCGv reg)
{
    return (CCPrepare) { .cond = TCG_COND_TSTNE, .reg = gen_eflags_for_cc(s),
"""),
("""    case CC_OP_DYNAMIC:
        gen_compute_eflags(s);
        /* FALLTHRU */
    case CC_OP_EFLAGS:
""", """    case CC_OP_DYNAMIC:
        return (CCPrepare) { .cond = TCG_COND_TSTNE,
                             .reg = gen_eflags_for_cc(s), .imm = CC_S };
    case CC_OP_EFLAGS:
"""),
("""    default:
        gen_compute_eflags(s);
        return (CCPrepare) { .cond = TCG_COND_TSTNE, .reg = cpu_cc_src,
                             .imm = CC_O };
""", """    default:
        return (CCPrepare) { .cond = TCG_COND_TSTNE,
                             .reg = gen_eflags_for_cc(s), .imm = CC_O };
"""),
("""        case JCC_BE:
            gen_compute_eflags(s);
            cc = (CCPrepare) { .cond = TCG_COND_TSTNE, .reg = cpu_cc_src,
                               .imm = CC_Z | CC_C };
""", """        case JCC_BE:
            cc = (CCPrepare) { .cond = TCG_COND_TSTNE,
                               .reg = gen_eflags_for_cc(s),
                               .imm = CC_Z | CC_C };
"""),
("""        case JCC_L:
            gen_compute_eflags(s);
            if (!reg || reg == cpu_cc_src) {
                reg = tcg_temp_new();
            }
            tcg_gen_addi_tl(reg, cpu_cc_src, CC_O - CC_S);
""", """        case JCC_L:
            if (!reg || reg == cpu_cc_src) {
                reg = tcg_temp_new();
            }
            tcg_gen_addi_tl(reg, gen_eflags_for_cc(s), CC_O - CC_S);
"""),
("""        case JCC_LE:
            gen_compute_eflags(s);
            if (!reg || reg == cpu_cc_src) {
                reg = tcg_temp_new();
            }
            tcg_gen_addi_tl(reg, cpu_cc_src, CC_O - CC_S);
""", """        case JCC_LE:
            if (!reg || reg == cpu_cc_src) {
                reg = tcg_temp_new();
            }
            tcg_gen_addi_tl(reg, gen_eflags_for_cc(s), CC_O - CC_S);
"""),
("""    dc->cc_srcT = tcg_temp_new();
""", """    dc->cc_srcT = tcg_temp_new();
    /* This is cc_dst + cc_src: an instruction that is restarted needs both. */
    tcgv_tl_temp(dc->cc_srcT)->lazy = tcgv_tl_temp(cpu_cc_dst)->lazy;
"""),
])
s = open(ROOT + "target/i386/tcg/translate.c").read()
i = s.index("void tcg_x86_init(void)")
j = s.index("\n}\n", i)
s = s[:j] + """
#ifdef TARGET_X86_64
    /* These have to be the last globals. */
    for (i = 0; i < 2 * 16; ++i) {
        static char names[2 * 16][8];

        snprintf(names[i], sizeof(names[i]), "%cmm%d", "xy"[i / 16], i % 16);
        cpu_vec[i / 16][i % 16] =
            tcg_global_mem_new_vec(i < 16 ? TCG_TYPE_V128 : TCG_TYPE_V256,
                                   tcg_env, ZMM_OFFSET(i % 16), names[i]);
        tcg_lazy_global(tcgv_vec_temp(cpu_vec[i / 16][i % 16]));
    }
#endif""" + s[j:]
a = "static TCGv cpu_regs[CPU_NB_REGS];\n"
assert s.count(a) == 1
s = s.replace(a, a + """/* The same registers as 128 and 256 bits, only one of them at a time */
static TCGv_vec cpu_vec[2][16];
""")
open(ROOT + "target/i386/tcg/translate.c", "w").write(s)
print("lazy: target/i386/tcg/translate.c vector globals OK")

s = open(ROOT + "target/i386/tcg/simd-host.c.inc").read()


def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a)
    s = s.replace(a, b)


rep("""static TCGv_vec simd_get(DisasContext *s, int reg, TCGType t)
{
    TCGv_vec v = simd_temp(s, t);

    tcg_gen_ld_vec(v, tcg_env, ZMM_OFFSET(reg));
    return v;
}

static void simd_put(DisasContext *s, int reg, TCGv_vec v)
{
    tcg_gen_st_vec(v, tcg_env, ZMM_OFFSET(reg));
}
""", """static void simd_set_mode(DisasContext *s, int mode)
{
    if (s->simd_mode != mode) {
        if (s->simd_mode) {
            tcg_gen_x86_vec_flush();
        }
        s->simd_mode = mode;
        if (mode) {
            tcg_ctx->lazy_vec_used = true;
        }
    }
}

/* The next instruction uses CPUX86State.xmm_regs. */
static void gen_simd_env(DisasContext *s)
{
    simd_set_mode(s, 0);
}

static TCGv_vec simd_get(DisasContext *s, int reg, TCGType t)
{
    int k = t == TCG_TYPE_V256;

    simd_set_mode(s, k + 1);
    return cpu_vec[k][reg];
}

/*
 * SSE instructions leave bits 128 to 255 alone, AVX instructions with 128 bits
 * set them to zero.  The first use the 128 bit globals, the others only those
 * with 256 bits.
 */
static void simd_put(DisasContext *s, int reg, TCGv_vec v)
{
    int k = tcgv_vec_temp(v)->base_type == TCG_TYPE_V256;

    simd_set_mode(s, k + 1);
    tcg_gen_mov_vec(cpu_vec[k][reg], v);
}
""")
rep("""    enc = XS_MAP(s->opmap) | XS_PP(pp) | b;
    if (vex) {
""", """    enc = XS_MAP(s->opmap) | XS_PP(pp) | b;
    if (simd_sets_fp_flags(s->opmap, b)) {
        enc |= XS_FP;
    }
    if (vex) {
""")
rep("""/* Returns false if the instruction has to be translated in another way. */
static bool simd_host_insn(DisasContext *s, X86DecodedInsn *decode)
""", """/* Can it set the exception flags in MXCSR? */
static bool simd_sets_fp_flags(int map, uint8_t b)
{
    switch (map) {
    case 1:
        return b == 0x51 || (b >= 0x58 && b <= 0x5f) || b == 0xc2 || b == 0xe6 || (b >= 0x2a && b <= 0x2f) ||
               b == 0x7c || b == 0x7d || b == 0xd0;
    case 2:
        return b == 0x13 || (b >= 0x96 && b <= 0xbf);
    default:
        return (b >= 0x08 && b <= 0x0b) || b == 0x1d || b == 0x40 || b == 0x41;
    }
}

/* Returns false if the instruction has to be translated in another way. */
static bool simd_host_insn(DisasContext *s, X86DecodedInsn *decode)
""")
rep("""XS_MAP(3) | XS_PP(1) | 0x1d | XS_MR |""", """XS_MAP(3) | XS_PP(1) | 0x1d | XS_MR | XS_FP |""")
i = s.rindex("#else")
s = s[:i] + s[i:].replace("#else\n", "#else\nstatic void gen_simd_env(DisasContext *s)\n{\n}\n\n", 1)
open(ROOT + "target/i386/tcg/simd-host.c.inc", "w").write(s)
print("lazy: target/i386/tcg/simd-host.c.inc OK")

sub("target/i386/tcg/decode-new.c.inc", [
("""    if (s->prefix & PREFIX_LOCK) {
        assert(decode.op[0].has_ea && !decode.op[2].has_ea);
""", """    if (s->prefix & PREFIX_LOCK) {
        if (decode.op[0].unit == X86_OP_SSE || decode.op[1].unit == X86_OP_SSE ||
            decode.op[2].unit == X86_OP_SSE) {
            gen_simd_env(s);
        }
        assert(decode.op[0].has_ea && !decode.op[2].has_ea);
"""),
("""        /* All done. */
    } else {
""", """        /* All done. */
    } else {
        if (decode.op[0].unit == X86_OP_SSE || decode.op[1].unit == X86_OP_SSE ||
            decode.op[2].unit == X86_OP_SSE ||
            (s->opmap == 1 && decode.b == 0x77)) {
            gen_simd_env(s);
        }
"""),
])
