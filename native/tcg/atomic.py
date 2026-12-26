#!/usr/bin/env python3
"""atomic.py <qemu-src> (after flat.py, base.py): locked operations of the guest are locked operations of the host.

Programs with several threads use them all the time: each lock, each counter of references.  QEMU calls a function for each
of them, which looks up the address, and the registers of the guest go to memory and back.  Now the usual check of the
address is enough, and the instruction is used as it is.  If the check fails for another reason than a page that is not in
the table yet (code in the page, a device, an address that is not aligned), the instruction starts again in a version of the
block that calls the function: see bail.py.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("atomic.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("atomic: %s OK" % path)


sub("tcg/i386/tcg-target-opc.h.inc", [("""/* x87 and MMX instructions of the guest, see target/i386/tcg/x87-host.c.inc */
""", """/*
 * Locked operations, see x86_gen_atomic() in tcg-op-ldst.c.
 *   xadd:    outputs: address in the host, scratch, result;     inputs: data, address; constants: MemOpIdx, kind
 *   loop:    outputs: address in the host, old and new value;   inputs: data, address; constants: MemOpIdx, kind
 *   cmpxchg: outputs: address in the host, old value;           inputs: to compare, new value, address; constant: MemOpIdx
 * The result can be in the register of the guest that the instruction writes:
 * it must not change before the address has been checked, as the instruction
 * can start again.  RAX is never such a register.
 */
DEF(x86_atomic_xadd, 3, 2, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_atomic_loop, 3, 2, 2, TCG_OPF_SIDE_EFFECTS)
DEF(x86_atomic_cmpxchg, 2, 3, 1, TCG_OPF_SIDE_EFFECTS)

/* x87 and MMX instructions of the guest, see target/i386/tcg/x87-host.c.inc */
""")])
sub("tcg/i386/tcg-target-con-set.h", [("""C_N2_I2(r, r, r, r)
""", """C_N2_I2(r, r, r, r)
C_N3_I2(r, r, r, re, r)
C_N3_I2(r, a, r, Ne, N)
C_N2_I3(r, a, Ni, N, N)
""")])
sub("tcg/i386/tcg-target-con-str.h", [("""REGS('q', ALL_BYTEL_REGS)     /* regs that can be used as a byte operand */
""", """REGS('q', ALL_BYTEL_REGS)     /* regs that can be used as a byte operand */
REGS('N', ALL_GENERAL_REGS & ~(1u << TCG_REG_EAX))  /* input if RAX is an output */
""")])
sub("include/tcg/tcg.h", [
("""    bool ga_more;               /* the current access is the first of a group */
""", """    bool ga_more;               /* the current access is the first of a group */
    bool atomic_unused;         /* nobody needs the result of this locked operation */
"""),
("extern const intptr_t tcg_guest_cc_ofs,", """/* Kinds of x86_atomic_xadd, and of x86_atomic_loop: the arithmetic operation of the host + 8 for the old value */
#define X86_ATOMIC_fetch_add    0
#define X86_ATOMIC_add_fetch    1
#define X86_ATOMIC_xchg         2
#define X86_ATOMIC_or_fetch     (16 + 1)
#define X86_ATOMIC_and_fetch    (16 + 4)
#define X86_ATOMIC_xor_fetch    (16 + 6)
#define X86_ATOMIC_fetch_or     (16 + 8 + 1)
#define X86_ATOMIC_fetch_and    (16 + 8 + 4)
#define X86_ATOMIC_fetch_xor    (16 + 8 + 6)
#define X86_ATOMIC_fetch_smin   (-1)
#define X86_ATOMIC_fetch_umin   (-1)
#define X86_ATOMIC_fetch_smax   (-1)
#define X86_ATOMIC_fetch_umax   (-1)
#define X86_ATOMIC_smin_fetch   (-1)
#define X86_ATOMIC_umin_fetch   (-1)
#define X86_ATOMIC_smax_fetch   (-1)
#define X86_ATOMIC_umax_fetch   (-1)
extern const intptr_t tcg_guest_cc_ofs,"""),
])

# A page fault in an instruction that runs alone (a locked operation with an address that is not aligned): the flags of the
# guest and its direction flag have to go back to env->eflags as after every other run, or the program loses them.
sub("accel/tcg/cpu-exec.c", [("""    if (sigsetjmp(cpu->jmp_env, 0) == 0) {
        start_exclusive();
""", """    start_exclusive();
    cpu_exec_enter(cpu);
    if (sigsetjmp(cpu->jmp_env, 0) == 0) {
"""), ("""        cpu_exec_enter(cpu);
        /* execute the generated code */
        trace_exec_tb(tb, pc);
        cpu_tb_exec(cpu, tb, &tb_exit);
        cpu_exec_exit(cpu);
    } else {
        cpu_exec_longjmp_cleanup(cpu);
    }
""", """        /* execute the generated code */
        trace_exec_tb(tb, pc);
        cpu_tb_exec(cpu, tb, &tb_exit);
    } else {
        cpu_exec_longjmp_cleanup(cpu);
    }
    cpu_exec_exit(cpu);
""")])

# ---------------------------------------------------------------------------------------------------------------------
s = open(ROOT + "tcg/tcg.c").read()
for a, b in (
    ("#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2),\n",
     "#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2),\n"
     "#define C_N2_I3(O1, O2, I1, I2, I3)     C_PFX5(c_n2_i3_, O1, O2, I1, I2, I3),\n"
     "#define C_N3_I2(O1, O2, O3, I1, I2)     C_PFX5(c_n3_i2_, O1, O2, O3, I1, I2),\n"),
    ("#undef C_N2_I2\n", "#undef C_N2_I2\n#undef C_N2_I3\n#undef C_N3_I2\n"),
    ("""#define C_N2_I2(O1, O2, I1, I2)         { 2, 2, { "&" #O1, "&" #O2, #I1, #I2 } },\n""",
     """#define C_N2_I2(O1, O2, I1, I2)         { 2, 2, { "&" #O1, "&" #O2, #I1, #I2 } },\n"""
     """#define C_N2_I3(O1, O2, I1, I2, I3)     { 2, 3, { "&" #O1, "&" #O2, #I1, #I2, #I3 } },\n"""
     """#define C_N3_I2(O1, O2, O3, I1, I2)     { 3, 2, { "&" #O1, "&" #O2, "&" #O3, #I1, #I2 } },\n"""),
    ("#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2)\n",
     "#define C_N2_I2(O1, O2, I1, I2)         C_PFX4(c_n2_i2_, O1, O2, I1, I2)\n"
     "#define C_N2_I3(O1, O2, I1, I2, I3)     C_PFX5(c_n2_i3_, O1, O2, I1, I2, I3)\n"
     "#define C_N3_I2(O1, O2, O3, I1, I2)     C_PFX5(c_n3_i2_, O1, O2, O3, I1, I2)\n"),
):
    n = s.count(a)
    if n != (2 if a.startswith("#undef") else 1):
        sys.exit("atomic.py: tcg.c: %d x %s" % (n, a))
    s = s.replace(a, b)
open(ROOT + "tcg/tcg.c", "w").write(s)
sub("tcg/tcg.c", [
("""    case INDEX_op_x86_fpm_next:
        return true;
    default:
        return false;
    }
}
""", """    case INDEX_op_x86_fpm_next:
    case INDEX_op_x86_atomic_xadd:
    case INDEX_op_x86_atomic_loop:
    case INDEX_op_x86_atomic_cmpxchg:
        return true;
    default:
        return false;
    }
}
"""),
("""        case INDEX_op_mb:
            continue;

        case INDEX_op_call:
            {
                int flags = tcg_call_flags(op);
""", """        case INDEX_op_mb:
            continue;
        case INDEX_op_x86_atomic_xadd:
        case INDEX_op_x86_atomic_loop:
        case INDEX_op_x86_atomic_cmpxchg:
            /* x86_atomic_is_first() has made sure of that. */
            tcg_debug_assert(restart_ok);
            restart_ok = false;
            for (int i = 0; i < def->nb_oargs; i++) {
                ga_new_value(s, arg_temp(op->args[i]));
            }
            continue;

        case INDEX_op_call:
            {
                int flags = tcg_call_flags(op);
"""),
("""        s->ga_more = !(arg_life & DEAD_ARG);
""", """        s->ga_more = !(arg_life & DEAD_ARG);
        s->atomic_unused = nb_oargs == 3 && IS_DEAD_ARG(1) && IS_DEAD_ARG(2);
"""),
])
sub("tcg/optimize.c", [("""        case INDEX_op_x86_guest_fpm:
            /* Opcodes that touch guest memory stop the mb optimization.  */
""", """        case INDEX_op_x86_guest_fpm:
        case INDEX_op_x86_atomic_xadd:
        case INDEX_op_x86_atomic_loop:
        case INDEX_op_x86_atomic_cmpxchg:
            /* Opcodes that touch guest memory stop the mb optimization.  */
""")])

# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/tcg-op-ldst.c", [
("""typedef void (*gen_atomic_cx_i32)(""", """#if defined(__x86_64__) && TCG_TARGET_REG_BITS == 64
/*
 * Is the next operation the first access to memory of this instruction, and did
 * nothing else happen before it?  Only then can the instruction start again.
 */
static bool x86_atomic_is_first(void)
{
    for (TCGOp *op = tcg_last_op(); op; op = QTAILQ_PREV(op, link)) {
        int nb_oargs = op->opc == INDEX_op_call ? TCGOP_CALLO(op) : tcg_op_defs[op->opc].nb_oargs;

        for (int i = 0; i < nb_oargs; i++) {
            if (arg_temp(op->args[i])->kind == TEMP_GLOBAL) {
                return false;
            }
        }
        switch (op->opc) {
        case INDEX_op_insn_start:
            return true;
        case INDEX_op_call:
            if (!(tcg_call_flags(op) & TCG_CALL_NO_SIDE_EFFECTS)) {
                return false;
            }
            break;
        default:
            if (tcg_op_defs[op->opc].flags &
                (TCG_OPF_SIDE_EFFECTS | TCG_OPF_BB_END | TCG_OPF_CALL_CLOBBER)) {
                return false;
            }
            break;
        }
    }
    return false;
}

/* @val2: for compare and exchange, or NULL.  Returns false if the helper function has to do it. */
static bool x86_gen_atomic(int kind, TCGType type, TCGTemp *ret, TCGTemp *addr,
                           TCGTemp *val, TCGTemp *val2, TCGArg idx, MemOp memop)
{
    static int enabled = -1;
    TCGTemp *host;
    MemOpIdx oi;
    TCGOp *op;

    if (enabled < 0) {
        const char *e = getenv("UWP_ATOMIC");

        enabled = !e || e[0] != '0';
    }
    if (!enabled || kind < 0 || !tcg_use_softmmu || tcg_ctx->bail_slot < 0 || (memop & MO_BSWAP) ||
        tcg_ctx->addr_type != TCG_TYPE_I64 || !x86_atomic_is_first()) {
        return false;
    }
    memop &= MO_SIZE;
    oi = make_memop_idx(memop | (memop ? MO_ALIGN : 0), idx);
    host = tcgv_i64_temp(tcg_temp_ebb_new_i64());
    if (val2) {
        op = tcg_emit_op(INDEX_op_x86_atomic_cmpxchg, 6);
        op->args[0] = temp_arg(host);
        op->args[1] = temp_arg(ret);
        op->args[2] = temp_arg(val);
        op->args[3] = temp_arg(val2);
        op->args[4] = temp_arg(addr);
        op->args[5] = oi;
    } else if (kind < 16) {
        op = tcg_emit_op(INDEX_op_x86_atomic_xadd, 7);
        op->args[0] = temp_arg(host);
        op->args[1] = temp_arg(tcgv_i64_temp(tcg_temp_ebb_new_i64()));
        op->args[2] = temp_arg(ret);
        op->args[3] = temp_arg(val);
        op->args[4] = temp_arg(addr);
        op->args[5] = oi;
        op->args[6] = kind;
    } else {
        /* The other one of the two values */
        TCGTemp *t = type == TCG_TYPE_I64 ? tcgv_i64_temp(tcg_temp_ebb_new_i64())
                                          : tcgv_i32_temp(tcg_temp_ebb_new_i32());

        op = tcg_emit_op(INDEX_op_x86_atomic_loop, 7);
        op->args[0] = temp_arg(host);
        op->args[1] = temp_arg(kind & 8 ? ret : t);
        op->args[2] = temp_arg(kind & 8 ? t : ret);
        op->args[3] = temp_arg(val);
        op->args[4] = temp_arg(addr);
        op->args[5] = oi;
        op->args[6] = kind;
    }
    TCGOP_TYPE(op) = type;
    return true;
}
#else
static bool x86_gen_atomic(int kind, TCGType type, TCGTemp *ret, TCGTemp *addr,
                           TCGTemp *val, TCGTemp *val2, TCGArg idx, MemOp memop)
{
    return false;
}
#endif

typedef void (*gen_atomic_cx_i32)("""),
("""    memop = tcg_canonicalize_memop(memop, 0, 0);
    gen = table_cmpxchg[memop & (MO_SIZE | MO_BSWAP)];
    tcg_debug_assert(gen != NULL);

""", """    memop = tcg_canonicalize_memop(memop, 0, 0);
    if (x86_gen_atomic(0, TCG_TYPE_I32, tcgv_i32_temp(retv), addr, tcgv_i32_temp(cmpv),
                       tcgv_i32_temp(newv), idx, memop)) {
        if (memop & MO_SIGN) {
            tcg_gen_ext_i32(retv, retv, memop);
        }
        return;
    }
    gen = table_cmpxchg[memop & (MO_SIZE | MO_BSWAP)];
    tcg_debug_assert(gen != NULL);

"""),
("""        memop = tcg_canonicalize_memop(memop, 1, 0);
        gen = table_cmpxchg[memop & (MO_SIZE | MO_BSWAP)];
""", """        memop = tcg_canonicalize_memop(memop, 1, 0);
        if (x86_gen_atomic(0, TCG_TYPE_I64, tcgv_i64_temp(retv), addr, tcgv_i64_temp(cmpv),
                           tcgv_i64_temp(newv), idx, memop)) {
            return;
        }
        gen = table_cmpxchg[memop & (MO_SIZE | MO_BSWAP)];
"""),
("""static void do_atomic_op_i32(TCGv_i32 ret, TCGTemp *addr, TCGv_i32 val,
                             TCGArg idx, MemOp memop, void * const table[])
{
""", """static void do_atomic_op_i32(TCGv_i32 ret, TCGTemp *addr, TCGv_i32 val,
                             TCGArg idx, MemOp memop, void * const table[], int kind)
{
"""),
("""    gen = table[memop & (MO_SIZE | MO_BSWAP)];
    tcg_debug_assert(gen != NULL);

""", """    if (x86_gen_atomic(kind, TCG_TYPE_I32, tcgv_i32_temp(ret), addr, tcgv_i32_temp(val), NULL, idx, memop)) {
        if (memop & MO_SIGN) {
            tcg_gen_ext_i32(ret, ret, memop);
        }
        return;
    }
    gen = table[memop & (MO_SIZE | MO_BSWAP)];
    tcg_debug_assert(gen != NULL);

"""),
("""static void do_atomic_op_i64(TCGv_i64 ret, TCGTemp *addr, TCGv_i64 val,
                             TCGArg idx, MemOp memop, void * const table[])
{
""", """static void do_atomic_op_i64(TCGv_i64 ret, TCGTemp *addr, TCGv_i64 val,
                             TCGArg idx, MemOp memop, void * const table[], int kind)
{
"""),
("""        gen_atomic_op_i64 gen = table[memop & (MO_SIZE | MO_BSWAP)];

        if (gen) {
""", """        gen_atomic_op_i64 gen = table[memop & (MO_SIZE | MO_BSWAP)];

        if (x86_gen_atomic(kind, TCG_TYPE_I64, tcgv_i64_temp(ret), addr, tcgv_i64_temp(val), NULL, idx, memop)) {
            return;
        }
        if (gen) {
"""),
("""        do_atomic_op_i32(r32, addr, v32, idx, memop & ~MO_SIGN, table);
""", """        do_atomic_op_i32(r32, addr, v32, idx, memop & ~MO_SIGN, table, kind);
"""),
("""        do_atomic_op_i32(ret, addr, val, idx, memop, table_##NAME);     \\
""", """        do_atomic_op_i32(ret, addr, val, idx, memop, table_##NAME, X86_ATOMIC_##NAME); \\
"""),
("""        do_atomic_op_i64(ret, addr, val, idx, memop, table_##NAME);     \\
""", """        do_atomic_op_i64(ret, addr, val, idx, memop, table_##NAME, X86_ATOMIC_##NAME); \\
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
""", """/*
 * The address of a locked operation: @g becomes the address in the host.  The
 * slow path never does the operation itself: see tcg_out_x86_group_slow().
 */
static void tcg_out_x86_atomic_check(TCGContext *s, TCGReg addr, TCGReg g, TCGReg t, MemOpIdx oi, TCGType type)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, 0, addr, g, oi, type, false);
    int hi = memop_size(get_memop(oi)) - 1, k;

    tcg_debug_assert(s->bail_slot >= 0);
    l->fpu_insn = 0;
    l->disp = 0;
    l->group = true;
    l->check = tcg_splitwx_to_rx(s->code_ptr);
    l->bail_pc = s->bail_pc;
    l->bail_cc = s->bail_cc;
    /* x86_group_fill() finds out what is wrong, also with the alignment. */
    l->own_check = false;
    if ((k = tcg_flat_table(s, oi)) >= 0) {
        tcg_out_flat_check(s, l, k, addr, g, t, 0, oi, true, 0, hi);
    } else {
        tcg_out_tlb_cmp(s, addr, 0, g, t, oi, true, 0, hi);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
        tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
        tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);
    }
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

/* The prefixes and the lowest bit of the operation code for this size */
static int x86_atomic_opc(MemOp size)
{
    return size == MO_8 ? P_REXB_R : size == MO_16 ? 1 + P_DATA16 : size == MO_64 ? 1 + P_REXW : 1;
}

/* lock op [g], data */
static void tcg_out_x86_lock_op(TCGContext *s, int op, MemOp size, TCGReg g, TCGArg data, bool is_const)
{
    int pre = x86_atomic_opc(size);

    tcg_out8(s, 0xf0);
    if (!is_const) {
        tcg_out_modrm_offset(s, (op << 3) + pre, data, g, 0);
    } else if (size == MO_8) {
        tcg_out_modrm_offset(s, OPC_ARITH_EbIb, op, g, 0);
        tcg_out8(s, data);
    } else if ((int32_t)data == (int8_t)data) {
        tcg_out_modrm_offset(s, OPC_ARITH_EvIb + pre - 1, op, g, 0);
        tcg_out8(s, data);
    } else {
        tcg_out_modrm_offset(s, OPC_ARITH_EvIz + pre - 1, op, g, 0);
        if (size == MO_16) {
            tcg_out16(s, data);
        } else {
            tcg_out32(s, data);
        }
    }
}

static void tcg_out_x86_atomic_ext(TCGContext *s, MemOp size, TCGReg r)
{
    if (size == MO_8) {
        tcg_out_ext8u(s, r, r);
    } else if (size == MO_16) {
        tcg_out_ext16u(s, r, r);
    }
}

static void tcg_out_x86_atomic_xadd(TCGContext *s, TCGType type, const TCGArg *args, bool is_const)
{
    TCGReg g = args[0], r = args[2];
    TCGArg data = args[3];
    MemOp size = get_memop(args[5]) & MO_SIZE;
    int rexw = type == TCG_TYPE_I64 ? P_REXW : 0;

    tcg_out_x86_atomic_check(s, args[4], g, args[1], args[5], type);
    if (s->atomic_unused && args[6] != X86_ATOMIC_xchg) {
        tcg_out_x86_lock_op(s, ARITH_ADD, size, g, data, is_const);
        return;
    }
    if (is_const) {
        tcg_out_movi(s, type, r, data);
    } else {
        tcg_out_mov(s, type, r, data);
    }
    if (args[6] == X86_ATOMIC_xchg) {
        tcg_out_modrm_offset(s, 0x86 + x86_atomic_opc(size), r, g, 0);
    } else {
        tcg_out8(s, 0xf0);
        tcg_out_modrm_offset(s, (0xc0 | P_EXT) + x86_atomic_opc(size), r, g, 0);
    }
    if (args[6] == X86_ATOMIC_add_fetch) {
        if (is_const) {
            tgen_arithi(s, ARITH_ADD + rexw, r, data, 0);
        } else {
            tgen_arithr(s, ARITH_ADD + rexw, r, data);
        }
    }
    tcg_out_x86_atomic_ext(s, size, r);
}

static void tcg_out_x86_atomic_loop(TCGContext *s, TCGType type, const TCGArg *args, bool is_const)
{
    TCGReg g = args[0], old = args[1], new = args[2];
    TCGArg data = args[3];
    MemOp size = get_memop(args[5]) & MO_SIZE;
    int rexw = type == TCG_TYPE_I64 ? P_REXW : 0, op = args[6] & 7;
    tcg_insn_unit *again;

    tcg_debug_assert(old == TCG_REG_EAX);
    tcg_out_x86_atomic_check(s, args[4], g, old, args[5], type);
    if (s->atomic_unused) {
        tcg_out_x86_lock_op(s, op, size, g, data, is_const);
        return;
    }
    if (size >= MO_32) {
        tcg_out_ld(s, type, old, g, 0);
    } else {
        tcg_out_modrm_offset(s, size == MO_8 ? OPC_MOVZBL : OPC_MOVZWL, old, g, 0);
    }
    again = s->code_ptr;
    tcg_out_mov(s, type, new, old);
    if (is_const) {
        tgen_arithi(s, op + rexw, new, data, 0);
    } else {
        tgen_arithr(s, op + rexw, new, data);
    }
    tcg_out8(s, 0xf0);
    tcg_out_modrm_offset(s, (0xb0 | P_EXT) + x86_atomic_opc(size), new, g, 0);
    tcg_out8(s, OPC_JCC_short + JCC_JNE);
    tcg_out8(s, again - s->code_ptr - 1);
    if (!(args[6] & 8)) {
        tcg_out_x86_atomic_ext(s, size, new);
    }
}

static void tcg_out_x86_atomic_cmpxchg(TCGContext *s, TCGType type, const TCGArg *args, bool is_const)
{
    TCGReg g = args[0], old = args[1];
    MemOp size = get_memop(args[5]) & MO_SIZE;

    tcg_debug_assert(old == TCG_REG_EAX);
    tcg_out_x86_atomic_check(s, args[4], g, old, args[5], type);
    if (is_const) {
        tcg_out_movi(s, type, old, args[2]);
    } else {
        tcg_out_mov(s, type, old, args[2]);
    }
    tcg_out8(s, 0xf0);
    tcg_out_modrm_offset(s, (0xb0 | P_EXT) + x86_atomic_opc(size), args[3], g, 0);
    tcg_out_x86_atomic_ext(s, size, old);
}

static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
"""),
("""    case INDEX_op_x86_fpu_host:
        tcg_out_x86_fpu_check(s, a0, FPU_TO_HOST);
""", """    case INDEX_op_x86_atomic_xadd:
        tcg_out_x86_atomic_xadd(s, type, args, const_args[3]);
        break;
    case INDEX_op_x86_atomic_loop:
        tcg_out_x86_atomic_loop(s, type, args, const_args[3]);
        break;
    case INDEX_op_x86_atomic_cmpxchg:
        tcg_out_x86_atomic_cmpxchg(s, type, args, const_a2);
        break;
    case INDEX_op_x86_fpu_host:
        tcg_out_x86_fpu_check(s, a0, FPU_TO_HOST);
"""),
("""    case INDEX_op_x86_ld:
        return C_N2_O1_I1(r, r, r, r);
""", """    case INDEX_op_x86_atomic_xadd:
        return C_N3_I2(r, r, r, re, r);
    case INDEX_op_x86_atomic_loop:
        return C_N3_I2(r, a, r, Ne, N);
    case INDEX_op_x86_atomic_cmpxchg:
        return C_N2_I3(r, a, Ni, N, N);
    case INDEX_op_x86_ld:
        return C_N2_O1_I1(r, r, r, r);
"""),
])
