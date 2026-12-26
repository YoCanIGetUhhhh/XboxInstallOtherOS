#!/usr/bin/env python3
"""ras.py <qemu-src> (after lazy.py, ahead.py, jc2.py): guest calls and returns use the host's return address prediction.

While generated code runs, the stack pointer points to a small separate stack.  A guest CALL puts the return address
there and does a host call that ends right behind it; a guest RET compares its target and does a host return, which
continues with a direct jump to the next block.  No jump cache lookup is needed.  C code runs on the normal stack;
temporaries of generated code live in front of env.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("ras.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("ras: %s OK" % path)


sub("include/hw/core/cpu.h", [("""typedef struct CPUNegativeOffsetState {
""", """typedef struct CPUNegativeOffsetState {
    /* Temporaries of generated code, see tcg_target_qemu_prologue() */
    uint64_t tcg_frame[128] QEMU_ALIGNED(64);
    /*
     * While generated code runs, the stack pointer is in the stack for return
     * addresses, see tb_ras_init().  @c_sp is the one for C code; @ras_sp is
     * up to date whenever C code runs.
     */
    uint64_t *ras_base;
    uint64_t *ras_sp;
    uintptr_t c_sp;
""")])

sub("accel/tcg/tb-jmp-cache.h", [("""void tb_jc_init(CPUState *cpu);
""", """void tb_jc_init(CPUState *cpu);

/*
 * The stack for return addresses: the address where the host continues, and
 * the guest address.  It starts in the last page of an aligned area; the rest
 * is for the slow paths of generated code (and for a debugger's exceptions).
 */
#define TB_RAS_ALLOC     (64 * 1024)
#define TB_RAS_PAD       (16 * 16)          /* entries which are never used */
#define TB_RAS_FULL_MASK 0xf00              /* all zero: start again */
#define TB_RAS_INVALID   0x5aa5000000000001ull  /* not a possible address */
void tb_ras_init(CPUState *cpu);
void tb_ras_clear(CPUState *cpu);
void tb_ras_clear_page(CPUState *cpu, vaddr page);
""")])

s = open(ROOT + "accel/tcg/tb-jmp-cache.c").read()
s += """
void tb_ras_init(CPUState *cpu)
{
    char *p = qemu_memalign(TB_RAS_ALLOC, TB_RAS_ALLOC);

    cpu->neg.ras_base = (uint64_t *)(p + TB_RAS_ALLOC - TB_RAS_PAD);
    cpu->neg.ras_sp = (uint64_t *)(p + TB_RAS_ALLOC - 4096);
    tb_ras_clear(cpu);
    for (int i = 0; i < TB_RAS_PAD / 8; i += 2) {
        cpu->neg.ras_base[i] = (uintptr_t)tcg_ras_drop;
        cpu->neg.ras_base[i + 1] = TB_RAS_INVALID;
    }
    cpu->neg.ras_sp = cpu->neg.ras_base;
}

/*
 * Forget all return addresses.  Called by the vCPU, or while it is not
 * running.  Generated code can be waiting for the caller, therefore the
 * position does not change.
 */
void tb_ras_clear(CPUState *cpu)
{
    for (uint64_t *p = cpu->neg.ras_sp; p < cpu->neg.ras_base; p += 2) {
        p[0] = (uintptr_t)tcg_ras_drop;
        p[1] = TB_RAS_INVALID;
    }
}

void tb_ras_clear_page(CPUState *cpu, vaddr page)
{
    for (uint64_t *p = cpu->neg.ras_sp; p < cpu->neg.ras_base; p += 2) {
        if (((p[1] ^ page) & TARGET_PAGE_MASK) == 0) {
            p[0] = (uintptr_t)tcg_ras_drop;
            p[1] = TB_RAS_INVALID;
        }
    }
}
"""
open(ROOT + "accel/tcg/tb-jmp-cache.c", "w").write(s)

sub("accel/tcg/cpu-exec.c", [("""    tb_jc_init(cpu);
""", """    tb_jc_init(cpu);
    tb_ras_init(cpu);
""")])
sub("accel/tcg/translate-all.c", [("""    for (int i = 0; i < TB_JC_SLOTS; i++) {
        tb_jc_clear(cpu->tb_jmp_cache[i]);
    }
    tlb_contexts_drop_jmp_cache(cpu);
""", """    for (int i = 0; i < TB_JC_SLOTS; i++) {
        tb_jc_clear(cpu->tb_jmp_cache[i]);
    }
    tb_ras_clear(cpu);
    tlb_contexts_drop_jmp_cache(cpu);
""")])
sub("accel/tcg/cputlb.c", [
("""static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

""", """static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    tb_ras_clear_page(cpu, page);
"""),
("""    for (; m; m &= m - 1) {
        tb_jc_clear(cpu->tb_jmp_cache[ctz32(m)]);
    }
""", """    for (; m; m &= m - 1) {
        tb_jc_clear(cpu->tb_jmp_cache[ctz32(m)]);
    }
    tb_ras_clear(cpu);
"""),
("""        CPUTLBContext *next = tlb_find_context(cpu, tag, &keep);

""", """        CPUTLBContext *next = tlb_find_context(cpu, tag, &keep);

        tb_ras_clear(cpu);
"""),
])
sub("accel/tcg/tb-maint.c", [("""    tb_remove_from_jmp_list(tb, 0);
    tb_remove_from_jmp_list(tb, 1);
""", """    tb_remove_from_jmp_list(tb, 0);
    tb_remove_from_jmp_list(tb, 1);
    /*
     * A return address can still lead into this block.  Its jump is no longer
     * in the list of the block it goes to, so it must not go there.
     */
    for (int n = 0; n < 2; n++) {
        if (tb->jmp_insn_offset[n] != TB_JMP_OFFSET_INVALID) {
            tb_reset_jump(tb, n);
        }
    }
""")])

sub("include/tcg/tcg.h", [("""void tcg_set_frame(TCGContext *s, TCGReg reg, intptr_t start, intptr_t size);
""", """void tcg_set_frame(TCGContext *s, TCGReg reg, intptr_t start, intptr_t size);

/* Where a guest return continues if its address has been forgotten */
extern const void *tcg_ras_drop;
""")])
sub("include/tcg/tcg-opc.h", [("DEF(goto_pc, 0, 1, 1, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)", "DEF(goto_pc, 0, 1, 2, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)")])
sub("include/tcg/tcg-op-common.h", [("""void tcg_gen_goto_pc(TCGv_i64 pc, intptr_t jc_ofs);
""", """void tcg_gen_goto_pc(TCGv_i64 pc, intptr_t jc_ofs);
/* The same for a return; @slot is the one of tb_jc_slot(). */
void tcg_gen_return_to_pc(TCGv_i64 pc, intptr_t jc_ofs, int slot);
/* Before the jump of a call: exit 1 of the block will go to @ret. */
void tcg_gen_push_return(TCGv_i64 ret, int slot);
""")])
sub("tcg/tcg-op.c", [("""    tcg_gen_op2(INDEX_op_goto_pc, TCG_TYPE_I64, tcgv_i64_arg(pc), jc_ofs);
}
""", """    tcg_gen_op3(INDEX_op_goto_pc, TCG_TYPE_I64, tcgv_i64_arg(pc), jc_ofs, 0);
}

void tcg_gen_return_to_pc(TCGv_i64 pc, intptr_t jc_ofs, int slot)
{
    plugin_gen_disable_mem_helpers();
    tcg_gen_op3(INDEX_op_goto_pc, TCG_TYPE_I64, tcgv_i64_arg(pc), jc_ofs,
                slot + 1);
}

void tcg_gen_push_return(TCGv_i64 ret, int slot)
{
    tcg_gen_op2(INDEX_op_x86_ras_push, TCG_TYPE_I64, tcgv_i64_arg(ret), slot);
}
""")])
sub("tcg/i386/tcg-target-opc.h.inc", [("""DEF(x86_simd3, 1, 3, 1, 0)
""", """DEF(x86_simd3, 1, 3, 1, 0)
DEF(x86_ras_push, 0, 1, 1, TCG_OPF_SIDE_EFFECTS)
""")])
sub("tcg/tcg.c", [
("""void tcg_set_frame(TCGContext *s, TCGReg reg, intptr_t start, intptr_t size)
{
    s->frame_start = start;
    s->frame_end = start + size;
    s->frame_temp
        = tcg_global_reg_new_internal(s, TCG_TYPE_PTR, reg, "_frame");
}
""", """void tcg_set_frame(TCGContext *s, TCGReg reg, intptr_t start, intptr_t size)
{
    s->frame_start = start;
    s->frame_end = start + size;
    if (reg == TCG_AREG0) {
        s->frame_temp = tcgv_ptr_temp(tcg_env);
        return;
    }
    s->frame_temp
        = tcg_global_reg_new_internal(s, TCG_TYPE_PTR, reg, "_frame");
}
"""),
("""    allocated_regs &= ~pin_clobbered;

    /*
     * Move inputs into place in reverse order,
""", """    allocated_regs &= ~pin_clobbered;

    tcg_out_call_begin(s);

    /*
     * Move inputs into place in reverse order,
"""),
("""static void tcg_out_call(TCGContext *s, const tcg_insn_unit *target,
""", """static void tcg_out_call_begin(TCGContext *s);
static void tcg_out_call(TCGContext *s, const tcg_insn_unit *target,
"""),
])

sub("tcg/i386/tcg-target.c.inc", [
("""static const tcg_insn_unit *tcg_goto_pc_miss;

""", """static const tcg_insn_unit *tcg_goto_pc_miss;
static const tcg_insn_unit *tcg_ras_miss;
const void *tcg_ras_drop;

#define NEG_OFS(field) \\
    ((intptr_t)offsetof(CPUState, neg.field) - (intptr_t)sizeof(CPUState))

"""),
("""static void tcg_out_call(TCGContext *s, const tcg_insn_unit *dest,
                         const TCGHelperInfo *info)
{
    tcg_out_branch(s, 1, dest);
""", """/* C code needs its own stack, see tb_ras_init(). */
static void tcg_out_call_begin(TCGContext *s)
{
    tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
}

static void tcg_out_call(TCGContext *s, const tcg_insn_unit *dest,
                         const TCGHelperInfo *info)
{
    tcg_out_branch(s, 1, dest);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
"""),
("""    int params = (is_st && !is_vec ? 4 : 3) + (is_vec ? 4 : 0) + 1;
    int n = 0, sub, ofs;
""", """    int params = (is_st && !is_vec ? 4 : 3) + (is_vec ? 4 : 0) + 1;
    int n = 0, ofs;
"""),
("""    /* The space at the bottom is for the Win64 calling convention. */
    sub = 48 + vec_size;
    sub += ((params + n) * 8 + sub) & 15;
    tcg_out_move_sp(s, -sub);
    for (int i = 0; i < vec_size / 32; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, 48 + i * 32);
    }

    /* [ofs]: where the access is, then the MemOpIdx, [the data,] the address */
    ofs = sub + n * 8 + 8;
""", """    tcg_out_move_sp(s, -vec_size);
    for (int i = 0; i < vec_size / 32; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, i * 32);
    }

    /* [ofs]: where the access is, then the MemOpIdx, [the data,] the address */
    ofs = vec_size + n * 8 + 8;
"""),
("""        tcg_out_ld(s, TCG_TYPE_I32, arg[3], TCG_REG_ESP, ofs + 8);
#ifdef _WIN64
        tcg_out_st(s, TCG_TYPE_I64, TCG_REG_EAX, TCG_REG_ESP, 32);
#else
        tcg_out_mov(s, TCG_TYPE_I64, arg[4], TCG_REG_EAX);
#endif
    }
    tcg_out_branch(s, 1, func);
""", """        tcg_out_ld(s, TCG_TYPE_I32, arg[3], TCG_REG_ESP, ofs + 8);
#ifndef _WIN64
        tcg_out_mov(s, TCG_TYPE_I64, arg[4], TCG_REG_EAX);
#endif
    }
    /* The position in the block, then the stack for C code */
    QEMU_BUILD_BUG_ON(TCG_REG_R11 == TCG_REG_L1);
    tcg_out_modrm_offset(s, OPC_LEA + P_REXW, TCG_REG_R11, TCG_REG_ESP,
                         vec_size + (n + params) * 8);
    tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_R11, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
#ifdef _WIN64
    if (is_st || is_vec) {
        tcg_out_st(s, TCG_TYPE_I64, TCG_REG_EAX, TCG_REG_ESP, 32);
    }
#endif
    tcg_out_branch(s, 1, func);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_move_sp(s, -(vec_size + (n + params) * 8));
"""),
("""        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, 48 + i * 32);
    }
    tcg_out_move_sp(s, sub);
""", """        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, i * 32);
    }
    tcg_out_move_sp(s, vec_size);
"""),
("""void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
""", """/* A guest call: see tb_ras_init().  The jump to the function comes next. */
static void tcg_out_ras_push(TCGContext *s, TCGReg ret, int slot)
{
    uintptr_t tb = (uintptr_t)tcg_splitwx_to_rx((void *)s->gen_tb);
    tcg_insn_unit *full, *mismatch, *call;

    /* test esp, mask */
    tcg_out_modrm(s, OPC_GRP3_Ev, EXT3_TESTi, TCG_REG_ESP);
    tcg_out32(s, TB_RAS_FULL_MASK);
    tcg_out_opc(s, OPC_JCC_long + JCC_JE, 0, 0, 0);
    full = s->code_ptr;
    s->code_ptr += 4;
    tcg_out_section(s, true);
    tcg_patch32(full, s->code_ptr - full - 4);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_base));
    tcg_out_jmp(s, tcg_splitwx_to_rx(full + 4));
    tcg_out_section(s, false);

    tcg_out_push(s, ret);
    tcg_out_opc(s, OPC_CALL_Jz, 0, 0, 0);
    call = s->code_ptr;
    s->code_ptr += 4;

    /* Here comes the return: see INDEX_op_goto_pc. */
    tcg_out8(s, 0x3c); /* cmp al, imm8 */
    tcg_out8(s, slot);
    tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
    mismatch = s->code_ptr;
    s->code_ptr += 4;
    tcg_out_pop(s, TCG_REG_ECX);
    tcg_out_goto_tb(s, 1);
    /* This is the cold section. */
    tcg_out_exit_tb(s, tb | 1);
    tcg_patch32(mismatch, s->code_ptr - mismatch - 4);
    tcg_out_pop(s, TCG_REG_ECX);
    tcg_out_jmp(s, tcg_code_gen_epilogue);
    tcg_out_section(s, false);

    tcg_patch32(call, s->code_ptr - call - 4);
}

void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
"""),
("""            /* Also see tcg_out_goto_pc_miss() */
            TCGReg t = TCG_REG_EAX;
""", """            /* Also see tcg_out_goto_pc_miss() */
            TCGReg t = TCG_REG_EAX;

            if (a2) {
                /* Also see tcg_out_ras_push() and tcg_out_ras_stubs() */
                tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, a0,
                                     TCG_REG_ESP, 8);
                tcg_out_opc(s, OPC_MOVL_Iv + LOWREGMASK(t), 0, t, 0);
                tcg_out32(s, a2 - 1);
                tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
                tcg_out32(s, tcg_pcrel_diff(s, tcg_ras_miss) - 4);
                tcg_out_opc(s, OPC_RET, 0, 0, 0);
                break;
            }
"""),
("""    case INDEX_op_x86_simd3:
        tcg_out_x86_simd(s, args[4], a0, a2, args[3]);
        break;
""", """    case INDEX_op_x86_simd3:
        tcg_out_x86_simd(s, args[4], a0, a2, args[3]);
        break;
    case INDEX_op_x86_ras_push:
        tcg_out_ras_push(s, a0, a1);
        break;
"""),
("""    case INDEX_op_goto_pc:
        return C_O0_I1(c);
""", """    case INDEX_op_goto_pc:
        return C_O0_I1(c);
    case INDEX_op_x86_ras_push:
        return C_O0_I1(r);
"""),
("""#define VEC_SAVE_OFS    (TCG_STATIC_CALL_ARGS_SIZE + CPU_TEMP_BUF_NLONGS * (int)sizeof(long))
""", """#define VEC_SAVE_OFS    TCG_STATIC_CALL_ARGS_SIZE
"""),
("""      + TCG_STATIC_CALL_ARGS_SIZE \\
      + CPU_TEMP_BUF_NLONGS * sizeof(long) \\
      + VEC_SAVE_SIZE \\
""", """      + TCG_STATIC_CALL_ARGS_SIZE \\
      + VEC_SAVE_SIZE \\
"""),
("""static void tcg_target_qemu_prologue(TCGContext *s)
{
    int i, stack_addend;
""", """/* A guest return whose target is not the last address; RCX, RAX = slot */
static void tcg_out_ras_stubs(TCGContext *s)
{
    const TCGReg pc = TCG_REG_ECX, t = TCG_REG_EAX, jc = TCG_REG_EDX;
    tcg_insn_unit *skip;

    /* The address was TB_RAS_INVALID, which the guest cannot execute. */
    tcg_ras_drop = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_base));
    tcg_out_jmp(s, tcg_code_gen_epilogue);

    tcg_ras_miss = tcg_splitwx_to_rx(s->code_ptr);
    for (int i = 1; i <= 6; i++) {
        QEMU_BUILD_BUG_ON(TB_RAS_PAD <= 7 * 16);
        tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, pc, TCG_REG_ESP,
                             i * 16 + 8);
        tcg_out_opc(s, OPC_JCC_short + JCC_JNE, 0, 0, 0);
        skip = s->code_ptr++;
        tcg_out_move_sp(s, i * 16);
        tcg_out_opc(s, OPC_RET, 0, 0, 0);
        tcg_patch8(skip, s->code_ptr - skip - 1);
    }
    /*
     * Not found: either the call has not put its address there, or this is a
     * jump that looks like a return.  Then the last address is still needed,
     * or the next return finds the right one behind it.
     */

    /* The same as INDEX_op_goto_pc */
    tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0,
                         NEG_OFS(icount_decr.u32));
    tcg_out8(s, 0);
    tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
    tcg_out32(s, tcg_pcrel_diff(s, tcg_code_gen_epilogue) - 4);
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
    tcg_out32(s, tcg_pcrel_diff(s, tcg_goto_pc_miss) - 4);
    tcg_out_modrm_offset(s, OPC_GRP5, EXT5_JMPN_Ev, t,
                         offsetof(TBJumpEntry, code));
}

static void tcg_target_qemu_prologue(TCGContext *s)
{
    int i, stack_addend;
"""),
("""    tcg_set_frame(s, TCG_REG_CALL_STACK, TCG_STATIC_CALL_ARGS_SIZE,
                  CPU_TEMP_BUF_NLONGS * sizeof(long));
""", """    QEMU_BUILD_BUG_ON(NEG_OFS(tcg_frame) & 63);
    tcg_set_frame(s, TCG_AREG0, NEG_OFS(tcg_frame),
                  sizeof(((CPUState *)0)->neg.tcg_frame));
"""),
("""        tcg_out_mov(s, TCG_TYPE_PTR, TCG_REG_EAX, tcg_target_call_iarg_regs[1]);
        tcg_out_pins(s, true, ALL_GENERAL_REGS);
""", """        tcg_out_mov(s, TCG_TYPE_PTR, TCG_REG_EAX, tcg_target_call_iarg_regs[1]);
        tcg_out_pins(s, true, ALL_GENERAL_REGS);
        tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
        tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
"""),
("""    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    tcg_out_pins(s, false, ALL_GENERAL_REGS);
""", """    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    tcg_out_call_begin(s);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
"""),
("""    tcg_out_goto_pc_miss(s);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
""", """    tcg_out_goto_pc_miss(s);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_call_begin(s);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
"""),
("""    tcg_out_ldst_thunks(s);
}""", """    tcg_out_ras_stubs(s);
    tcg_out_ldst_thunks(s);
}"""),
])

sub("target/i386/tcg/translate.c", [
("typedef struct DisasContext {\n    DisasContextBase base;\n", "typedef struct DisasContext {\n    DisasContextBase base;\n\n    bool is_ret;           /* the jump at the end is a near return */\n"),
("""static void gen_goto_eip(DisasContext *s)
{
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    TranslationBlock *tb = s->base.tb;

    if (PE(s) && !VM86(s) && s->cs_base == 0 &&
        !(s->flags & (HF_TF_MASK | HF_RF_MASK | HF_INHIBIT_IRQ_MASK |
                      HF_MPX_EN_MASK)) &&
        tb_cflags(tb) == tcg_ctx->cpu->tcg_cflags) {
        int slot = tb_jc_slot(tb->flags);

        if (slot >= 0) {
            tcg_gen_goto_pc(cpu_eip,
                            (intptr_t)offsetof(X86CPU,
                                               parent_obj.tb_jmp_cache[slot]) -
                            (intptr_t)offsetof(X86CPU, env));
            return;
        }
    }
#endif
    tcg_gen_lookup_and_goto_ptr();
}
""", """#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
/* The slot of the jump cache for the next block, or -1 */
static int gen_goto_eip_slot(DisasContext *s)
{
    TranslationBlock *tb = s->base.tb;

    if (PE(s) && !VM86(s) && s->cs_base == 0 &&
        !(s->flags & (HF_TF_MASK | HF_RF_MASK | HF_INHIBIT_IRQ_MASK |
                      HF_MPX_EN_MASK)) &&
        tb_cflags(tb) == tcg_ctx->cpu->tcg_cflags) {
        return tb_jc_slot(tb->flags);
    }
    return -1;
}
#endif

/* A near call: its return can continue in this page without a lookup. */
static void gen_call_return(DisasContext *s, TCGv ret)
{
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    int slot = s->jmp_opt ? gen_goto_eip_slot(s) : -1;

    if (slot >= 0 && translator_is_same_page(&s->base, s->pc)) {
        if (!CODE64(s)) {
            TCGv t = tcg_temp_new();

            tcg_gen_ext32u_tl(t, ret);
            ret = t;
        }
        tcg_gen_push_return(ret, slot);
    }
#endif
}

static void gen_goto_eip(DisasContext *s)
{
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    int slot = gen_goto_eip_slot(s);

    if (slot >= 0) {
        intptr_t ofs = (intptr_t)offsetof(X86CPU,
                                          parent_obj.tb_jmp_cache[slot]) -
                       (intptr_t)offsetof(X86CPU, env);

        if (s->is_ret) {
            tcg_gen_return_to_pc(cpu_eip, ofs, slot);
        } else {
            tcg_gen_goto_pc(cpu_eip, ofs);
        }
        return;
    }
#endif
    tcg_gen_lookup_and_goto_ptr();
}
"""),
("""    dc->cc_op = CC_OP_DYNAMIC;
    dc->cc_op_dirty = false;
""", """    dc->cc_op = CC_OP_DYNAMIC;
    dc->cc_op_dirty = false;
    dc->is_ret = false;
"""),
])
sub("target/i386/tcg/emit.c.inc", [
("""static void gen_CALL(DisasContext *s, X86DecodedInsn *decode)
{
    gen_push_v(s, eip_next_tl(s));
""", """static void gen_CALL(DisasContext *s, X86DecodedInsn *decode)
{
    TCGv ret = eip_next_tl(s);

    gen_push_v(s, ret);
    gen_call_return(s, ret);
"""),
("""static void gen_CALL_m(DisasContext *s, X86DecodedInsn *decode)
{
    gen_push_v(s, eip_next_tl(s));
""", """static void gen_CALL_m(DisasContext *s, X86DecodedInsn *decode)
{
    TCGv ret = eip_next_tl(s);

    gen_push_v(s, ret);
    gen_call_return(s, ret);
"""),
("""    MemOp ot = gen_pop_T0(s);
    gen_stack_update(s, adjust + (1 << ot));
    gen_op_jmp_v(s, s->T0);
    gen_bnd_jmp(s);
    s->base.is_jmp = DISAS_JUMP;
""", """    MemOp ot = gen_pop_T0(s);
    gen_stack_update(s, adjust + (1 << ot));
    gen_op_jmp_v(s, s->T0);
    gen_bnd_jmp(s);
    s->base.is_jmp = DISAS_JUMP;
    s->is_ret = true;
"""),
])
