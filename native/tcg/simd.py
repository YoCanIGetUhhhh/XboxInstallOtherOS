#!/usr/bin/env python3
"""simd.py <qemu-src> (after thunks.py): SSE and AVX instructions of the guest run as the same instruction on the host CPU.

The stock translator calls C functions with software floating point for them (20-100 ns each), and moves vectors as two
halves through general registers. Here most of them become one new TCG operation that carries the instruction's encoding:
operands are loaded from the CPU state (or taken from the register that still has the value), the host executes the
instruction, the result goes back to the CPU state. Guest memory is read and written directly from vector registers.
MXCSR (rounding, denormals, sticky flags) is switched to the guest's value while generated code runs.

Set UWP_SIMD=0 in the environment to translate the old way.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("simd.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("simd: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. TCG: the new operations
# ---------------------------------------------------------------------------------------------------------------------
open(ROOT + "include/tcg/x86-simd.h", "w").write(r'''/*
 * Vector instructions of an x86 guest that an x86 host executes as they are.
 * SPDX-License-Identifier: MIT
 */
#ifndef TCG_X86_SIMD_H
#define TCG_X86_SIMD_H

/* The constant argument of the x86_simd* operations: how to encode the instruction (always with a VEX prefix). */
#define XS_MAP(m)       ((uint32_t)(m) << 8)    /* 1: 0F, 2: 0F38, 3: 0F3A */
#define XS_PP(p)        ((uint32_t)(p) << 10)   /* 0: none, 1: 66, 2: F3, 3: F2 */
#define XS_W            (1u << 12)
#define XS_L            (1u << 13)
#define XS_IMM          (1u << 14)              /* has an immediate byte */
#define XS_MR           (1u << 15)              /* the output is the r/m operand, the input is reg */
#define XS_EXT          (1u << 16)              /* the output is VEX.vvvv, reg is part of the opcode */
#define XS_EXTNUM(n)    ((uint32_t)(n) << 17)
#define XS_IMM8(i)      ((uint32_t)((i) & 0xff) << 24 | XS_IMM)

#ifdef __x86_64__
/* Does this host have AVX2, FMA and F16C (and nobody switched it off)? */
extern bool tcg_x86_simd_ok;
void tcg_x86_simd_init(void);

void tcg_gen_x86_simd1(TCGv_vec r, TCGv_vec a, uint32_t enc);
void tcg_gen_x86_simd2(TCGv_vec r, TCGv_vec a, TCGv_vec b, uint32_t enc);
/* r and a are the same register */
void tcg_gen_x86_simd3(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec c, uint32_t enc);
/* the fourth register is encoded in the immediate byte */
void tcg_gen_x86_simd_is4(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec m, uint32_t enc);
void tcg_gen_x86_simd_vr(TCGv_vec r, TCGv_vec a, TCGv_i64 b, uint32_t enc);
void tcg_gen_x86_simd_xr(TCGv_vec r, TCGv_i64 a, uint32_t enc);
void tcg_gen_x86_simd_rx(TCGv_i64 r, TCGv_vec a, uint32_t enc);
/* r = ZF, PF and CF at their places in EFLAGS */
void tcg_gen_x86_simd_flags(TCGv_i64 r, TCGv_vec a, TCGv_vec b, uint32_t enc);
/* 4, 8, 16 or 32 bytes of guest memory; loads are zero extended */
void tcg_gen_x86_guest_ld_vec(TCGv_vec r, TCGv_i64 addr, TCGArg idx, MemOp memop);
void tcg_gen_x86_guest_st_vec(TCGv_vec r, TCGv_i64 addr, TCGArg idx, MemOp memop);
#endif
#endif
''')

s = open(ROOT + "tcg/i386/tcg-target-opc.h.inc").read()
s += r'''
/* Guest vector instructions that run as they are, see tcg/x86-simd.h */
DEF(x86_simd1, 1, 1, 1, 0)
DEF(x86_simd2, 1, 2, 1, 0)
DEF(x86_simd3, 1, 3, 1, 0)
DEF(x86_simd_is4, 1, 3, 1, 0)
DEF(x86_simd_vr, 1, 2, 1, 0)
DEF(x86_simd_xr, 1, 1, 1, 0)
DEF(x86_simd_rx, 1, 1, 1, 0)
DEF(x86_simd_flags, 1, 2, 1, 0)
DEF(x86_guest_ld_vec, 1, 1, 1, TCG_OPF_SIDE_EFFECTS)
DEF(x86_guest_st_vec, 0, 2, 1, TCG_OPF_SIDE_EFFECTS)
'''
open(ROOT + "tcg/i386/tcg-target-opc.h.inc", "w").write(s)

sub("tcg/i386/tcg-target-con-set.h", [
    ("C_O1_I1(r, r)\n", "C_O1_I1(r, r)\nC_O1_I1(r, x)\n"),
    ("C_O1_I2(x, x, x)\n", "C_O1_I2(x, x, x)\nC_O1_I2(x, x, r)\nC_O1_I2(a, x, x)\n"),
])

# No AVX-512: the instructions here can only name 16 registers, and Zen 2 has none anyway.
sub("tcg/i386/tcg-target-has.h", [(
"""#define have_avx512vl     ((cpuinfo & CPUINFO_AVX512VL) && \\
                           (cpuinfo & CPUINFO_AVX512F))
""",
"""#define have_avx512vl     false
""")])

s = open(ROOT + "tcg/tcg-op-vec.c").read()
s = s.replace('#include "tcg-has.h"\n', '#include "tcg-has.h"\n#include "tcg/x86-simd.h"\n#ifdef __x86_64__\n#include "host/cpuinfo.h"\n#endif\n', 1)
s += r'''
#ifdef __x86_64__
bool tcg_x86_simd_ok;

void tcg_x86_simd_init(void)
{
    const char *e = getenv("UWP_SIMD");

    __builtin_cpu_init();
    tcg_x86_simd_ok = (cpuinfo & CPUINFO_AVX2) &&
                      __builtin_cpu_supports("fma") &&
                      __builtin_cpu_supports("f16c") &&
                      !(e && e[0] == '0');
}

static TCGType vec_type(TCGv_vec v)
{
    return tcgv_vec_temp(v)->base_type;
}

void tcg_gen_x86_simd1(TCGv_vec r, TCGv_vec a, uint32_t enc)
{
    vec_gen_3(INDEX_op_x86_simd1, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), enc);
}

void tcg_gen_x86_simd2(TCGv_vec r, TCGv_vec a, TCGv_vec b, uint32_t enc)
{
    vec_gen_4(INDEX_op_x86_simd2, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b), enc);
}

void tcg_gen_x86_simd3(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec c, uint32_t enc)
{
    tcg_gen_op5(INDEX_op_x86_simd3, vec_type(r), tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b),
                tcgv_vec_arg(c), enc);
}

void tcg_gen_x86_simd_is4(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec m, uint32_t enc)
{
    tcg_gen_op5(INDEX_op_x86_simd_is4, vec_type(r), tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b),
                tcgv_vec_arg(m), enc);
}

void tcg_gen_x86_simd_vr(TCGv_vec r, TCGv_vec a, TCGv_i64 b, uint32_t enc)
{
    vec_gen_4(INDEX_op_x86_simd_vr, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_i64_arg(b), enc);
}

void tcg_gen_x86_simd_xr(TCGv_vec r, TCGv_i64 a, uint32_t enc)
{
    vec_gen_3(INDEX_op_x86_simd_xr, vec_type(r), 0, tcgv_vec_arg(r), tcgv_i64_arg(a), enc);
}

void tcg_gen_x86_simd_rx(TCGv_i64 r, TCGv_vec a, uint32_t enc)
{
    vec_gen_3(INDEX_op_x86_simd_rx, vec_type(a), 0, tcgv_i64_arg(r), tcgv_vec_arg(a), enc);
}

void tcg_gen_x86_simd_flags(TCGv_i64 r, TCGv_vec a, TCGv_vec b, uint32_t enc)
{
    vec_gen_4(INDEX_op_x86_simd_flags, vec_type(a), 0, tcgv_i64_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b), enc);
}

void tcg_gen_x86_guest_ld_vec(TCGv_vec r, TCGv_i64 addr, TCGArg idx, MemOp memop)
{
    vec_gen_3(INDEX_op_x86_guest_ld_vec, vec_type(r), 0, tcgv_vec_arg(r), tcgv_i64_arg(addr),
              make_memop_idx(memop, idx));
}

void tcg_gen_x86_guest_st_vec(TCGv_vec r, TCGv_i64 addr, TCGArg idx, MemOp memop)
{
    vec_gen_3(INDEX_op_x86_guest_st_vec, vec_type(r), 0, tcgv_vec_arg(r), tcgv_i64_arg(addr),
              make_memop_idx(memop, idx));
}
#endif
'''
open(ROOT + "tcg/tcg-op-vec.c", "w").write(s)
print("simd: tcg/tcg-op-vec.c OK")

sub("tcg/optimize.c", [(
"""        default:
            done = finish_folding(&ctx, op);
            break;
        }
        tcg_debug_assert(done);
""",
"""#ifdef __x86_64__
        case INDEX_op_x86_guest_ld_vec:
        case INDEX_op_x86_guest_st_vec:
            /* Opcodes that touch guest memory stop the mb optimization.  */
            ctx.prev_mb = NULL;
            done = finish_folding(&ctx, op);
            break;
#endif
        default:
            done = finish_folding(&ctx, op);
            break;
        }
        tcg_debug_assert(done);
""")])

sub("include/tcg/tcg.h", [(
"""#define CPU_TEMP_BUF_NLONGS 128
""",
"""/* 1024 bytes, also where long has 32 bits */
#define CPU_TEMP_BUF_NLONGS (1024 / (int)sizeof(long))
""")])

# ---------------------------------------------------------------------------------------------------------------------
# 2. The x86-64 backend
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""static void tcg_out_exit_tb(TCGContext *s, uintptr_t a0)
{
""",
r"""#if TCG_TARGET_REG_BITS == 64
/* See tcg/x86-simd.h for @enc. */
static void tcg_out_x86_simd(TCGContext *s, uint32_t enc, TCGReg out, TCGReg v, TCGReg in)
{
    static const int map[4] = { 0, P_EXT, P_EXT38, P_EXT3A };
    static const int pp[4] = { 0, P_DATA16, P_SIMDF3, P_SIMDF2 };
    int opc = (enc & 0xff) | map[(enc >> 8) & 3] | pp[(enc >> 10) & 3];

    if (enc & XS_W) {
        opc |= P_VEXW;
    }
    if (enc & XS_L) {
        opc |= P_VEXL;
    }
    if (enc & XS_EXT) {
        tcg_out_vex_modrm(s, opc, (enc >> 17) & 7, out, in);
    } else if (enc & XS_MR) {
        tcg_out_vex_modrm(s, opc, in, 0, out);
    } else {
        tcg_out_vex_modrm(s, opc, out, v, in);
    }
    if (enc & XS_IMM) {
        tcg_out8(s, enc >> 24);
    }
}

static void tcg_out_x86_guest_vec(TCGContext *s, TCGReg data, TCGReg addr, MemOpIdx oi, bool is_ld)
{
    static const int ld_insn[] = {
        OPC_MOVD_VyEy, OPC_MOVQ_VqWq, OPC_MOVDQU_VxWx, OPC_MOVDQU_VxWx | P_VEXL
    };
    static const int st_insn[] = {
        OPC_MOVD_EyVy, OPC_MOVQ_WqVq, OPC_MOVDQU_WxVx, OPC_MOVDQU_WxVx | P_VEXL
    };
    int size = (get_memop(oi) & MO_SIZE) - MO_32;
    TCGLabelQemuLdst *ldst;
    HostAddress h;

    ldst = prepare_host_addr(s, &h, addr, oi, is_ld);
    tcg_out_vex_modrm_sib_offset(s, (is_ld ? ld_insn : st_insn)[size] + h.seg, data, 0,
                                 h.base, h.index, 0, h.ofs);
    if (ldst) {
        ldst->type = TCG_TYPE_V128;
        ldst->datalo_reg = data;
        ldst->datahi_reg = -1;
        ldst->raddr = tcg_splitwx_to_rx(s->code_ptr);
    }
}
#endif

static void tcg_out_exit_tb(TCGContext *s, uintptr_t a0)
{
"""),
("""    case INDEX_op_qemu_ld_i128:
        tcg_debug_assert(TCG_TARGET_REG_BITS == 64);
        tcg_out_qemu_ld(s, a0, a1, a2, args[3], TCG_TYPE_I128);
        break;
""",
"""    case INDEX_op_qemu_ld_i128:
        tcg_debug_assert(TCG_TARGET_REG_BITS == 64);
        tcg_out_qemu_ld(s, a0, a1, a2, args[3], TCG_TYPE_I128);
        break;

#if TCG_TARGET_REG_BITS == 64
    case INDEX_op_x86_simd1:
    case INDEX_op_x86_simd_xr:
    case INDEX_op_x86_simd_rx:
        tcg_out_x86_simd(s, args[2], a0, 0, a1);
        break;
    case INDEX_op_x86_simd2:
    case INDEX_op_x86_simd_vr:
        tcg_out_x86_simd(s, args[3], a0, a1, a2);
        break;
    case INDEX_op_x86_simd3:
        tcg_out_x86_simd(s, args[4], a0, a2, args[3]);
        break;
    case INDEX_op_x86_simd_is4:
        tcg_out_x86_simd(s, (args[4] & 0xffffff) | XS_IMM8((args[3] & 15) << 4), a0, a1, a2);
        break;
    case INDEX_op_x86_simd_flags:
        tcg_out_x86_simd(s, args[3], a1, 0, a2);
        tcg_out8(s, 0x9f);                                  /* lahf */
        tcg_out_modrm(s, OPC_MOVZBL, TCG_REG_EAX, 4);       /* movzbl %ah, %eax */
        tgen_arithi(s, ARITH_AND, TCG_REG_EAX, 0x45, 0);
        break;
    case INDEX_op_x86_guest_ld_vec:
        tcg_out_x86_guest_vec(s, a0, a1, args[2], true);
        break;
    case INDEX_op_x86_guest_st_vec:
        tcg_out_x86_guest_vec(s, a0, a1, args[2], false);
        break;
#endif
"""),
("""    case INDEX_op_qemu_ld_i128:
        tcg_debug_assert(TCG_TARGET_REG_BITS == 64);
        return C_O2_I1(r, r, L);
""",
"""    case INDEX_op_qemu_ld_i128:
        tcg_debug_assert(TCG_TARGET_REG_BITS == 64);
        return C_O2_I1(r, r, L);
    case INDEX_op_x86_simd1:
        return C_O1_I1(x, x);
    case INDEX_op_x86_simd2:
        return C_O1_I2(x, x, x);
    case INDEX_op_x86_simd3:
        return C_O1_I3(x, 0, x, x);
    case INDEX_op_x86_simd_is4:
        return C_O1_I3(x, x, x, x);
    case INDEX_op_x86_simd_vr:
        return C_O1_I2(x, x, r);
    case INDEX_op_x86_simd_xr:
    case INDEX_op_x86_guest_ld_vec:
        return C_O1_I1(x, r);
    case INDEX_op_x86_simd_rx:
        return C_O1_I1(r, x);
    case INDEX_op_x86_simd_flags:
        return C_O1_I2(a, x, x);
    case INDEX_op_x86_guest_st_vec:
        return C_O0_I2(x, r);
"""),
("""    TCG_REG_XMM5,
#ifndef _WIN64
    /* The Win64 ABI has xmm6-xmm15 as caller-saves, and we do not save
       any of them.  Therefore only allow xmm0-xmm5 to be allocated.  */
""",
"""    TCG_REG_XMM5,
#if 1
    /* On Windows the prologue saves these. */
"""),
# prologue and epilogue
("""      + CPU_TEMP_BUF_NLONGS * sizeof(long) \\
      + TCG_TARGET_STACK_ALIGN - 1) \\
""",
"""      + CPU_TEMP_BUF_NLONGS * sizeof(long) \\
      + VEC_SAVE_SIZE \\
      + TCG_TARGET_STACK_ALIGN - 1) \\
"""),
("""#define FRAME_SIZE \\
""",
"""/* On Windows the lower halves of XMM6 to XMM15 belong to the caller. */
#ifdef _WIN64
#define VEC_SAVE_SIZE   (10 * 16)
#else
#define VEC_SAVE_SIZE   0
#endif
#define VEC_SAVE_OFS    (TCG_STATIC_CALL_ARGS_SIZE + CPU_TEMP_BUF_NLONGS * (int)sizeof(long))

#define FRAME_SIZE \\
"""),
("""        tcg_out_mov(s, TCG_TYPE_PTR, TCG_AREG0, tcg_target_call_iarg_regs[0]);
        tcg_out_addi(s, TCG_REG_ESP, -stack_addend);
        /* jmp *tb.  */
""",
"""        tcg_out_mov(s, TCG_TYPE_PTR, TCG_AREG0, tcg_target_call_iarg_regs[0]);
        tcg_out_addi(s, TCG_REG_ESP, -stack_addend);
        for (i = 0; i < VEC_SAVE_SIZE / 16; i++) {
            tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx, TCG_REG_XMM6 + i, 0, TCG_REG_ESP, VEC_SAVE_OFS + i * 16);
        }
        if (have_avx2) {
            /* ldmxcsr: rounding and flags of the guest's vector instructions */
            tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                                 offsetof(CPUState, neg.host_fpcsr) - (int)sizeof(CPUState));
        }
        /* jmp *tb.  */
"""),
("""    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    tcg_out_addi(s, TCG_REG_CALL_STACK, stack_addend);
""",
"""    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    if (have_avx2) {
        /* stmxcsr, ldmxcsr */
        tcg_out_modrm_offset(s, 0xae | P_EXT, 3, TCG_AREG0,
                             offsetof(CPUState, neg.host_fpcsr) - (int)sizeof(CPUState));
        tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                             offsetof(CPUState, neg.host_fpcsr_default) - (int)sizeof(CPUState));
    }
    for (i = 0; i < VEC_SAVE_SIZE / 16; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx, TCG_REG_XMM6 + i, 0, TCG_REG_ESP, VEC_SAVE_OFS + i * 16);
    }
    tcg_out_addi(s, TCG_REG_CALL_STACK, stack_addend);
"""),
])

s = open(ROOT + "tcg/i386/tcg-target.c.inc").read()
i = s.index("    /* These are call saved, and we don't save them") if "    /* These are call saved, and we don't save them" in s else -1
if i < 0:
    i = s.index("    tcg_regset_set_reg(s->reserved_regs, TCG_REG_XMM6);")
    i = s.rindex("#ifdef _WIN64", 0, i)
else:
    i = s.rindex("#ifdef _WIN64", 0, i)
j = s.index("#endif", i) + len("#endif\n")
print("simd: removed:\n" + s[i:j])
s = s[:i] + s[j:]
open(ROOT + "tcg/i386/tcg-target.c.inc", "w").write(s)
s = open(ROOT + "tcg/tcg.c").read()
a = '#include "tcg/tcg-ldst.h"\n'
assert s.count(a) == 1
s = s.replace(a, a + '#include "tcg/x86-simd.h"\n')
open(ROOT + "tcg/tcg.c", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# 3. MXCSR
# ---------------------------------------------------------------------------------------------------------------------
sub("include/hw/core/cpu.h", [
("""    IcountDecr icount_decr;
    bool can_do_io;
} CPUNegativeOffsetState;
""",
"""    IcountDecr icount_decr;
    bool can_do_io;
    /* MXCSR for generated code on x86 hosts, and for everything else */
    uint32_t host_fpcsr;
    uint32_t host_fpcsr_default;
} CPUNegativeOffsetState;
"""),
("""    char neg_align[-sizeof(CPUNegativeOffsetState) % 16] QEMU_ALIGNED(16);
""",
"""    char neg_align[-sizeof(CPUNegativeOffsetState) % 64] QEMU_ALIGNED(64);
"""),
])
sub("target/i386/cpu.h", [(
"""    ZMMReg xmm_regs[CPU_NB_REGS == 8 ? 8 : 32] QEMU_ALIGNED(16);
""",
"""    ZMMReg xmm_regs[CPU_NB_REGS == 8 ? 8 : 32] QEMU_ALIGNED(64);
""")])

sub("target/i386/cpu.c", [(
"""    env->mxcsr = 0x1f80;
""",
"""    cpu_set_mxcsr(env, 0x1f80);
""")])

sub("target/i386/tcg/fpu_helper.c", [
("""void update_mxcsr_status(CPUX86State *env)
{
    uint32_t mxcsr = env->mxcsr;
    int rnd_type;
""",
"""#ifdef __x86_64__
#include <immintrin.h>

/* What the host CPU uses while it runs generated code: all exceptions masked, the rest is the guest's. */
static void host_mxcsr_from_env(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);

    cs->neg.host_fpcsr = 0x1f80 | (env->mxcsr & (SSE_RC_MASK | SSE_FZ | SSE_DAZ | 0x3f));
    cs->neg.host_fpcsr_default = 0x1f80;
}

/* In helpers only (called from generated code) */
static void host_mxcsr_get_flags(CPUX86State *env)
{
    env_cpu(env)->neg.host_fpcsr |= _mm_getcsr() & 0x3f;
}

static void host_mxcsr_load(CPUX86State *env)
{
    _mm_setcsr(env_cpu(env)->neg.host_fpcsr);
}
#else
static void host_mxcsr_from_env(CPUX86State *env) { }
static void host_mxcsr_get_flags(CPUX86State *env) { }
static void host_mxcsr_load(CPUX86State *env) { }
#endif

void update_mxcsr_status(CPUX86State *env)
{
    uint32_t mxcsr = env->mxcsr;
    int rnd_type;

    host_mxcsr_from_env(env);
"""),
("""void update_mxcsr_from_sse_status(CPUX86State *env)
{
    uint8_t flags = get_float_exception_flags(&env->sse_status);
""",
"""void update_mxcsr_from_sse_status(CPUX86State *env)
{
    uint8_t flags = get_float_exception_flags(&env->sse_status);

    env->mxcsr |= env_cpu(env)->neg.host_fpcsr & 0x3f;
"""),
("""void helper_update_mxcsr(CPUX86State *env)
{
    update_mxcsr_from_sse_status(env);
}
""",
"""void helper_update_mxcsr(CPUX86State *env)
{
    host_mxcsr_get_flags(env);
    update_mxcsr_from_sse_status(env);
}
"""),
("""void helper_ldmxcsr(CPUX86State *env, uint32_t val)
{
    cpu_set_mxcsr(env, val);
}
""",
"""void helper_ldmxcsr(CPUX86State *env, uint32_t val)
{
    cpu_set_mxcsr(env, val);
    host_mxcsr_load(env);
}
"""),
])
s = open(ROOT + "target/i386/tcg/fpu_helper.c").read()
# forward declarations, and the calls in the save and restore helpers
a = "static void do_xsave_mxcsr(X86Access *ac, target_ulong ptr)\n"
assert s.count(a) == 1
s = s.replace(a, "static void host_mxcsr_get_flags(CPUX86State *env);\nstatic void host_mxcsr_load(CPUX86State *env);\n\n" + a)


def body(s, head, first=None, last=None):
    assert s.count(head) == 1, head
    i = s.index(head)
    i = s.index("{\n", i) + 2
    j = s.index("\n}\n", i) + 1
    b = s[i:j]
    if first:
        # after the declarations
        k = b.index("\n\n") + 2 if "\n\n" in b else 0
        b = b[:k] + first + b[k:]
    if last:
        b = b + last
    return s[:i] + b + s[j:]


get = "    host_mxcsr_get_flags(env);\n"
s = body(s, "void helper_fxsave(CPUX86State *env, target_ulong ptr)", get)
s = body(s, "void helper_xsave(CPUX86State *env, target_ulong ptr, uint64_t rfbm)", get)
s = body(s, "void helper_xsaveopt(CPUX86State *env, target_ulong ptr, uint64_t rfbm)", get)
s = body(s, "void helper_fxrstor(CPUX86State *env, target_ulong ptr)", get, "    host_mxcsr_load(env);\n")
s = body(s, "void helper_xrstor(CPUX86State *env, target_ulong ptr, uint64_t rfbm)", get, "    host_mxcsr_load(env);\n")
open(ROOT + "target/i386/tcg/fpu_helper.c", "w").write(s)
print("simd: xsave/xrstor OK")

sub("accel/tcg/cpu-exec-common.c", [
("""void cpu_loop_exit(CPUState *cpu)
{
""",
"""void cpu_loop_exit(CPUState *cpu)
{
#ifdef __x86_64__
    /* As the end of tcg_qemu_tb_exec does. */
    if (cpu->neg.host_fpcsr_default) {
        cpu->neg.host_fpcsr |= _mm_getcsr() & 0x3f;
        _mm_setcsr(cpu->neg.host_fpcsr_default);
    }
#endif
"""),
("""#include "internal-common.h"
""",
"""#include "internal-common.h"
#ifdef __x86_64__
#include <immintrin.h>
#endif
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# 4. The translator
# ---------------------------------------------------------------------------------------------------------------------
open(ROOT + "target/i386/tcg/simd-host.c.inc", "w").write(open(__file__.rsplit("/", 1)[0] + "/simd-host.c.inc").read()
    if "/" in __file__ else open("simd-host.c.inc").read())

sub("target/i386/tcg/decode-new.c.inc", [
("""/*
 * Convert one instruction. s->base.is_jmp is set if the translation must
 * be stopped.
 */
""",
"""#include "simd-host.c.inc"

/*
 * Convert one instruction. s->base.is_jmp is set if the translation must
 * be stopped.
 */
"""),
("""    s->has_modrm = false;
    s->prefix = 0;

 next_byte:
""",
"""    s->has_modrm = false;
    s->prefix = 0;
    s->opmap = 0;

 next_byte:
"""),
("""static void decode_0F38(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
""",
"""static void decode_0F38(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
    s->opmap = 2;
"""),
("""static void decode_0F3A(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
""",
"""static void decode_0F3A(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
    s->opmap = 3;
"""),
("""static void decode_0F(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
""",
"""static void decode_0F(DisasContext *s, CPUX86State *env, X86OpEntry *entry, uint8_t *b)
{
    s->opmap = 1;
"""),
("""        gen_load(s, &decode, 2, s->T1);
        decode.e.gen(s, &decode);
    } else {
        if (decode.op[0].unit == X86_OP_MMX) {
""",
"""        gen_load(s, &decode, 2, s->T1);
        decode.e.gen(s, &decode);
    } else if (simd_host_insn(s, &decode)) {
        /* All done. */
    } else {
        if (decode.op[0].unit == X86_OP_MMX) {
"""),
])

sub("target/i386/tcg/translate.c", [
("""    bool vex_w; /* used by AVX even on 32-bit processors */
""",
"""    bool vex_w; /* used by AVX even on 32-bit processors */
    uint8_t opmap;  /* 1: 0F, 2: 0F38, 3: 0F3A */
    /* Temporaries for simd-host.c.inc: V128 and V256, used in turn so that values stay around for a while. */
#define SIMD_RING 32
    uint8_t simd_next[2];
    TCGv_vec simd_ring[2][SIMD_RING];
"""),
("""    dc->cs_base = dc->base.tb->cs_base;
    dc->pc_save = dc->base.pc_next;
""",
"""    dc->cs_base = dc->base.tb->cs_base;
    dc->pc_save = dc->base.pc_next;
    memset(dc->simd_next, 0, sizeof(dc->simd_next));
    memset(dc->simd_ring, 0, sizeof(dc->simd_ring));
"""),
("""#include "tcg/tcg-op-gvec.h"
""",
"""#include "tcg/tcg-op-gvec.h"
#include "tcg/x86-simd.h"
"""),
])
s = open(ROOT + "target/i386/tcg/translate.c").read()
a = "void tcg_x86_init(void)\n{\n"
assert s.count(a) == 1
i = s.index(a)
j = s.index("\n}\n", i)
s = s[:j] + "\n#ifdef __x86_64__\n    tcg_x86_simd_init();\n#endif" + s[j:]
open(ROOT + "target/i386/tcg/translate.c", "w").write(s)
print("simd: target/i386/tcg OK")
