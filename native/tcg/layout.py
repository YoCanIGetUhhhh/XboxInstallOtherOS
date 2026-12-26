#!/usr/bin/env python3
"""Step 3 (after jc.py): dense hot code. Block headers, slow paths and exit stubs go to a cold area."""
import sys,re
T=sys.argv[1]
def R(p,pairs):
    p=T+"/"+p; s=open(p).read()
    for a,b in pairs:
        assert s.count(a)==1,(p,s.count(a),a[:120]); s=s.replace(a,b)
    open(p,"w").write(s)

R("include/tcg/tcg.h",[
("""    void *code_gen_highwater;
""","""    void *code_gen_highwater;

    /*
     * Each region has two parts: the code that normally runs, and a cold
     * part for the TranslationBlocks, slow paths and exits.  @code_ptr is in
     * the cold part while @in_cold is set, and @other_ptr is for the other.
     */
    void *cold_gen_ptr;
    void *cold_gen_highwater;
    tcg_insn_unit *other_ptr;
    bool in_cold;
"""),
])
R("tcg/region.c",[
("""    s->code_gen_highwater = end - TCG_HIGHWATER;
}
""","""    s->cold_gen_highwater = end - TCG_HIGHWATER;
    s->cold_gen_ptr = start + QEMU_ALIGN_DOWN((size_t)(end - start) / 64 *
                                              TCG_HOT_SHARE, 4096);
    s->code_gen_highwater = s->cold_gen_ptr - TCG_HIGHWATER;
}
"""),
])
s=open(T+"/tcg/tcg-internal.h").read()
m=re.search(r"#define TCG_HIGHWATER \d+\n",s); assert m
s=s.replace(m[0],m[0]+"\n/* Part of each region for the code that normally runs, in 1/64. */\n#define TCG_HOT_SHARE 30\n"); open(T+"/tcg/tcg-internal.h","w").write(s)

R("include/exec/translation-block.h",[
("""    uint16_t jmp_reset_offset[2]; /* offset of original jump target */
    uint16_t jmp_insn_offset[2];  /* offset of direct jump insn */
""","""    uint16_t jmp_insn_offset[2];  /* offset of direct jump insn */
    int32_t jmp_reset_offset[2];  /* offset of original jump target */
    uint32_t search_offset;       /* unwind data, from the start of this */
"""),
])
R("accel/tcg/monitor.c",[
("    if (tb->jmp_reset_offset[0] != TB_JMP_OFFSET_INVALID) {","    if (tb->jmp_insn_offset[0] != TB_JMP_OFFSET_INVALID) {"),
("        if (tb->jmp_reset_offset[1] != TB_JMP_OFFSET_INVALID) {","        if (tb->jmp_insn_offset[1] != TB_JMP_OFFSET_INVALID) {"),
])

R("tcg/tcg.c",[
("""static void set_jmp_reset_offset(TCGContext *s, int which)
{
    /*
     * We will check for overflow at the end of the opcode loop in
     * tcg_gen_code, where we bound tcg_current_code_size to UINT16_MAX.
     */
    s->gen_tb->jmp_reset_offset[which] = tcg_current_code_size(s);
}
""","""/* Go on in the cold or the normal part of the code buffer. */
static void tcg_out_section(TCGContext *s, bool cold)
{
    if (s->in_cold != cold) {
        tcg_insn_unit *p = s->code_ptr;

        s->code_ptr = s->other_ptr;
        s->other_ptr = p;
        s->in_cold = cold;
    }
}

static void set_jmp_reset_offset(TCGContext *s, int which)
{
    /* The buffer is not larger than 2GB. */
    s->gen_tb->jmp_reset_offset[which] = tcg_ptr_byte_diff(s->code_ptr,
                                                           s->code_buf);
}
"""),
("""        if (unlikely((void *)s->code_ptr > s->code_gen_highwater)) {
            return -1;
        }
    }
    return 0;
}
""","""        if (unlikely((void *)s->code_ptr > s->cold_gen_highwater)) {
            return -1;
        }
    }
    return 0;
}
"""),
("""            if (unlikely(a > s->code_gen_highwater)) {
                return -1;
""","""            if (unlikely(a > s->cold_gen_highwater)) {
                return -1;
"""),
("""    uintptr_t align = qemu_icache_linesize;
    TranslationBlock *tb;
    void *next;

 retry:
    tb = (void *)ROUND_UP((uintptr_t)s->code_gen_ptr, align);
    next = (void *)ROUND_UP((uintptr_t)(tb + 1), align);

    if (unlikely(next > s->code_gen_highwater)) {
        if (tcg_region_alloc(s)) {
            return NULL;
        }
        goto retry;
    }
    qatomic_set(&s->code_gen_ptr, next);
    return tb;
""","""    TranslationBlock *tb;
    void *next;

 retry:
    tb = (void *)ROUND_UP((uintptr_t)s->cold_gen_ptr, 32);
    next = tb + 1;

    if (unlikely(next > s->cold_gen_highwater ||
                 s->code_gen_ptr > s->code_gen_highwater)) {
        if (tcg_region_alloc(s)) {
            return NULL;
        }
        goto retry;
    }
    s->cold_gen_ptr = next;
    return tb;
"""),
("""    s->code_buf = tcg_splitwx_to_rw(tb->tc.ptr);
    s->code_ptr = s->code_buf;
    s->data_gen_ptr = NULL;

    QSIMPLEQ_INIT(&s->ldst_labels);
""","""    s->code_buf = tcg_splitwx_to_rw(tb->tc.ptr);
    s->code_ptr = s->code_buf;
    s->other_ptr = s->cold_gen_ptr;
    s->in_cold = false;
    s->data_gen_ptr = NULL;

    QSIMPLEQ_INIT(&s->ldst_labels);
"""),
("""        case INDEX_op_exit_tb:
            tcg_out_exit_tb(s, op->args[0]);
            break;
        case INDEX_op_goto_tb:
            tcg_out_goto_tb(s, op->args[0]);
            break;
""","""        case INDEX_op_exit_tb:
            tcg_out_exit_tb(s, op->args[0]);
            tcg_out_section(s, false);
            break;
        case INDEX_op_goto_tb:
            /*
             * Once it is linked, nothing up to the following exit_tb is
             * executed: go to the cold part for that.
             */
            tcg_out_goto_tb(s, op->args[0]);
            tcg_debug_assert(s->in_cold);
            break;
"""),
("""        if (unlikely((void *)s->code_ptr > s->code_gen_highwater)) {
            return -1;
        }
        /* Test for TB overflow, as seen by gen_insn_end_off.  */
        if (unlikely(tcg_current_code_size(s) > UINT16_MAX)) {
            return -2;
        }
    }
""","""        if (unlikely(s->in_cold)) {
            if (unlikely((void *)s->code_ptr > s->cold_gen_highwater)) {
                return -1;
            }
            continue;
        }
        if (unlikely((void *)s->code_ptr > s->code_gen_highwater)) {
            return -1;
        }
        /* Test for TB overflow, as seen by gen_insn_end_off.  */
        if (unlikely(tcg_current_code_size(s) > UINT16_MAX)) {
            return -2;
        }
    }
    tcg_debug_assert(!s->in_cold);
"""),
("""    s->gen_insn_end_off[num_insns] = tcg_current_code_size(s);

    /* Generate TB finalization at the end of block */
""","""    s->gen_insn_end_off[num_insns] = tcg_current_code_size(s);
    code_size = tcg_current_code_size(s);

    /* Generate TB finalization at the end of block */
    tcg_out_section(s, true);
"""),
("""    int i, start_words, num_insns;
    TCGOp *op;

    if (unlikely(qemu_loglevel_mask(CPU_LOG_TB_OP)
""","""    int i, start_words, num_insns, code_size;
    TCGOp *op;

    if (unlikely(qemu_loglevel_mask(CPU_LOG_TB_OP)
"""),
("""    flush_idcache_range((uintptr_t)tcg_splitwx_to_rx(s->code_buf),
                        (uintptr_t)s->code_buf,
                        tcg_ptr_byte_diff(s->code_ptr, s->code_buf));
#endif

    return tcg_current_code_size(s);
""","""    flush_idcache_range((uintptr_t)tcg_splitwx_to_rx(s->code_buf),
                        (uintptr_t)s->code_buf, code_size);
#endif

    return code_size;
"""),
])
s=open(T+"/tcg/i386/tcg-target.c.inc").read()
a="""    tcg_out32(s, 0);
    set_jmp_reset_offset(s, which);
"""
assert s.count(a)==1
s=s.replace(a,"""    tcg_out32(s, 0);
    tcg_out_section(s, true);
    set_jmp_reset_offset(s, which);
"""); open(T+"/tcg/i386/tcg-target.c.inc","w").write(s)

R("accel/tcg/tb-jmp-cache.h",[
("""static inline TranslationBlock *tb_jc_code_to_tb(const void *code)
{
    return (TranslationBlock *)(tcg_splitwx_to_rw(code) -
                                ROUND_UP(sizeof(TranslationBlock),
                                         qemu_icache_linesize));
}
""","""/* The distance to the TranslationBlock is stored in front of its code. */
static inline TranslationBlock *tb_jc_code_to_tb(const void *code)
{
    return tcg_splitwx_to_rw(code) + *(const int32_t *)((uintptr_t)code - 4);
}
"""),
])
R("accel/tcg/translate-all.c",[
("    uint8_t *highwater = tcg_ctx->code_gen_highwater;\n","    uint8_t *highwater = tcg_ctx->cold_gen_highwater;\n"),
("    const uint8_t *p = tb->tc.ptr + tb->tc.size;\n","    const uint8_t *p = (const uint8_t *)tb + tb->search_offset;\n"),
("""    gen_code_buf = tcg_ctx->code_gen_ptr;
    tb->tc.ptr = tcg_splitwx_to_rx(gen_code_buf);
""","""    gen_code_buf = (void *)ROUND_UP((uintptr_t)tcg_ctx->code_gen_ptr + 4,
                                    CODE_GEN_ALIGN);
    ((int32_t *)gen_code_buf)[-1] = (void *)tb - (void *)gen_code_buf;
    tb->tc.ptr = tcg_splitwx_to_rx(gen_code_buf);
"""),
("""            tb_unlock_pages(tb);
            tcg_ctx->gen_tb = NULL;
            goto buffer_overflow;
""","""            tb_unlock_pages(tb);
            tcg_ctx->gen_tb = NULL;
            /* One of the two parts is full: take the next region. */
            tcg_ctx->code_gen_ptr = tcg_ctx->code_gen_highwater + 1;
            goto buffer_overflow;
"""),
("""    search_size = encode_search(tb, (void *)gen_code_buf + gen_code_size);
    if (unlikely(search_size < 0)) {
        tb_unlock_pages(tb);
        goto buffer_overflow;
    }
""","""    cold_end = tcg_ctx->code_ptr;
    search_size = encode_search(tb, cold_end);
    if (unlikely(search_size < 0)) {
        tb_unlock_pages(tb);
        tcg_ctx->code_gen_ptr = tcg_ctx->code_gen_highwater + 1;
        goto buffer_overflow;
    }
    tb->search_offset = cold_end - (void *)tb;
"""),
("""    int gen_code_size, search_size, max_insns;
""","""    int gen_code_size, search_size, max_insns;
    void *cold_end, *orig_code_gen_ptr;
"""),
("""    tb = tcg_tb_alloc(tcg_ctx);
""","""    tb = tcg_tb_alloc(tcg_ctx);
    orig_code_gen_ptr = tcg_ctx->code_gen_ptr;
"""),
("""            if (tcg_ctx->data_gen_ptr) {
                rx_data_gen_ptr = tcg_splitwx_to_rx(tcg_ctx->data_gen_ptr);
                code_size = (const void *)rx_data_gen_ptr - tb->tc.ptr;
                data_size = gen_code_size - code_size;
            } else {
""","""            {
"""),
("""    qatomic_set(&tcg_ctx->code_gen_ptr, (void *)
        ROUND_UP((uintptr_t)gen_code_buf + gen_code_size + search_size,
                 CODE_GEN_ALIGN));
""","""    qatomic_set(&tcg_ctx->code_gen_ptr, (void *)gen_code_buf + gen_code_size);
    tcg_ctx->cold_gen_ptr = cold_end + search_size;
"""),
("    if (tb->jmp_reset_offset[0] != TB_JMP_OFFSET_INVALID) {","    if (tb->jmp_insn_offset[0] != TB_JMP_OFFSET_INVALID) {"),
("    if (tb->jmp_reset_offset[1] != TB_JMP_OFFSET_INVALID) {","    if (tb->jmp_insn_offset[1] != TB_JMP_OFFSET_INVALID) {"),
("""        uintptr_t orig_aligned = (uintptr_t)gen_code_buf;

        orig_aligned -= ROUND_UP(sizeof(*tb), qemu_icache_linesize);
        qatomic_set(&tcg_ctx->code_gen_ptr, (void *)orig_aligned);
        tcg_tb_remove(tb);
""","""        qatomic_set(&tcg_ctx->code_gen_ptr, orig_code_gen_ptr);
        tcg_ctx->cold_gen_ptr = tb;
        tcg_tb_remove(tb);
"""),
("""void cpu_io_recompile(CPUState *cpu, uintptr_t retaddr)
{
""","""/*
 * Is this the last guest instruction of its block, or no block at all?
 * That is the condition for I/O, as it can alter the address space.
 */
bool tb_is_last_insn(uintptr_t retaddr)
{
    uint64_t data[TARGET_INSN_START_WORDS];
    TranslationBlock *tb;

    if (!in_code_gen_buffer((const void *)(retaddr - tcg_splitwx_diff))) {
        return true;
    }
    tb = tcg_tb_lookup(retaddr);
    return !tb || tb->icount == 1 ||
           cpu_unwind_data_from_tb(tb, retaddr, data) <= 1;
}

void cpu_io_recompile(CPUState *cpu, uintptr_t retaddr)
{
"""),
])
s=open(T+"/accel/tcg/translate-all.c").read()
assert "tb->tc.ptr = next" not in s
R("accel/tcg/internal-common.h",[
("""void cpu_restore_state_from_tb(""","""bool tb_is_last_insn(uintptr_t retaddr);
void cpu_restore_state_from_tb("""),
]) if "void cpu_restore_state_from_tb(" in open(T+"/accel/tcg/internal-common.h").read() else R("accel/tcg/internal-target.h",[
("""G_NORETURN void cpu_io_recompile(CPUState *cpu, uintptr_t retaddr);
""","""G_NORETURN void cpu_io_recompile(CPUState *cpu, uintptr_t retaddr);
bool tb_is_last_insn(uintptr_t retaddr);
"""),
])

# ---- no check for interrupts at the start of each block, no can_do_io
R("accel/tcg/translator.c",[
("""    if ((cflags & CF_USE_ICOUNT) || !(cflags & CF_NOIRQ)) {
        count = tcg_temp_new_i32();
""","""#ifdef TARGET_CHECKS_IRQ_IN_JUMPS
    /*
     * The target checks for exit requests in all jumps that can be part of a
     * loop: jumps back, and those that look up the next block.
     */
    if (!(cflags & CF_USE_ICOUNT)) {
        tcg_ctx->exitreq_label = NULL;
        return NULL;
    }
#endif

    if ((cflags & CF_USE_ICOUNT) || !(cflags & CF_NOIRQ)) {
        count = tcg_temp_new_i32();
"""),
("""    QEMU_BUILD_BUG_ON(sizeof_field(CPUState, neg.can_do_io) != 1);
""","""    QEMU_BUILD_BUG_ON(sizeof_field(CPUState, neg.can_do_io) != 1);
    if (!(tb_cflags(db->tb) & CF_USE_ICOUNT)) {
        /* io_prepare() finds out by itself. */
        return;
    }
"""),
])
R("accel/tcg/cputlb.c",[
("""    if (!cpu->neg.can_do_io) {
        cpu_io_recompile(cpu, retaddr);
    }
""","""    if (icount_enabled() ? !cpu->neg.can_do_io : !tb_is_last_insn(retaddr)) {
        cpu_io_recompile(cpu, retaddr);
    }
"""),
])
s=open(T+"/accel/tcg/cputlb.c").read()
if "cpu-timers.h" not in s:
    s=s.replace('#include "qemu/osdep.h"\n','#include "qemu/osdep.h"\n#include "system/cpu-timers.h"\n',1); open(T+"/accel/tcg/cputlb.c","w").write(s)
R("accel/tcg/cpu-exec.c",[
("""    cpu->neg.can_do_io = true;
    cpu_get_tb_cpu_state(env, &pc, &cs_base, &flags);
""","""    cpu->neg.can_do_io = true;
#ifdef TARGET_CHECKS_IRQ_IN_JUMPS
    if (unlikely((int32_t)qatomic_read(&cpu->neg.icount_decr.u32) < 0)) {
        return tcg_code_gen_epilogue;
    }
#endif
    cpu_get_tb_cpu_state(env, &pc, &cs_base, &flags);
"""),
])
s=open(T+"/target/i386/cpu-param.h").read()
i=s.rindex("#endif"); s=s[:i]+"""/* see gen_tb_start() */
#ifndef CONFIG_USER_ONLY
#define TARGET_CHECKS_IRQ_IN_JUMPS
#endif

"""+s[i:]; open(T+"/target/i386/cpu-param.h","w").write(s)

R("tcg/i386/tcg-target.c.inc",[
("""            TCGReg t = a0 == TCG_REG_EAX ? TCG_REG_ECX : TCG_REG_EAX;

""","""            TCGReg t = a0 == TCG_REG_EAX ? TCG_REG_ECX : TCG_REG_EAX;

            /* This can be part of a loop: see gen_tb_start() */
            tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0,
                                 offsetof(CPUNegativeOffsetState,
                                          icount_decr.u32) -
                                 sizeof(CPUNegativeOffsetState));
            tcg_out8(s, 0);
            tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
            tcg_out32(s, tcg_pcrel_diff(s, tcg_goto_pc_miss) - 4);

"""),
])

# ---- x86 front end
R("target/i386/tcg/translate.c",[
("""static void gen_update_eip_next(DisasContext *s)
{
    assert(s->pc_save != -1);
    if (tb_cflags(s->base.tb) & CF_PCREL) {
        tcg_gen_addi_tl(cpu_eip, cpu_eip, s->pc - s->pc_save);
""","""/*
 * dest = pc, computed from cpu_eip.
 *
 * Blocks which follow each other within a page do not update cpu_eip, so that
 * at the start of a block only the page number in there can be relied on.
 */
static void gen_pcrel_tl(DisasContext *s, TCGv dest, target_ulong pc)
{
    if (s->eip_page_only) {
        tcg_gen_andi_tl(dest, cpu_eip, TARGET_PAGE_MASK);
        tcg_gen_addi_tl(dest, dest, pc - (s->pc_save & TARGET_PAGE_MASK));
    } else {
        tcg_gen_addi_tl(dest, cpu_eip, pc - s->pc_save);
    }
}

static void gen_update_eip_next(DisasContext *s)
{
    assert(s->pc_save != -1);
    if (tb_cflags(s->base.tb) & CF_PCREL) {
        gen_pcrel_tl(s, cpu_eip, s->pc);
        s->eip_page_only = false;
"""),
("""static void gen_update_eip_cur(DisasContext *s)
{
    assert(s->pc_save != -1);
    if (tb_cflags(s->base.tb) & CF_PCREL) {
        tcg_gen_addi_tl(cpu_eip, cpu_eip, s->base.pc_next - s->pc_save);
""","""static void gen_update_eip_cur(DisasContext *s)
{
    assert(s->pc_save != -1);
    if (tb_cflags(s->base.tb) & CF_PCREL) {
        gen_pcrel_tl(s, cpu_eip, s->base.pc_next);
        s->eip_page_only = false;
"""),
("""        TCGv_i32 ret = tcg_temp_new_i32();
        tcg_gen_trunc_tl_i32(ret, cpu_eip);
        tcg_gen_addi_i32(ret, ret, s->pc - s->pc_save);
        return ret;
""","""        TCGv_i32 ret = tcg_temp_new_i32();
        TCGv tmp = tcg_temp_new();
        gen_pcrel_tl(s, tmp, s->pc);
        tcg_gen_trunc_tl_i32(ret, tmp);
        return ret;
"""),
("""        TCGv ret = tcg_temp_new();
        tcg_gen_addi_tl(ret, cpu_eip, s->pc - s->pc_save);
        return ret;
""","""        TCGv ret = tcg_temp_new();
        gen_pcrel_tl(s, ret, s->pc);
        return ret;
"""),
("""        TCGv ret = tcg_temp_new();
        tcg_gen_addi_tl(ret, cpu_eip, s->base.pc_next - s->pc_save);
        return ret;
""","""        TCGv ret = tcg_temp_new();
        gen_pcrel_tl(s, ret, s->base.pc_next);
        return ret;
"""),
("""            tcg_gen_addi_tl(s->A0, cpu_eip, a.disp - s->pc_save);
""","""            gen_pcrel_tl(s, s->A0, a.disp);
"""),
("""    target_ulong pc_save;
""","""    target_ulong pc_save;
    bool eip_page_only;    /* see gen_pcrel_tl() */
"""),
("""    dc->flags = flags;
""","""    dc->flags = flags;
    dc->eip_page_only = gen_eip_page_only(dc);
"""),
("""static void gen_update_eip_next(DisasContext *s)
""","""static bool gen_eip_page_only(DisasContext *s)
{
#ifdef CONFIG_USER_ONLY
    return false;
#else
    return (tb_cflags(s->base.tb) & (CF_PCREL | CF_USE_ICOUNT)) == CF_PCREL &&
           s->cs_base == 0 && CODE32(s);
#endif
}

static void gen_update_eip_next(DisasContext *s)
"""),
("""    if (tb_cflags(s->base.tb) & CF_PCREL) {
        tcg_gen_addi_tl(cpu_eip, cpu_eip, new_pc - s->pc_save);
""","""#ifndef CONFIG_USER_ONLY
    if (use_goto_tb && gen_eip_page_only(s) &&
        translator_use_goto_tb(&s->base, new_pc) &&
        !(tb_cflags(s->base.tb) & CF_NOIRQ)) {
        bool page_only = s->eip_page_only;

        /*
         * The next block is in the same page and does not need cpu_eip.
         * Only when it is not linked yet, the main loop has to know.
         */
        if (new_pc <= s->base.pc_next) {
            /* This can be a loop: look for exit requests. */
            TCGLabel *l = gen_new_label();
            TCGv_i32 count = tcg_temp_new_i32();

            tcg_gen_ld_i32(count, tcg_env,
                           offsetof(ArchCPU, parent_obj.neg.icount_decr.u32) -
                           offsetof(ArchCPU, env));
            tcg_gen_brcondi_i32(TCG_COND_LT, count, 0, l);
            tcg_gen_goto_tb(tb_num);
            gen_set_label(l);
        } else {
            tcg_gen_goto_tb(tb_num);
        }
        gen_pcrel_tl(s, cpu_eip, new_pc);
        s->eip_page_only = page_only;
        tcg_gen_exit_tb(s->base.tb, tb_num);
        s->base.is_jmp = DISAS_NORETURN;
        return;
    }
#endif

    if (tb_cflags(s->base.tb) & CF_PCREL) {
        gen_pcrel_tl(s, cpu_eip, new_pc);
"""),
])
