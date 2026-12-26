#!/usr/bin/env python3
"""loop.py <qemu-src> (after xlink.py): generated code returns to the main loop less often.

  - Blocks whose code continues in another page check the mapping of that page themselves, like xlink.py.  Then other
    blocks can jump to them directly; QEMU goes through its main loop each time.
  - STI + NOP (all current Linux kernels) looks for interrupts in the block instead of leaving it twice.
  - STAC and CLAC (each access of the kernel to user memory) are linked to the next block.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("loop.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("loop: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# Blocks in two pages
# ---------------------------------------------------------------------------------------------------------------------
sub("include/exec/translation-block.h", [("""    /* vCPUs which have it in a jump cache, see tb_jc_invalidate() */
    uint32_t jc_cpus;
""", """    /* vCPUs which have it in a jump cache, see tb_jc_invalidate() */
    uint32_t jc_cpus;

    /*
     * If the code is in two pages and the block starts with a check of the
     * second one: the position after this check, see tb_link_miss()
     */
    uint32_t page2_skip;
""")])
sub("tcg/tcg.c", [("""    tb->jmp_insn_offset[1] = TB_JMP_OFFSET_INVALID;
""", """    tb->jmp_insn_offset[1] = TB_JMP_OFFSET_INVALID;
    tb->page2_skip = 0;
""")])
sub("tcg/i386/tcg-target-opc.h.inc", [("""/* base + (index << constant) */
""", """/* See tcg_gen_page2_check() */
DEF(x86_page2_check, 0, 0, 5, TCG_OPF_SIDE_EFFECTS | TCG_OPF_NOT_PRESENT)
/* base + (index << constant) */
""")])
sub("include/tcg/tcg-op-common.h", [("""/* ret = base + (index << shift), for x86 hosts */
""", """/*
 * At the end of a block with code in two pages: insert a check of the second
 * page, number @id of tb_link_page_id(), at the start.  The other parameters
 * are those of tcg_gen_goto_page(); @ofs is the position of the start.
 */
void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
                         bool is64, int ofs);
/* ret = base + (index << shift), for x86 hosts */
""")])
sub("tcg/tcg-op.c", [("""void tcg_gen_x86_lea(TCGv_i64 ret, TCGv_i64 base, TCGv_i64 index, int shift)
{
""", """void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
                         bool is64, int ofs)
{
    TCGOp *op = tcg_op_insert_before(tcg_ctx, QTAILQ_FIRST(&tcg_ctx->ops),
                                     INDEX_op_x86_page2_check, 5);

    op->args[0] = id;
    op->args[1] = link_ofs;
    op->args[2] = pc_ofs;
    op->args[3] = is64;
    op->args[4] = ofs;
}

void tcg_gen_x86_lea(TCGv_i64 ret, TCGv_i64 base, TCGv_i64 index, int shift)
{
""")])
sub("tcg/i386/tcg-target.c.inc", [
("""void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
""", """/* This is always the first operation: only guest registers are in use. */
static void tcg_out_page2_check(TCGContext *s, const TCGArg *args)
{
    uintptr_t tb = (uintptr_t)tcg_splitwx_to_rx((void *)s->gen_tb);
    uint32_t id = args[0];
    intptr_t link_ofs = args[1], pc_ofs = args[2];
    int rexw = args[3] ? P_REXW : 0;
    TCGReg pc = TCG_REG_ECX, t = TCG_REG_EAX;
    tcg_insn_unit *miss;

    tcg_debug_assert(s->code_ptr == s->code_buf);
    tcg_out_ld(s, TCG_TYPE_I64, pc, TCG_AREG0, pc_ofs);
    tgen_arithi(s, ARITH_OR + rexw, pc, TB_LINK_LOW, 0);
    tgen_arithi(s, ARITH_ADD + rexw, pc, TB_LINK_LOW + 1, 0);
    tcg_out_ld(s, TCG_TYPE_PTR, t, TCG_AREG0, link_ofs);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, pc, t,
                         id * sizeof(uint64_t));
    tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
    miss = s->code_ptr;
    s->code_ptr += 4;
    s->gen_tb->page2_skip = tcg_current_code_size(s);

    tcg_out_section(s, true);
    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_AND, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, -(1 << TB_JC_PAGE_SHIFT));
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_OR, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, args[4]);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_EDX, tb | 2);
    tcg_out_jmp(s, tcg_link_miss);
    tcg_out_section(s, false);
}

void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
"""),
("""    case INDEX_op_goto_page:
        tcg_out_goto_page(s, args);
        break;
""", """    case INDEX_op_goto_page:
        tcg_out_goto_page(s, args);
        break;
    case INDEX_op_x86_page2_check:
        tcg_out_page2_check(s, args);
        break;
"""),
])
sub("accel/tcg/cpu-exec.c", [
("""/*
 * A direct jump to another page (exit @last_n & TB_EXIT_MASK of the block) is
 * not linked, or it is not known whether the target page is still the same in
 * this address space.  Return where to go now.
 */
""", """/*
 * A direct jump to another page (exit @last_n & TB_EXIT_MASK of the block) is
 * not linked, or it is not known whether the target page is still the same in
 * this address space.  Return where to go now.
 *
 * "Exit" 2: the block is about to start, and the same is to be found out about
 * the second page with its code.
 */
"""),
("""    cflags = curr_cflags(cpu);

    if (check_for_breakpoints(cpu, pc, &cflags)) {
        cpu_loop_exit(cpu);
    }
    tb = tb_lookup(cpu, pc, cs_base, flags, cflags);
""", """    cflags = curr_cflags(cpu);

    if (n == 2) {
        if (check_for_breakpoints(cpu, pc, &cflags)) {
            cpu_loop_exit(cpu);
        }
        /* This looks at both pages. */
        tb = tb_lookup(cpu, pc, cs_base, flags, cflags);
        if (tb == NULL) {
            return tcg_code_gen_epilogue;
        }
        if (likely(tb == last && cflags == cpu->tcg_cflags &&
                   QTAILQ_EMPTY(&cpu->breakpoints))) {
            uint32_t id = tb_link_page_id(tb_page_addr1(tb));
            int slot = tb_jc_find(flags);

            if (id && slot >= 0) {
                tb_link_set_valid(cpu, slot, id,
                                  (pc & TARGET_PAGE_MASK) + TARGET_PAGE_SIZE);
            }
        }
        return tb->tc.ptr + tb->page2_skip;
    }

    if (check_for_breakpoints(cpu, pc, &cflags)) {
        cpu_loop_exit(cpu);
    }
    tb = tb_lookup(cpu, pc, cs_base, flags, cflags);
"""),
("""    if (likely(tb_page_addr1(tb) == -1 && cs_base == 0 &&
""", """    if (likely((tb_page_addr1(tb) == -1 || tb->page2_skip) && cs_base == 0 &&
"""),
("""            if (tb_page_addr1(tb) != -1) {
                last_tb = NULL;
            }
""", """            if (tb_page_addr1(tb) != -1 && !tb->page2_skip) {
                last_tb = NULL;
            }
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# x86 instructions
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/tcg/translate.c", [
("""    bool is_ret;           /* the jump at the end is a near return */
""", """    bool is_ret;           /* the jump at the end is a near return */
    uint8_t sti_nop;       /* 1: after STI, 2: after the NOP behind it */
"""),
("""    dc->is_ret = false;
""", """    dc->is_ret = false;
    dc->sti_nop = 0;
"""),
("""            gen_reset_eflags(s, AC_MASK);
            s->base.is_jmp = DISAS_EOB_NEXT;
            break;
""", """            gen_reset_eflags(s, AC_MASK);
            gen_eob_ac(s);
            break;
"""),
("""            gen_set_eflags(s, AC_MASK);
            s->base.is_jmp = DISAS_EOB_NEXT;
            break;
""", """            gen_set_eflags(s, AC_MASK);
            gen_eob_ac(s);
            break;
"""),
("""static void i386_tr_translate_insn(DisasContextBase *dcbase, CPUState *cpu)
{
""", """/* In the middle of a block: leave it if there is an interrupt. */
static void gen_check_interrupt(DisasContext *s)
{
    TCGLabel *l = gen_new_label();
    TCGv_i32 t = tcg_temp_new_i32();
    target_ulong pc_save = s->pc_save;
    bool page_only = s->eip_page_only;

    gen_update_cc_op(s);
    tcg_gen_ld_i32(t, tcg_env,
                   (intptr_t)offsetof(X86CPU, parent_obj.interrupt_request) -
                   (intptr_t)offsetof(X86CPU, env));
    tcg_gen_brcondi_i32(TCG_COND_EQ, t, 0, l);
    gen_update_eip_cur(s);
    tcg_gen_exit_tb(NULL, 0);
    gen_set_label(l);
    s->pc_save = pc_save;
    s->eip_page_only = page_only;
}

static void i386_tr_translate_insn(DisasContextBase *dcbase, CPUState *cpu)
{
"""),
("""        } else if (!translator_is_same_page(&dc->base, dc->base.pc_next)) {
            dc->base.is_jmp = DISAS_TOO_MANY;
        }
    }
}
""", """        } else {
            if (dc->sti_nop && dc->sti_nop++ == 2) {
                dc->sti_nop = 0;
                gen_check_interrupt(dc);
            }
            if (!translator_is_same_page(&dc->base, dc->base.pc_next)) {
                dc->base.is_jmp = DISAS_TOO_MANY;
            }
        }
    }
}
"""),
("""    DisasContext *dc = container_of(dcbase, DisasContext, base);

    switch (dc->base.is_jmp) {
    case DISAS_NORETURN:
""", """    DisasContext *dc = container_of(dcbase, DisasContext, base);

    if (dc->sti_nop && dc->base.is_jmp == DISAS_TOO_MANY) {
        /* The NOP does not fit into the block. */
        dc->base.is_jmp = DISAS_EOB_NEXT;
    }
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    if (tb_page_addr1(dc->base.tb) != -1 && gen_eip_page_only(dc) &&
        dc->jmp_opt) {
        int slot = gen_goto_eip_slot(dc);
        uint32_t id = slot >= 0 ?
                      tb_link_page_id(tb_page_addr1(dc->base.tb)) : 0;

        if (id) {
            tcg_gen_page2_check(id,
                                (intptr_t)offsetof(X86CPU,
                                                   parent_obj.tb_link_page[slot]) -
                                (intptr_t)offsetof(X86CPU, env),
                                offsetof(CPUX86State, eip), CODE64(dc),
                                dc->base.pc_first & ~TARGET_PAGE_MASK);
        }
    }
#endif

    switch (dc->base.is_jmp) {
    case DISAS_NORETURN:
"""),
])
s = open(ROOT + "target/i386/tcg/translate.c").read()
a = """static void gen_goto_eip(DisasContext *s)
{
"""
if s.count(a) != 1:
    sys.exit("loop.py: gen_goto_eip not found")
s = s.replace(a, """/*
 * After STAC and CLAC.  The next block has other flags, but always the same
 * ones, so it can be linked.  It is not possible to look it up in the jump
 * cache for this block.
 */
static void gen_eob_ac(DisasContext *s)
{
    if (!(s->flags & (HF_TF_MASK | HF_RF_MASK | HF_INHIBIT_IRQ_MASK)) &&
        s->jmp_opt && translator_is_same_page(&s->base, s->pc)) {
        s->base.is_jmp = DISAS_TOO_MANY;
    } else {
        s->base.is_jmp = DISAS_EOB_NEXT;
    }
}

""" + a)
open(ROOT + "target/i386/tcg/translate.c", "w").write(s)
sub("target/i386/tcg/emit.c.inc", [("""static void gen_STI(DisasContext *s, X86DecodedInsn *decode)
{
    gen_set_eflags(s, IF_MASK);
    s->base.is_jmp = DISAS_EOB_INHIBIT_IRQ;
}
""", """static void gen_STI(DisasContext *s, X86DecodedInsn *decode)
{
    gen_set_eflags(s, IF_MASK);
    if (!(s->flags & (HF_TF_MASK | HF_RF_MASK | HF_INHIBIT_IRQ_MASK)) &&
        s->jmp_opt && nop_at(s, s->pc)) {
        /* Take interrupts after the next instruction, which does nothing. */
        s->sti_nop = 1;
        return;
    }
    s->base.is_jmp = DISAS_EOB_INHIBIT_IRQ;
}
""")])
s = open(ROOT + "target/i386/tcg/flags-ahead.c.inc").read()
s += """
/* Is there a complete NOP at this address, in the same page? */
static bool nop_at(DisasContext *s, target_ulong pc)
{
#ifdef CONFIG_USER_ONLY
    return false;
#else
    int avail, effect, len;
    int64_t jump;
    const uint8_t *p;

    if (!CODE32(s) || !PE(s) || VM86(s) ||
        !translator_is_same_page(&s->base, pc)) {
        return false;
    }
    p = fa_code(s, pc, &avail);
    if (!p) {
        return false;
    }
    len = fa_insn(p, avail, CODE64(s), &effect, &jump);
    if (len <= 0 || len >= avail) {
        return false;
    }
    while (*p == 0x66) {
        p++;
    }
    return p[0] == 0x90 || (p[0] == 0x0f && p[1] == 0x1f);
#endif
}
"""
open(ROOT + "target/i386/tcg/flags-ahead.c.inc", "w").write(s)
