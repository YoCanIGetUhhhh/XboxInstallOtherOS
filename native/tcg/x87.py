#!/usr/bin/env python3
"""x87.py <qemu-src> (after group.py): x87 and MMX instructions of the guest run on the x87 unit of the host CPU.

Old programs (nearly all 32-bit games up to about 2005) compute with the x87 unit. The stock translator calls C functions
with software floating point for each instruction, about 100 times slower than the real thing. Here the x87 registers of
the host CPU simply are those of the guest while generated code runs, and the instructions are used as they are. The
state moves between the CPU and CPUX86State only when C code needs it. MMX shares these registers and works the same way.

UWP_SIMD=0 in the environment switches this off together with simd.py.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("x87.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("x87: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. TCG operations
# ---------------------------------------------------------------------------------------------------------------------
s = open(ROOT + "tcg/i386/tcg-target-opc.h.inc").read()
s += r'''
/* x87 and MMX instructions of the guest, see target/i386/tcg/x87-host.c.inc */
DEF(x86_fpu_host, 0, 0, 1, TCG_OPF_NOT_PRESENT)
DEF(x86_fpu_env, 0, 0, 1, TCG_OPF_NOT_PRESENT)
DEF(x86_fpu_insn, 0, 0, 1, TCG_OPF_NOT_PRESENT)
DEF(x86_fpu_insn_env, 0, 0, 2, TCG_OPF_NOT_PRESENT)
DEF(x86_fpu_insn_ax, 1, 0, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_fpu_from_gpr, 0, 1, 1, 0)
DEF(x86_fpu_to_gpr, 1, 0, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_fpu_cmov, 0, 1, 1, 0)
DEF(x86_fpu_from_vec, 0, 1, 1, 0)
DEF(x86_fpu_to_vec, 1, 1, 2, 0)
DEF(x86_fpu_ldcw, 0, 1, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_guest_fpm, 0, 1, 2, TCG_OPF_SIDE_EFFECTS)
/* its final forms, see tcg_group_guest_mem() */
DEF(x86_fpm, 2, 1, 3, TCG_OPF_SIDE_EFFECTS)
DEF(x86_fpm_next, 0, 2, 2, TCG_OPF_SIDE_EFFECTS)
'''
open(ROOT + "tcg/i386/tcg-target-opc.h.inc", "w").write(s)

sub("tcg/i386/tcg-target-con-set.h", [
("C_O0_I2(x, r)\n", "C_O0_I2(x, r)\nC_O0_I2(r, r)\nC_O1_I0(a)\nC_O1_I0(r)\nC_N2_I1(r, r, r)\nC_O0_I1(x)\nC_O1_I1(x, 0)\n"),
])

sub("include/tcg/x86-simd.h", [(
"""#ifdef __x86_64__
/* Does this host have""",
"""/*
 * x87 and MMX instructions with an operand in memory, or in a general
 * register: opcode, ModRM.reg, opcode map (0 for the x87 opcodes).
 */
#define FPM_REG(r)      ((uint32_t)(r) << 8)
#define FPM_MAP(m)      ((uint32_t)(m) << 12)
#define FPM_IMM(i)      (1u << 14 | (uint32_t)((i) & 0xff) << 24)
#define FPM_STORE       (1u << 15)
#define FPM_W           (1u << 16)
/* x86_fpu_insn_ax: take ZF, PF and CF from the host's EFLAGS */
#define FPU_AX_FLAGS    (1ull << 48)

#ifdef __x86_64__
/* Bring the state into the CPU, or into CPUArchState; @ofs: a flag there that says where it is */
void tcg_gen_x86_fpu_host(intptr_t ofs);
void tcg_gen_x86_fpu_env(intptr_t ofs);
/* Up to six bytes, the first one is the lowest; their number is in the highest byte */
void tcg_gen_x86_fpu_insn(uint64_t insn);
void tcg_gen_x86_fpu_insn_env(uint32_t insn, intptr_t ofs);
void tcg_gen_x86_fpu_insn_ax(TCGv_i64 r, uint64_t insn);
void tcg_gen_x86_fpu_from_gpr(TCGv_i64 a, uint32_t insn);
void tcg_gen_x86_fpu_to_gpr(TCGv_i64 r, uint32_t insn);
/* FCMOVNE ST, ST(i) if a is not zero */
void tcg_gen_x86_fpu_cmov(TCGv_i64 a, int i);
/* Load the control word @a, @ofs: the copy in CPUArchState */
void tcg_gen_x86_fpu_ldcw(TCGv_i64 a, intptr_t ofs);
void tcg_gen_x86_guest_fpm(TCGv_i64 addr, TCGArg idx, MemOp memop, uint32_t insn);
/* Between MMX and XMM: opcode, prefix (as XS_PP) << 8, MMX register << 10.  @ofs: MMX operand in CPUArchState, or -1 */
void tcg_gen_x86_fpu_from_vec(TCGv_vec a, uint32_t insn);
void tcg_gen_x86_fpu_to_vec(TCGv_vec r, TCGv_vec a, uint32_t insn, intptr_t ofs);

/* Does this host have""")])

s = open(ROOT + "tcg/tcg-op-vec.c").read()
a = """void tcg_gen_x86_guest_ld_vec(TCGv_vec r, TCGv_i64 addr, TCGArg idx, MemOp memop)
"""
assert s.count(a) == 1
s = s.replace(a, r'''void tcg_gen_x86_fpu_host(intptr_t ofs)
{
    tcg_gen_op1(INDEX_op_x86_fpu_host, TCG_TYPE_I64, ofs);
}

void tcg_gen_x86_fpu_env(intptr_t ofs)
{
    tcg_gen_op1(INDEX_op_x86_fpu_env, TCG_TYPE_I64, ofs);
}

void tcg_gen_x86_fpu_insn(uint64_t insn)
{
    tcg_gen_op1(INDEX_op_x86_fpu_insn, TCG_TYPE_I64, insn);
}

void tcg_gen_x86_fpu_insn_env(uint32_t insn, intptr_t ofs)
{
    tcg_gen_op2(INDEX_op_x86_fpu_insn_env, TCG_TYPE_I64, insn, ofs);
}

void tcg_gen_x86_fpu_insn_ax(TCGv_i64 r, uint64_t insn)
{
    tcg_gen_op2(INDEX_op_x86_fpu_insn_ax, TCG_TYPE_I64, tcgv_i64_arg(r), insn);
}

void tcg_gen_x86_fpu_from_gpr(TCGv_i64 a, uint32_t insn)
{
    tcg_gen_op2(INDEX_op_x86_fpu_from_gpr, TCG_TYPE_I64, tcgv_i64_arg(a), insn);
}

void tcg_gen_x86_fpu_to_gpr(TCGv_i64 r, uint32_t insn)
{
    tcg_gen_op2(INDEX_op_x86_fpu_to_gpr, TCG_TYPE_I64, tcgv_i64_arg(r), insn);
}

void tcg_gen_x86_fpu_from_vec(TCGv_vec a, uint32_t insn)
{
    vec_gen_2(INDEX_op_x86_fpu_from_vec, vec_type(a), 0, tcgv_vec_arg(a), insn);
}

void tcg_gen_x86_fpu_to_vec(TCGv_vec r, TCGv_vec a, uint32_t insn, intptr_t ofs)
{
    vec_gen_4(INDEX_op_x86_fpu_to_vec, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), insn, ofs);
}

void tcg_gen_x86_fpu_cmov(TCGv_i64 a, int i)
{
    tcg_gen_op2(INDEX_op_x86_fpu_cmov, TCG_TYPE_I64, tcgv_i64_arg(a), i);
}

void tcg_gen_x86_fpu_ldcw(TCGv_i64 a, intptr_t ofs)
{
    tcg_gen_op2(INDEX_op_x86_fpu_ldcw, TCG_TYPE_I64, tcgv_i64_arg(a), ofs);
}

void tcg_gen_x86_guest_fpm(TCGv_i64 addr, TCGArg idx, MemOp memop, uint32_t insn)
{
    tcg_gen_op3(INDEX_op_x86_guest_fpm, TCG_TYPE_I64, tcgv_i64_arg(addr),
                make_memop_idx(memop, idx), insn);
}

''' + a)
open(ROOT + "tcg/tcg-op-vec.c", "w").write(s)
print("x87: tcg/tcg-op-vec.c OK")

sub("tcg/optimize.c", [(
"""        case INDEX_op_x86_guest_st_vec:
            /* Opcodes that touch guest memory stop the mb optimization.  */
""",
"""        case INDEX_op_x86_guest_st_vec:
        case INDEX_op_x86_guest_fpm:
            /* Opcodes that touch guest memory stop the mb optimization.  */
"""),
])
s = open(ROOT + "tcg/optimize.c").read()
a = "        case INDEX_op_x86_guest_ld_vec:\n"
assert s.count(a) == 1
s = s.replace(a, """        case INDEX_op_x86_fpu_insn_env:
            /* This writes to CPUArchState. */
            remove_mem_copy_all(&ctx);
            done = finish_folding(&ctx, op);
            break;
""" + a)
open(ROOT + "tcg/optimize.c", "w").write(s)

s = open(ROOT + "tcg/tcg.c").read()


def rep(a, b, n=1):
    global s
    if s.count(a) != n:
        sys.exit("x87.py: tcg/tcg.c: expected %d match(es), found %d for:\n%s" % (n, s.count(a), a))
    s = s.replace(a, b)


rep("""#define C_O1_I1(O1, I1)                 C_PFX2(c_o1_i1_, O1, I1),
""", """#define C_O1_I0(O1)                     C_PFX1(c_o1_i0_, O1),
#define C_O1_I1(O1, I1)                 C_PFX2(c_o1_i1_, O1, I1),
""")
rep("""#undef C_O1_I1
""", """#undef C_O1_I0
#undef C_O1_I1
""", 2)
rep("""#define C_O1_I1(O1, I1)                 { 1, 1, { #O1, #I1 } },
""", """#define C_O1_I0(O1)                     { 1, 0, { #O1 } },
#define C_O1_I1(O1, I1)                 { 1, 1, { #O1, #I1 } },
""")
rep("""#define C_O1_I1(O1, I1)                 C_PFX2(c_o1_i1_, O1, I1)
""", """#define C_O1_I0(O1)                     C_PFX1(c_o1_i0_, O1)
#define C_O1_I1(O1, I1)                 C_PFX2(c_o1_i1_, O1, I1)
""")
rep("""    uint8_t group;          /* 1: other accesses follow, 2: this is such */
""", """    uint8_t group;          /* 1: other accesses follow, 2: this is such */
    uint8_t fpu_work;       /* not an access, see tcg_out_x86_fpu_check() */
    uint32_t fpu_insn;      /* the data is on the x87 unit, see FPM_REG etc. */
""")
rep("""        case INDEX_op_x86_guest_st_vec:
            first_opc = INDEX_op_x86_stv;
            next_opc = INDEX_op_x86_stv_next;
            is_ld = false;
            break;
""", """        case INDEX_op_x86_guest_st_vec:
            first_opc = INDEX_op_x86_stv;
            next_opc = INDEX_op_x86_stv_next;
            is_ld = false;
            break;
        case INDEX_op_x86_guest_fpm:
            first_opc = INDEX_op_x86_fpm;
            next_opc = INDEX_op_x86_fpm_next;
            is_ld = !(op->args[2] & FPM_STORE);
            break;
""")
rep("""            TCGArg data = op->args[0], addr = op->args[1], oi = op->args[2];
""", """            bool fpu = first_opc == INDEX_op_x86_fpm;
            TCGArg data = op->args[0], addr = op->args[!fpu], oi = op->args[2 - fpu];
""")
rep("""                        n = tcg_op_insert_before(s, op, next_opc, 4);
                        TCGOP_TYPE(n) = TCGOP_TYPE(op);
                        n->args[0] = data;
""", """                        n = tcg_op_insert_before(s, op, next_opc, 4);
                        TCGOP_TYPE(n) = TCGOP_TYPE(op);
                        if (fpu) {
                            n->args[0] = addr;
                            n->args[1] = temp_arg(g->dist);
                            n->args[2] = oi;
                            n->args[3] = op->args[2];
                            goto converted;
                        }
                        n->args[0] = data;
""")
rep("""            n->args[2] = data;
            n->args[3] = addr;
            n->args[4] = oi;
            n->args[5] = ga_range(0, size - 1, !is_ld);
""", """            if (fpu) {
                n->args[2] = addr;
                n->args[3] = oi;
                n->args[4] = ga_range(0, size - 1, !is_ld);
                n->args[5] = op->args[2];
            } else {
                n->args[2] = data;
                n->args[3] = addr;
                n->args[4] = oi;
                n->args[5] = ga_range(0, size - 1, !is_ld);
            }
""")
rep("""        converted:
            if (is_ld) {
""", """        converted:
            if (is_ld && !fpu) {
""")
open(ROOT + "tcg/tcg.c", "w").write(s)
print("x87: tcg/tcg.c OK")

# ---------------------------------------------------------------------------------------------------------------------
# 2. x86-64 backend
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""/* The access itself: @g is the distance from the guest to the host address. */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld)
{
    MemOp opc = get_memop(oi);

    if (data >= TCG_REG_XMM0) {
""",
r"""static int x86_fpm_opc(uint32_t insn)
{
    static const int map[4] = { 0, P_EXT, P_EXT38, P_EXT3A };

    return (insn & 0xff) | map[(insn >> 12) & 3] | (insn & FPM_W ? P_REXW : 0);
}

/* An x87 or MMX instruction with an operand in memory; @index can be -1 */
static void tcg_out_x86_fpm(TCGContext *s, uint32_t insn, TCGReg base, int index, intptr_t ofs)
{
    tcg_out_modrm_sib_offset(s, x86_fpm_opc(insn), (insn >> 8) & 7, base, index, 0, ofs);
    if (insn & (1u << 14)) {
        tcg_out8(s, insn >> 24);
    }
}

static void tcg_out_x86_fpm_reg(TCGContext *s, uint32_t insn, TCGReg reg)
{
    if (insn & FPM_STORE || (insn & 0xff) == 0x6e || (insn & 0xff) == 0xc4) {
        /* ModRM.reg is the MMX register */
        tcg_out_modrm(s, x86_fpm_opc(insn), (insn >> 8) & 7, reg);
    } else {
        tcg_out_modrm(s, x86_fpm_opc(insn), reg, (insn >> 8) & 7);
    }
    if (insn & (1u << 14)) {
        tcg_out8(s, insn >> 24);
    }
}

/* The access itself: @g is the distance from the guest to the host address. */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOp opc = get_memop(oi);

    if (fpu_insn) {
        tcg_out_x86_fpm(s, fpu_insn, addr, g, 0);
    } else if (data >= TCG_REG_XMM0) {
"""),
("""static void tcg_out_x86_first(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g, TCGReg t,
                              MemOpIdx oi, uint64_t range, bool more, TCGType type, bool is_ld)
{
""",
"""static void tcg_out_x86_first(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g, TCGReg t,
                              MemOpIdx oi, uint64_t range, bool more, TCGType type, bool is_ld,
                              uint32_t fpu_insn)
{
"""),
("""    l->group = more;
""",
"""    l->fpu_insn = fpu_insn;
    l->group = more;
"""),
("""    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             MemOpIdx oi, TCGType type, bool is_ld)
{
""",
"""    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld, fpu_insn);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
"""),
("""    l->group = 2;
    l->own_check = true;
""",
"""    l->fpu_insn = fpu_insn;
    l->group = 2;
    l->own_check = true;
"""),
("""        tcg_out_jcc_slow(s, l, 1, JCC_JNE);
    }
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}
""",
"""        tcg_out_jcc_slow(s, l, 1, JCC_JNE);
    }
    tcg_out_x86_access(s, data, addr, g, oi, type, is_ld, fpu_insn);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

/*
 * Things to do for the x87 state that are not needed most of the time.  All
 * registers are preserved.
 */
enum { FPU_TO_HOST = 1, FPU_TO_ENV, FPU_FORCE_EMUL };
static const tcg_insn_unit *tcg_fpu_thunk[4];
static const tcg_insn_unit *tcg_fpu_probe_thunk;

static void tcg_out_x86_fpu_work(TCGContext *s, int work, int jcc)
{
    TCGLabelQemuLdst *l = tcg_out_x86_ldst(s, TCG_REG_RAX, TCG_REG_RAX, TCG_REG_RAX, 0, TCG_TYPE_I64, true);

    l->fpu_work = work;
    tcg_out_jcc_slow(s, l, 0, jcc);
    l->raddr = tcg_splitwx_to_rx(s->code_ptr);
}

static void tcg_out_x86_fpu_check(TCGContext *s, intptr_t ofs, int work)
{
    /* cmpb $0, ofs(env) */
    tcg_out_modrm_offset(s, 0x80, ARITH_CMP, TCG_AREG0, ofs);
    tcg_out8(s, 0);
    tcg_out_x86_fpu_work(s, work, work == FPU_TO_HOST ? JCC_JE : JCC_JNE);
}
"""),
("""            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, g, l->oi, l->type, l->is_ld);
            if (keep) {
""",
"""            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, g, l->oi, l->type, l->is_ld,
                               l->fpu_insn);
            if (keep) {
"""),
("""    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        tcg_out_move_sp(s, -32);
""",
"""    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    if (l->fpu_work) {
        tcg_out_push(s, TCG_REG_RAX);
        tcg_out_ldst_call_thunk(s, l, tcg_fpu_thunk[l->fpu_work]);
        tcg_out_move_sp(s, 24);
        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
        tcg_out_push(s, l->addr_reg);
        tcg_out_ldst_call_thunk(s, l, tcg_ld_thunk[opc & MO_SIZE]);
        tcg_out_x86_fpm(s, l->fpu_insn, TCG_REG_ESP, -1, 0);
        tcg_out_move_sp(s, 24);
        tcg_out_jmp(s, l->raddr);
        return true;
    }

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        tcg_out_move_sp(s, -32);
"""),
("""    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        if (lo >= TCG_REG_XMM0) {
""",
"""    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);

    if (l->fpu_insn) {
        /*
         * A page fault has to come before the value is popped from the x87
         * stack.  The second call finds its parameters in the same place.
         */
        tcg_out_push(s, l->addr_reg);
        tcg_out_push(s, l->addr_reg);
        tcg_out_ldst_call_thunk(s, l, tcg_fpu_probe_thunk);
        tcg_out_x86_fpm(s, l->fpu_insn, TCG_REG_ESP, -1, 16);
        tcg_out_branch(s, 1, tcg_st_thunk[opc & MO_SIZE]);
        tcg_out_move_sp(s, 32);
        tcg_out_jmp(s, l->raddr);
        return true;
    }

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        if (lo >= TCG_REG_XMM0) {
"""),
("""static void tcg_out_x86_check_thunks(TCGContext *s);

static void tcg_out_ldst_thunks(TCGContext *s)
{
    tcg_out_x86_check_thunks(s);
""",
"""static void tcg_out_x86_check_thunks(TCGContext *s);
static void tcg_out_x86_fpu_thunks(TCGContext *s);
static void tcg_out_x86_fpm(TCGContext *s, uint32_t insn, TCGReg base, int index, intptr_t ofs);
static const tcg_insn_unit *tcg_fpu_thunk[4];
static const tcg_insn_unit *tcg_fpu_probe_thunk;

static void tcg_out_ldst_thunks(TCGContext *s)
{
    tcg_out_x86_check_thunks(s);
    tcg_out_x86_fpu_thunks(s);
"""),
("""    case INDEX_op_x86_ld:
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
""",
"""    case INDEX_op_x86_ld:
    case INDEX_op_x86_ldv:
        tcg_out_x86_first(s, a2, args[3], a0, a1, args[4], args[5], s->ga_more, type, true, 0);
        break;
    case INDEX_op_x86_st:
    case INDEX_op_x86_stv:
        tcg_out_x86_first(s, a2, args[3], a0, a1, args[4], args[5], s->ga_more, type, false, 0);
        break;
    case INDEX_op_x86_ld_next:
    case INDEX_op_x86_ldv_next:
        tcg_out_x86_next(s, a0, a1, a2, args[3], type, true, 0);
        break;
    case INDEX_op_x86_st_next:
    case INDEX_op_x86_stv_next:
        tcg_out_x86_next(s, a0, a1, a2, args[3], type, false, 0);
        break;
    case INDEX_op_x86_fpm:
        tcg_out_x86_first(s, -1, a2, a0, a1, args[3], args[4], s->ga_more, type,
                          !(args[5] & FPM_STORE), args[5]);
        break;
    case INDEX_op_x86_fpm_next:
        tcg_out_x86_next(s, -1, a0, a1, a2, type, !(args[3] & FPM_STORE), args[3]);
        break;
    case INDEX_op_x86_fpu_host:
        tcg_out_x86_fpu_check(s, a0, FPU_TO_HOST);
        break;
    case INDEX_op_x86_fpu_env:
        tcg_out_x86_fpu_check(s, a0, FPU_TO_ENV);
        break;
    case INDEX_op_x86_fpu_insn:
        for (int i = 0; i < (uint64_t)a0 >> 56; i++) {
            tcg_out8(s, (uint64_t)a0 >> (8 * i));
        }
        break;
    case INDEX_op_x86_fpu_insn_env:
        tcg_out_x86_fpm(s, a0, TCG_AREG0, -1, a1);
        break;
    case INDEX_op_x86_fpu_insn_ax:
        tcg_out16(s, a1);
        if (a1 & FPU_AX_FLAGS) {
            tcg_out8(s, 0x9f);                              /* lahf */
            tcg_out_modrm(s, OPC_MOVZBL, TCG_REG_EAX, 4);   /* movzbl %ah, %eax */
            tgen_arithi(s, ARITH_AND, TCG_REG_EAX, 0x45, 0);
        }
        break;
    case INDEX_op_x86_fpu_from_gpr:
        tcg_out_x86_fpm_reg(s, a1, a0);
        break;
    case INDEX_op_x86_fpu_to_gpr:
        tcg_out_x86_fpm_reg(s, a1, a0);
        break;
    case INDEX_op_x86_fpu_from_vec:
    case INDEX_op_x86_fpu_to_vec:
        {
            /* The SSE forms: VEX has none with MMX registers. */
            static const int pp[4] = { 0, P_DATA16, P_SIMDF3, P_SIMDF2 };
            uint32_t insn = opc == INDEX_op_x86_fpu_from_vec ? a1 : a2;
            int op = (insn & 0xff) | P_EXT | pp[(insn >> 8) & 3];
            int mm = (insn >> 10) & 7;

            if (opc == INDEX_op_x86_fpu_from_vec) {
                tcg_out_modrm(s, op, mm, a0);
            } else if (args[3] == -1) {
                tcg_out_modrm(s, op, a0, mm);
            } else {
                tcg_out_modrm_offset(s, op, a0, TCG_AREG0, args[3]);
            }
        }
        break;
    case INDEX_op_x86_fpu_cmov:
        tcg_out_modrm(s, OPC_TESTL, a0, a0);
        tcg_out8(s, 0xdb);
        tcg_out8(s, 0xc8 + a1);                             /* fcmovne */
        break;
    case INDEX_op_x86_fpu_ldcw:
        /* Are all exceptions masked? */
        tcg_out_modrm(s, OPC_GRP3_Ev, EXT3_NOT, a0);
        tcg_out_modrm(s, OPC_GRP3_Eb | P_REXB_RM, EXT3_TESTi, a0);
        tcg_out8(s, 0x3f);
        tcg_out_modrm(s, OPC_GRP3_Ev, EXT3_NOT, a0);
        tcg_out_x86_fpu_work(s, FPU_FORCE_EMUL, JCC_JNE);
        tcg_out_modrm_offset(s, OPC_MOVL_EvGv + P_DATA16, a0, TCG_AREG0, a1);
        tcg_out_modrm_offset(s, 0xd9, 5, TCG_AREG0, a1);
        break;
"""),
("""    case INDEX_op_x86_ld:
        return C_N2_O1_I1(r, r, r, r);
""",
"""    case INDEX_op_x86_fpm:
        return C_N2_I1(r, r, r);
    case INDEX_op_x86_fpm_next:
        return C_O0_I2(r, r);
    case INDEX_op_x86_fpu_from_vec:
        return C_O0_I1(x);
    case INDEX_op_x86_fpu_to_vec:
        return C_O1_I1(x, 0);
    case INDEX_op_x86_fpu_insn_ax:
        return C_O1_I0(a);
    case INDEX_op_x86_fpu_to_gpr:
        return C_O1_I0(r);
    case INDEX_op_x86_fpu_from_gpr:
    case INDEX_op_x86_fpu_cmov:
    case INDEX_op_x86_fpu_ldcw:
    case INDEX_op_x86_guest_fpm:
        return C_O0_I1(r);
    case INDEX_op_x86_ld:
        return C_N2_O1_I1(r, r, r, r);
"""),
("""static void tcg_out_x86_guest_vec(TCGContext *s, TCGReg data, TCGReg addr, MemOpIdx oi, bool is_ld)
{
""",
"""/* In the target: signatures as those of the memory helpers */
uint64_t helper_fpu_to_host(CPUArchState *env, uint64_t addr, uint32_t oi, uintptr_t ra);
uint64_t helper_fpu_to_env(CPUArchState *env, uint64_t addr, uint32_t oi, uintptr_t ra);
uint64_t helper_fpu_force_emul(CPUArchState *env, uint64_t addr, uint32_t oi, uintptr_t ra);
void helper_fpu_st_probe(CPUArchState *env, uint64_t addr, uint64_t val, uint32_t oi, uintptr_t ra);

static void tcg_out_x86_fpu_thunks(TCGContext *s)
{
    tcg_fpu_thunk[FPU_TO_HOST] = tcg_out_ldst_thunk(s, helper_fpu_to_host, false, false);
    tcg_fpu_thunk[FPU_TO_ENV] = tcg_out_ldst_thunk(s, helper_fpu_to_env, false, false);
    tcg_fpu_thunk[FPU_FORCE_EMUL] = tcg_out_ldst_thunk(s, helper_fpu_force_emul, false, false);
    tcg_fpu_probe_thunk = tcg_out_ldst_thunk(s, helper_fpu_st_probe, true, false);
}

static void tcg_out_x86_guest_vec(TCGContext *s, TCGReg data, TCGReg addr, MemOpIdx oi, bool is_ld)
{
"""),
])
# the enum and the tables are needed before the slow paths
s = open(ROOT + "tcg/i386/tcg-target.c.inc").read()
e = "enum { FPU_TO_HOST = 1, FPU_TO_ENV, FPU_FORCE_EMUL };\nstatic const tcg_insn_unit *tcg_fpu_thunk[4];\nstatic const tcg_insn_unit *tcg_fpu_probe_thunk;\n"
assert s.count(e) == 1
s = s.replace(e, "")
d = """static void tcg_out_x86_fpm(TCGContext *s, uint32_t insn, TCGReg base, int index, intptr_t ofs);
static const tcg_insn_unit *tcg_fpu_thunk[4];
static const tcg_insn_unit *tcg_fpu_probe_thunk;
"""
assert s.count(d) == 1
s = s.replace(d, "")
a = "static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l);\n"
assert s.count(a) == 1
s = s.replace(a, a + d + "enum { FPU_TO_HOST = 1, FPU_TO_ENV, FPU_FORCE_EMUL };\n")
open(ROOT + "tcg/i386/tcg-target.c.inc", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# 3. C code: moving the state, and all the places that need it
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/cpu.h", [
("""#define HF_AVX_EN_SHIFT     28 /* AVX Enabled (CR4+XCR0) */
""",
"""#define HF_AVX_EN_SHIFT     28 /* AVX Enabled (CR4+XCR0) */
#define HF_X87_EMUL_SHIFT   29 /* some x87 exceptions are not masked */
"""),
("""#define HF_AVX_EN_MASK       (1 << HF_AVX_EN_SHIFT)
""",
"""#define HF_AVX_EN_MASK       (1 << HF_AVX_EN_SHIFT)
#define HF_X87_EMUL_MASK     (1 << HF_X87_EMUL_SHIFT)
"""),
("""    floatx80 ft0;
""",
"""    floatx80 ft0;
    /* The x87 state is in the registers of the host CPU, see x87-host.c.inc */
    uint8_t x87_host;
"""),
])
sub("target/i386/tcg/fpu_helper.c", [
("""void update_fp_status(CPUX86State *env)
{
    int rnd_mode;
    FloatX80RoundPrec rnd_prec;
""",
"""#ifdef __x86_64__
/* As FNSAVE writes it in 32-bit and 64-bit code */
typedef struct QEMU_PACKED X87State {
    uint32_t cw, sw, tw, fip, fcs, fdp, fds;
    uint8_t st[8][10];
} X87State;

static void x87_to_env(CPUX86State *env)
{
    X87State x;
    int top;

    /* This also leaves the x87 unit as C code expects it. */
    asm volatile("fnsave %0" : "=m"(x));
    env->x87_host = 0;
    top = (x.sw >> 11) & 7;
    env->fpstt = top;
    env->fpus = x.sw & 0xffff & ~0x3800;
    for (int i = 0; i < 8; i++) {
        env->fptags[i] = ((x.tw >> (2 * i)) & 3) == 3;
        memcpy(&env->fpregs[(top + i) & 7], x.st[i], 10);
    }
    update_fp_status(env);
}

static void x87_from_env(CPUX86State *env)
{
    X87State x = { };
    int top = env->fpstt & 7;

    x.cw = env->fpuc | 0x3f;
    x.sw = (env->fpus & 0xffff & ~0x3800) | top << 11;
    for (int i = 0; i < 8; i++) {
        x.tw |= (env->fptags[i] ? 3 : 0) << (2 * i);
        memcpy(x.st[i], &env->fpregs[(top + i) & 7], 10);
    }
    asm volatile("frstor %0" : : "m"(x));
    env->x87_host = 1;
}

/* Called from generated code, see tcg_out_x86_fpu_thunks() */
uint64_t helper_fpu_to_host(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra);
uint64_t helper_fpu_to_env(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra);
uint64_t helper_fpu_force_emul(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra);

uint64_t helper_fpu_to_host(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra)
{
    x87_from_env(env);
    return 0;
}

uint64_t helper_fpu_to_env(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra)
{
    x87_to_env(env);
    return 0;
}

/* FLDCW which enables exceptions: do it again in a block without x87_host. */
uint64_t helper_fpu_force_emul(CPUX86State *env, uint64_t addr, uint32_t oi, uintptr_t ra)
{
    x87_to_env(env);
    env->hflags |= HF_X87_EMUL_MASK;
    env_cpu(env)->exception_index = -1;
    cpu_loop_exit_restore(env_cpu(env), ra);
}

/*
 * Before C code runs that may use the x87 unit, and after it.  Generated code
 * expects that nothing has changed.
 */
bool cpu_fpu_suspend(CPUState *cs)
{
    CPUX86State *env = cpu_env(cs);

    if (likely(!env->x87_host)) {
        return false;
    }
    x87_to_env(env);
    return true;
}

void cpu_fpu_resume(CPUState *cs)
{
    x87_from_env(cpu_env(cs));
}
#else
bool cpu_fpu_suspend(CPUState *cs)
{
    return false;
}

void cpu_fpu_resume(CPUState *cs)
{
}
#endif

void update_fp_status(CPUX86State *env)
{
    int rnd_mode;
    FloatX80RoundPrec rnd_prec;

    if ((env->fpuc & 0x3f) == 0x3f) {
        env->hflags &= ~HF_X87_EMUL_MASK;
    } else {
        env->hflags |= HF_X87_EMUL_MASK;
    }
"""),
])

sub("include/hw/core/cpu.h", [(
"""struct KVMState;
struct kvm_run;
""",
"""struct KVMState;
struct kvm_run;

/* The x87 unit may hold the guest's state while generated code runs. */
bool cpu_fpu_suspend(CPUState *cpu);
void cpu_fpu_resume(CPUState *cpu);

typedef struct CPUFPUGuard {
    CPUState *cpu;
} CPUFPUGuard;

static inline void cpu_fpu_guard_end(CPUFPUGuard *g)
{
    if (unlikely(g->cpu)) {
        cpu_fpu_resume(g->cpu);
    }
}

/* Until the end of the block, C code may use the x87 unit. */
#define CPU_FPU_GUARD(cs) \\
    CPUFPUGuard fpu_guard __attribute__((cleanup(cpu_fpu_guard_end), unused)) = \\
        { cpu_fpu_suspend(cs) ? (cs) : NULL }
""")])

s = open(ROOT + "accel/tcg/cputlb.c").read()
a = "    BQL_LOCK_GUARD();\n"
assert s.count(a) == 4
s = s.replace(a, "    CPU_FPU_GUARD(cpu);\n" + a)
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)

s = open(ROOT + "target/i386/tcg/system/misc_helper.c").read()
for f in ("void helper_outb", "target_ulong helper_inb", "void helper_outw", "target_ulong helper_inw",
          "void helper_outl", "target_ulong helper_inl"):
    i = s.index(f + "(CPUX86State *env")
    j = s.index("{\n", i) + 2
    s = s[:j] + "    CPU_FPU_GUARD(env_cpu(env));\n" + s[j:]
open(ROOT + "target/i386/tcg/system/misc_helper.c", "w").write(s)

sub("accel/tcg/cpu-exec-common.c", [(
"""#ifdef __x86_64__
    /* As the end of tcg_qemu_tb_exec does. */
""",
"""    cpu_fpu_suspend(cpu);
#ifdef __x86_64__
    /* As the end of tcg_qemu_tb_exec does. */
""")])
sub("accel/tcg/cpu-exec.c", [(
"""    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
    cpu->neg.can_do_io = true;
""",
"""    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
    cpu_fpu_suspend(cpu);
    cpu->neg.can_do_io = true;
""")])

s = open(ROOT + "accel/tcg/ldst_common.c.inc").read()
a = "void helper_stv_mmu(CPUArchState *env, uint64_t addr, const void *buf,\n                    uint32_t oi, uintptr_t ra)\n{\n"
assert s.count(a) == 1
s = s.replace(a, """/* Raise the page fault that a store of up to 8 bytes would have. */
void helper_fpu_st_probe(CPUArchState *env, uint64_t addr, uint64_t val,
                         uint32_t oi, uintptr_t ra);
void helper_fpu_st_probe(CPUArchState *env, uint64_t addr, uint64_t val,
                         uint32_t oi, uintptr_t ra)
{
    int size = memop_size(get_memop(oi));
    int mmu_idx = get_mmuidx(oi);
    int first = MIN(size, -(int)(addr | TARGET_PAGE_MASK));

    probe_write(env, addr, first, mmu_idx, ra);
    if (unlikely(first != size)) {
        probe_write(env, addr + first, size - first, mmu_idx, ra);
    }
}

""" + a)
open(ROOT + "accel/tcg/ldst_common.c.inc", "w").write(s)
print("x87: C code OK")

# ---------------------------------------------------------------------------------------------------------------------
# 4. The translator
# ---------------------------------------------------------------------------------------------------------------------
import os
here = os.path.dirname(os.path.abspath(__file__))
for f in ("x87-host.c.inc", "mmx-host.c.inc"):
    open(ROOT + "target/i386/tcg/" + f, "w").write(open(os.path.join(here, f)).read())

sub("target/i386/tcg/translate.c", [
("""#define SIMD_RING 32
    uint8_t simd_next[2];
""",
"""#define SIMD_RING 32
    uint8_t simd_next[2];
    /* The x87 state is 0: in one of the two, 1: in the host CPU, 2: in env */
    uint8_t fpu_state;
    TCGOp *fpu_fip_op;
    vaddr fpu_fip_base;
"""),
("""    memset(dc->simd_next, 0, sizeof(dc->simd_next));
""",
"""    memset(dc->simd_next, 0, sizeof(dc->simd_next));
    dc->fpu_state = 0;
    dc->fpu_fip_op = NULL;
"""),
("""#include "emit.c.inc"
""",
"""static bool fpu_host_ok(DisasContext *s);
static void gen_fpu_env(DisasContext *s);
#include "emit.c.inc"
"""),
("""static void gen_x87(DisasContext *s, X86DecodedInsn *decode)
{
""",
"""#include "x87-host.c.inc"

static void gen_x87(DisasContext *s, X86DecodedInsn *decode)
{
"""),
("""        gen_exception(s, EXCP07_PREX);
        return;
    }
    mod = (modrm >> 6) & 3;
    rm = modrm & 7;
    op = ((b & 7) << 3) | ((modrm >> 3) & 7);
""",
"""        gen_exception(s, EXCP07_PREX);
        return;
    }
    if (gen_x87_host(s, decode)) {
        return;
    }
    gen_fpu_env(s);
    mod = (modrm >> 6) & 3;
    rm = modrm & 7;
    op = ((b & 7) << 3) | ((modrm >> 3) & 7);
    if (mod != 3 ? op == 0x0c || op == 0x0d || op == 0x2c || op == 0x2e
                 : op == 0x1c) {
        /* HF_X87_EMUL_MASK can change. */
        s->base.is_jmp = DISAS_EOB_NEXT;
    }
"""),
])
sub("target/i386/tcg/decode-new.c.inc", [(
"""#include "simd-host.c.inc"
""",
"""#include "simd-host.c.inc"
#include "mmx-host.c.inc"
"""), (
"""    if (decode.e.special == X86_SPECIAL_MMX &&
        !(s->prefix & (PREFIX_REPZ | PREFIX_REPNZ | PREFIX_DATA))) {
        gen_helper_enter_mmx(tcg_env);
    }
""",
"""    if (mmx_host_insn(s, &decode)) {
        return;
    }
    if (insn_uses_fpu_env(s, &decode)) {
        gen_fpu_env(s);
    }

    if (decode.e.special == X86_SPECIAL_MMX &&
        !(s->prefix & (PREFIX_REPZ | PREFIX_REPNZ | PREFIX_DATA))) {
        gen_helper_enter_mmx(tcg_env);
    }
""")])
sub("target/i386/tcg/emit.c.inc", [
("""        gen_helper_fxrstor(tcg_env, s->A0);
""",
"""        gen_fpu_env(s);
        gen_helper_fxrstor(tcg_env, s->A0);
        s->base.is_jmp = DISAS_EOB_NEXT;
"""),
("""        gen_helper_fxsave(tcg_env, s->A0);
""",
"""        gen_fpu_env(s);
        gen_helper_fxsave(tcg_env, s->A0);
"""),
("""    gen_helper_xrstor(tcg_env, s->A0, features);
    if (s->cpuid_7_0_ebx_features & CPUID_7_0_EBX_MPX) {
""",
"""    gen_fpu_env(s);
    gen_helper_xrstor(tcg_env, s->A0, features);
    s->base.is_jmp = DISAS_EOB_NEXT;
    if (s->cpuid_7_0_ebx_features & CPUID_7_0_EBX_MPX) {
"""),
("""        /* needs to be treated as I/O because of ferr_irq */
        translator_io_start(&s->base);
        gen_helper_fwait(tcg_env);
""",
"""        if (fpu_host_ok(s)) {
            /* No exception can be pending. */
            return;
        }
        gen_fpu_env(s);
        /* needs to be treated as I/O because of ferr_irq */
        translator_io_start(&s->base);
        gen_helper_fwait(tcg_env);
"""),
])
s = open(ROOT + "target/i386/tcg/emit.c.inc").read()
a = "    gen_helper_xsave(tcg_env, s->A0, features);\n"          # XSAVE and XSAVEOPT
assert s.count(a) == 2
s = s.replace(a, "    gen_fpu_env(s);\n" + a)
open(ROOT + "target/i386/tcg/emit.c.inc", "w").write(s)
