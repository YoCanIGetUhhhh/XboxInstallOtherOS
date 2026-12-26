#!/usr/bin/env python3
"""Step 6 (after tune1.py): slow paths of memory accesses keep all registers, so blocks can hold values in any register across them."""
import sys,re
T=sys.argv[1]
def R(p,pairs):
    p=T+"/"+p; s=open(p).read()
    for a,b in pairs:
        assert s.count(a)==1,(p,s.count(a),a[:120]); s=s.replace(a,b)
    open(p,"w").write(s)
def cut(p,a,b,new):
    p=T+"/"+p; s=open(p).read()
    assert s.count(a)==1,(p,s.count(a),a[:100]); i=s.index(a); j=s.index(b,i+len(a)); s=s[:i]+new+s[j:]; open(p,"w").write(s)

p=T+"/include/tcg/tcg-opc.h"; s=open(p).read()
i=s.index("DEF(qemu_ld_i32, 1, 1, 1,"); j=s.index("/* Host vector support.  */")
s=s[:i]+s[i:j].replace("TCG_OPF_CALL_CLOBBER | TCG_OPF_SIDE_EFFECTS","TCG_OPF_SIDE_EFFECTS")+s[j:]; open(p,"w").write(s)

R("tcg/i386/tcg-target.c.inc",[
("""# define TCG_REG_L0 tcg_target_call_iarg_regs[0]
# define TCG_REG_L1 tcg_target_call_iarg_regs[1]
""","""/*
 * These two are reserved.  The slow paths keep all others, so that nothing
 * has to be moved out of the way for a memory access.
 */
# ifdef _WIN64
#  define TCG_REG_L0 TCG_REG_RDI
#  define TCG_REG_L1 TCG_REG_RSI
# else
#  define TCG_REG_L0 TCG_REG_R11
#  define TCG_REG_L1 TCG_REG_R10
# endif
"""),
("""    s->reserved_regs = 0;
    tcg_regset_set_reg(s->reserved_regs, TCG_REG_CALL_STACK);
    tcg_regset_set_reg(s->reserved_regs, TCG_TMP_VEC);
""","""    s->reserved_regs = 0;
    tcg_regset_set_reg(s->reserved_regs, TCG_REG_CALL_STACK);
    tcg_regset_set_reg(s->reserved_regs, TCG_TMP_VEC);
    tcg_regset_set_reg(s->reserved_regs, TCG_REG_L0);
    tcg_regset_set_reg(s->reserved_regs, TCG_REG_L1);
"""),
])
cut("tcg/i386/tcg-target.c.inc","/*\n * Because i686 has no register parameters and because x86_64 has xchg","static void tcg_out_vec_to_pair(",r'''/*
 * Slow paths of guest memory accesses.
 *
 * The code in the cold part pushes
 *     the address, [the data,] the MemOpIdx, and where the access is,
 * the last one relative to tcg_code_gen_epilogue, and calls a thunk.  It keeps
 * all registers and leaves the data that was loaded in the lowest slot.
 *
 * For vectors and pairs the data is in a buffer which starts above the address.
 */
static const tcg_insn_unit *tcg_ld_thunk[MO_64 + 1];
static const tcg_insn_unit *tcg_st_thunk[MO_64 + 1];
static const tcg_insn_unit *tcg_ldv_thunk;
static const tcg_insn_unit *tcg_stv_thunk;

void helper_ldv_mmu(CPUArchState *env, uint64_t addr, void *buf,
                    uint32_t oi, uintptr_t ra);
void helper_stv_mmu(CPUArchState *env, uint64_t addr, const void *buf,
                    uint32_t oi, uintptr_t ra);
''')
s=open(T+"/tcg/i386/tcg-target.c.inc").read()
i=s.index("/*\n * Generate code for the slow path for a load at the end of block\n */"); j=s.index("#ifdef CONFIG_USER_ONLY\nstatic HostAddress x86_guest_base")
s=s[:i]+r'''static void tcg_out_ldst_patch_labels(TCGContext *s, TCGLabelQemuLdst *l)
{
    tcg_insn_unit **label_ptr = &l->label_ptr[0];

    tcg_patch32(label_ptr[0], s->code_ptr - label_ptr[0] - 4);
    if (label_ptr[1]) {
        tcg_patch32(label_ptr[1], s->code_ptr - label_ptr[1] - 4);
    }
}

/* Without a change of the flags. */
static void tcg_out_move_sp(TCGContext *s, int ofs)
{
    tcg_out_modrm_offset(s, OPC_LEA + P_REXW, TCG_REG_ESP, TCG_REG_ESP, ofs);
}

static void tcg_out_ldst_call_thunk(TCGContext *s, TCGLabelQemuLdst *l,
                                    const tcg_insn_unit *thunk)
{
    tcg_out_pushi(s, l->oi);
    tcg_out_pushi(s, tcg_ptr_byte_diff(l->raddr, tcg_code_gen_epilogue));
    tcg_out_branch(s, 1, thunk);
}

/*
 * Generate code for the slow path for a load at the end of block
 */
static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        tcg_out_move_sp(s, -32);
        tcg_out_push(s, l->addr_reg);
        tcg_out_ldst_call_thunk(s, l, tcg_ldv_thunk);
        tcg_out_move_sp(s, 24);
        if (lo >= TCG_REG_XMM0) {
            tcg_out_vex_modrm_offset(s, (opc & MO_SIZE) == MO_256
                                     ? OPC_MOVDQU_VxWx | P_VEXL
                                     : OPC_MOVDQU_VxWx,
                                     lo, 0, TCG_REG_ESP, 0);
            tcg_out_move_sp(s, 32);
        } else {
            tcg_out_pop(s, lo);
            tcg_out_pop(s, l->datahi_reg);
            tcg_out_move_sp(s, 16);
        }
        tcg_out_jmp(s, l->raddr);
        return true;
    }

    tcg_out_push(s, l->addr_reg);
    tcg_out_ldst_call_thunk(s, l, tcg_ld_thunk[opc & MO_SIZE]);
    tcg_out_pop(s, lo);
    tcg_out_move_sp(s, 16);

    /* The value from the helper is zero extended. */
    switch (opc & MO_SSIZE) {
    case MO_SB:
        tcg_out_ext8s(s, l->type, lo, lo);
        break;
    case MO_SW:
        tcg_out_ext16s(s, l->type, lo, lo);
        break;
    case MO_SL:
        if (l->type == TCG_TYPE_I64) {
            tcg_out_ext32s(s, lo, lo);
        }
        break;
    default:
        break;
    }
    tcg_out_jmp(s, l->raddr);
    return true;
}

/*
 * Generate code for the slow path for a store at the end of block
 */
static bool tcg_out_qemu_st_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);

    if ((opc & MO_SIZE) >= MO_128 || lo >= TCG_REG_XMM0) {
        if (lo >= TCG_REG_XMM0) {
            tcg_out_move_sp(s, -32);
            tcg_out_vex_modrm_offset(s, (opc & MO_SIZE) == MO_256
                                     ? OPC_MOVDQU_WxVx | P_VEXL
                                     : OPC_MOVDQU_WxVx,
                                     lo, 0, TCG_REG_ESP, 0);
        } else {
            tcg_out_move_sp(s, -16);
            tcg_out_push(s, l->datahi_reg);
            tcg_out_push(s, lo);
        }
        tcg_out_push(s, l->addr_reg);
        tcg_out_ldst_call_thunk(s, l, tcg_stv_thunk);
        tcg_out_move_sp(s, 24 + 32);
        tcg_out_jmp(s, l->raddr);
        return true;
    }

    tcg_out_push(s, l->addr_reg);
    tcg_out_push(s, lo);
    tcg_out_ldst_call_thunk(s, l, tcg_st_thunk[opc & MO_SIZE]);
    tcg_out_move_sp(s, 32);
    tcg_out_jmp(s, l->raddr);
    return true;
}

static const tcg_insn_unit *tcg_out_ldst_thunk(TCGContext *s, const void *func,
                                               bool is_st, bool is_vec)
{
    const tcg_insn_unit *start = tcg_splitwx_to_rx(s->code_ptr);
    const int *arg = tcg_target_call_iarg_regs;
    TCGRegSet save = tcg_target_call_clobber_regs & ALL_GENERAL_REGS &
                     ~s->reserved_regs;
    int vec_size = have_avx1 ? 16 * 32 : 0;
    /* what has been pushed, see above, and the return address */
    int params = (is_st && !is_vec ? 4 : 3) + (is_vec ? 4 : 0) + 1;
    int n = 0, sub, ofs;

    for (int r = 0; r < 16; r++) {
        if (tcg_regset_test_reg(save, r)) {
            tcg_out_push(s, r);
            n++;
        }
    }
    /* The space at the bottom is for the Win64 calling convention. */
    sub = 48 + vec_size;
    sub += ((params + n) * 8 + sub) & 15;
    tcg_out_move_sp(s, -sub);
    for (int i = 0; i < vec_size / 32; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, 48 + i * 32);
    }

    /* [ofs]: where the access is, then the MemOpIdx, [the data,] the address */
    ofs = sub + n * 8 + 8;
    tcg_out_ld(s, TCG_TYPE_I64, TCG_REG_EAX, TCG_REG_ESP, ofs);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_L1, (uintptr_t)tcg_code_gen_epilogue);
    tgen_arithr(s, ARITH_ADD + P_REXW, TCG_REG_EAX, TCG_REG_L1);
    /* RAX = the return address for the helper */

    tcg_out_mov(s, TCG_TYPE_PTR, arg[0], TCG_AREG0);
    tcg_out_ld(s, TCG_TYPE_I64, arg[1], TCG_REG_ESP,
               ofs + (is_st && !is_vec ? 24 : 16));
    if (!is_st && !is_vec) {
        tcg_out_ld(s, TCG_TYPE_I32, arg[2], TCG_REG_ESP, ofs + 8);
        tcg_out_mov(s, TCG_TYPE_I64, arg[3], TCG_REG_EAX);
    } else {
        if (is_vec) {
            tcg_out_modrm_offset(s, OPC_LEA + P_REXW, arg[2], TCG_REG_ESP,
                                 ofs + 24);
        } else {
            tcg_out_ld(s, TCG_TYPE_I64, arg[2], TCG_REG_ESP, ofs + 16);
        }
        tcg_out_ld(s, TCG_TYPE_I32, arg[3], TCG_REG_ESP, ofs + 8);
#ifdef _WIN64
        tcg_out_st(s, TCG_TYPE_I64, TCG_REG_EAX, TCG_REG_ESP, 32);
#else
        tcg_out_mov(s, TCG_TYPE_I64, arg[4], TCG_REG_EAX);
#endif
    }
    tcg_out_branch(s, 1, func);
    if (!is_st && !is_vec) {
        tcg_out_st(s, TCG_TYPE_I64, TCG_REG_EAX, TCG_REG_ESP, ofs);
    }

    for (int i = 0; i < vec_size / 32; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, 48 + i * 32);
    }
    tcg_out_move_sp(s, sub);
    for (int r = 15; r >= 0; r--) {
        if (tcg_regset_test_reg(save, r)) {
            tcg_out_pop(s, r);
        }
    }
    tcg_out_opc(s, OPC_RET, 0, 0, 0);
    return start;
}

static void tcg_out_ldst_thunks(TCGContext *s)
{
    for (int i = MO_8; i <= MO_64; i++) {
        tcg_ld_thunk[i] = tcg_out_ldst_thunk(s, qemu_ld_helpers[i], false,
                                             false);
        tcg_st_thunk[i] = tcg_out_ldst_thunk(s, qemu_st_helpers[i], true,
                                             false);
    }
    tcg_ldv_thunk = tcg_out_ldst_thunk(s, helper_ldv_mmu, false, true);
    tcg_stv_thunk = tcg_out_ldst_thunk(s, helper_stv_mmu, true, true);
}

'''+s[j:]
a="""    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);
"""
assert s.count(a)==1
s=s.replace(a,a+"""
    tcg_out_ldst_thunks(s);
""")
open(T+"/tcg/i386/tcg-target.c.inc","w").write(s)

s=open(T+"/accel/tcg/ldst_common.c.inc").read()
a="""void helper_st_i128(CPUArchState *env, uint64_t addr, Int128 val, MemOpIdx oi)
{
    helper_st16_mmu(env, addr, val, oi, GETPC());
}

"""
assert s.count(a)==1
s=s.replace(a,a+r'''/*
 * Slow path for vectors and pairs of registers.  The data is in @buf, less
 * than 16 bytes are zero extended.
 */
void helper_ldv_mmu(CPUArchState *env, uint64_t addr, void *buf,
                    uint32_t oi, uintptr_t ra);
void helper_stv_mmu(CPUArchState *env, uint64_t addr, const void *buf,
                    uint32_t oi, uintptr_t ra);

void helper_ldv_mmu(CPUArchState *env, uint64_t addr, void *buf,
                    uint32_t oi, uintptr_t ra)
{
    MemOp mop = get_memop(oi);
    int mmu_idx = get_mmuidx(oi);
    Int128 *val = buf;

    switch (mop & MO_SIZE) {
    case MO_32:
        *val = int128_make64(helper_ldul_mmu(env, addr, oi, ra));
        break;
    case MO_64:
        *val = int128_make64(helper_ldq_mmu(env, addr, oi, ra));
        break;
    case MO_128:
        *val = helper_ld16_mmu(env, addr, oi, ra);
        break;
    case MO_256:
        /* Any alignment check is for the whole. */
        val[0] = helper_ld16_mmu(env, addr,
                                 make_memop_idx((mop & ~MO_SIZE) | MO_128,
                                                mmu_idx), ra);
        val[1] = helper_ld16_mmu(env, addr + 16,
                                 make_memop_idx(MO_128 | MO_LE |
                                                MO_ATOM_IFALIGN_PAIR,
                                                mmu_idx), ra);
        break;
    default:
        g_assert_not_reached();
    }
}

void helper_stv_mmu(CPUArchState *env, uint64_t addr, const void *buf,
                    uint32_t oi, uintptr_t ra)
{
    MemOp mop = get_memop(oi);
    int mmu_idx = get_mmuidx(oi);
    const Int128 *val = buf;

    switch (mop & MO_SIZE) {
    case MO_32:
        helper_stl_mmu(env, addr, *(const uint32_t *)buf, oi, ra);
        break;
    case MO_64:
        helper_stq_mmu(env, addr, *(const uint64_t *)buf, oi, ra);
        break;
    case MO_128:
        helper_st16_mmu(env, addr, val[0], oi, ra);
        break;
    case MO_256:
#ifndef CONFIG_USER_ONLY
        if (((addr ^ (addr + 31)) & TARGET_PAGE_MASK) &&
            !(addr & ((1 << memop_alignment_bits(mop)) - 1))) {
            /* Do not write to the first page if the second one faults. */
            probe_write(env, (addr + 31) & TARGET_PAGE_MASK, 1, mmu_idx, ra);
        }
#endif
        helper_st16_mmu(env, addr, val[0],
                        make_memop_idx((mop & ~MO_SIZE) | MO_128, mmu_idx),
                        ra);
        helper_st16_mmu(env, addr + 16, val[1],
                        make_memop_idx(MO_128 | MO_LE | MO_ATOM_IFALIGN_PAIR,
                                       mmu_idx), ra);
        break;
    default:
        g_assert_not_reached();
    }
}

''')
open(T+"/accel/tcg/ldst_common.c.inc","w").write(s)
