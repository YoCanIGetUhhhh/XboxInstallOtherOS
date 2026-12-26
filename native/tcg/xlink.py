#!/usr/bin/env python3
"""xlink.py <qemu-src> (after ras.py): direct jumps to other guest pages are linked directly.

QEMU only links jumps within one guest page, since another page can be mapped to something else.  Here each physical
page with code has a number.  For each address space there is a table with the address where such a page has been seen
since the last flush.  A jump that is linked to blocks of one physical page compares its target address with this entry
before it is followed, so all the jumps to a page share the check.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("xlink.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("xlink: %s OK" % path)


sub("accel/tcg/tb-jmp-cache.h", [
("""typedef struct CPUJumpCache {
""", """/*
 * Links: direct jumps to other pages.  Each physical page with code has a
 * number.  If link_page[number] of a jump cache is an address in the page
 * (with all lower bits set), this address is mapped to the page, and jumps to
 * its blocks can be followed.  link_map finds the entry for an address.
 */
#define TB_LINK_PAGES       65536
#define TB_LINK_MAP_BITS    12
#define TB_LINK_LOW         ((1 << TB_JC_PAGE_SHIFT) - 1)

typedef struct CPUJumpCache {
"""),
("""    unsigned next_way;
} CPUJumpCache;
""", """    unsigned next_way;
    uint64_t *link_page;
    /* groups of link_map with entries */
    uint64_t link_used;
    struct {
        vaddr page;
        uint32_t id;
    } link_map[1 << TB_LINK_MAP_BITS];
} CPUJumpCache;
"""),
("""void tb_ras_init(CPUState *cpu);
""", """void tb_ras_init(CPUState *cpu);

/* The number of a page with code, or 0 if there are none left */
uint32_t tb_link_page_id(tb_page_addr_t addr);
uint32_t tb_link_new(void);
void tb_link_reset_all(void);
/* @pc is mapped to page @id. */
void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc);
"""),
])
sub("include/hw/core/cpu.h", [("""    struct CPUJumpCache *tb_jmp_cache[32];
""", """    struct CPUJumpCache *tb_jmp_cache[32];
    uint64_t *tb_link_page[32];     /* CPUJumpCache.link_page of each */
""")])
sub("accel/tcg/tb-jmp-cache.c", [
("""#include "qemu/osdep.h"
""", """#include "qemu/osdep.h"
#include "qemu/memalign.h"
"""),
("""static CPUJumpCache *tb_jc_new(void)
{
""", """static uint64_t tb_link_none[TB_LINK_PAGES];
static uint32_t tb_link_last;

uint32_t tb_link_new(void)
{
    if (qatomic_read(&tb_link_last) < TB_LINK_PAGES - 1) {
        uint32_t id = qatomic_inc_fetch(&tb_link_last);

        if (id < TB_LINK_PAGES) {
            return id;
        }
    }
    return 0;
}

/* With all blocks removed and all jump caches cleared */
void tb_link_reset_all(void)
{
    tb_link_last = 0;
}

static inline uint32_t tb_link_map_hash(vaddr page)
{
    return ((uint32_t)(page >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
           >> (32 - TB_LINK_MAP_BITS);
}

/* Forget an entry of link_map. */
static void tb_link_drop(CPUJumpCache *jc, uint32_t m)
{
    uint32_t id = jc->link_map[m].id;

    if (id) {
        if (jc->link_page[id] == (jc->link_map[m].page | TB_LINK_LOW)) {
            jc->link_page[id] = 0;
        }
        jc->link_map[m].id = 0;
    }
}

void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc)
{
    CPUJumpCache *jc = cpu->tb_jmp_cache[slot];
    uint32_t m = tb_link_map_hash(pc);

    if (unlikely(jc->link_page == tb_link_none)) {
        size_t size = TB_LINK_PAGES * sizeof(uint64_t);

        if (jc == tb_jc_none) {
            return;
        }
        /* Most of it is never used, and should not take memory. */
        jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
        if (!jc->link_page) {
            jc->link_page = g_malloc0(size);
        }
        cpu->tb_link_page[slot] = jc->link_page;
    }
    /* Each entry of link_page that is in use must be found again. */
    tb_link_drop(jc, m);
    jc->link_map[m].page = pc & TARGET_PAGE_MASK;
    jc->link_map[m].id = id;
    jc->link_used |= 1ull << (m >> (TB_LINK_MAP_BITS - 6));
    jc->link_page[id] = pc | TB_LINK_LOW;
}

static void tb_jc_clear_links(CPUJumpCache *jc)
{
    for (uint64_t u = jc->link_used; u; u &= u - 1) {
        uint32_t m = ctz64(u) << (TB_LINK_MAP_BITS - 6);

        for (int i = 0; i < 1 << (TB_LINK_MAP_BITS - 6); i++) {
            tb_link_drop(jc, m + i);
        }
    }
    jc->link_used = 0;
}

static CPUJumpCache *tb_jc_new(void)
{
"""),
("""    jc->next_way = 0;
    return jc;
""", """    jc->next_way = 0;
    jc->link_page = tb_link_none;
    jc->link_used = 0;
    memset(jc->link_map, 0, sizeof(jc->link_map));
    return jc;
"""),
("""        cpu->tb_jmp_cache[i] = tb_jc_none;
""", """        cpu->tb_jmp_cache[i] = tb_jc_none;
        cpu->tb_link_page[i] = tb_link_none;
"""),
("""void tb_jc_clear(CPUJumpCache *jc)
{
    int n = 0;

""", """void tb_jc_clear(CPUJumpCache *jc)
{
    int n = 0;

    tb_jc_clear_links(jc);
"""),
("""    if (likely(!tb_jc_filter_test(jc, page))) {
        return;
    }
""", """    if (likely(!tb_jc_filter_test(jc, page))) {
        return;
    }
    {
        uint32_t m = tb_link_map_hash(page);

        if (jc->link_map[m].page == page) {
            tb_link_drop(jc, m);
        }
    }
"""),
])
sub("accel/tcg/cputlb.c", [
("""    cpu->tb_jmp_cache[slot] = jc;
""", """    cpu->tb_jmp_cache[slot] = jc;
    cpu->tb_link_page[slot] = jc->link_page;
"""),
("""            cpu->tb_jmp_cache[i] = next->jc[i] ? next->jc[i] : tb_jc_none;
""", """            cpu->tb_jmp_cache[i] = next->jc[i] ? next->jc[i] : tb_jc_none;
            cpu->tb_link_page[i] = cpu->tb_jmp_cache[i]->link_page;
"""),
])

sub("accel/tcg/tb-maint.c", [("""    qht_reset_size(&tb_ctx.htable, CODE_GEN_HTABLE_SIZE);
    tb_remove_all();
""", """    qht_reset_size(&tb_ctx.htable, CODE_GEN_HTABLE_SIZE);
    tb_remove_all();
    tb_link_reset_all();
"""),
("""struct PageDesc {
    QemuSpin lock;
""", """struct PageDesc {
    QemuSpin lock;
    uint32_t link_id;           /* see tb_link_page_id() */
"""),
("""            pd[i].first_tb = (uintptr_t)NULL;
""", """            pd[i].first_tb = (uintptr_t)NULL;
            pd[i].link_id = 0;
"""),
("""static inline PageDesc *page_find(tb_page_addr_t index)
""", """uint32_t tb_link_page_id(tb_page_addr_t addr)
{
    PageDesc *pd = page_find_alloc(addr >> TARGET_PAGE_BITS, true);
    uint32_t id = qatomic_read(&pd->link_id);

    if (!id) {
        uint32_t n = tb_link_new();

        id = n ? qatomic_cmpxchg(&pd->link_id, 0, n) : 0;
        id = id ? id : n;
    }
    return id;
}

static inline PageDesc *page_find(tb_page_addr_t index)
""")])

sub("accel/tcg/cpu-exec.c", [("""/* Return the current PC from CPU, which may be cached in TB. */
static vaddr log_pc(""", """static inline void tb_add_jump(TranslationBlock *tb, int n,
                               TranslationBlock *tb_next);

/*
 * A direct jump to another page (exit @last_n & TB_EXIT_MASK of the block) is
 * not linked, or it is not known whether the target page is still the same in
 * this address space.  Return where to go now.
 */
const void *tb_link_miss(CPUArchState *env, uintptr_t last_n)
{
    CPUState *cpu = env_cpu(env);
    TranslationBlock *last =
        tcg_splitwx_to_rw((const void *)(last_n & ~(uintptr_t)TB_EXIT_MASK));
    TranslationBlock *tb;
    int n = last_n & TB_EXIT_MASK;
    vaddr pc;
    uint64_t cs_base;
    uint32_t flags, cflags;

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
    tb = tb_lookup(cpu, pc, cs_base, flags, cflags);
    if (tb == NULL) {
        return tcg_code_gen_epilogue;
    }

    if (likely(tb_page_addr1(tb) == -1 && cs_base == 0 &&
               cflags == cpu->tcg_cflags &&
               QTAILQ_EMPTY(&cpu->breakpoints) &&
               !qemu_loglevel_mask(CPU_LOG_TB_CPU | CPU_LOG_EXEC))) {
        uint32_t id = tb_link_page_id(tb_page_addr0(tb));
        int slot = tb_jc_find(flags);

        /*
         * The jump compares its target with the entry of one page, forever,
         * since another vCPU can be between the comparison and the jump.
         */
        if (id && slot >= 0) {
            int32_t *disp = (int32_t *)(last->tc.ptr - tcg_splitwx_diff +
                                        last->jmp_insn_offset[n] -
                                        TB_LINK_DISP);
            int32_t ofs = id * sizeof(uint64_t);
            int32_t old = qatomic_read(disp);

            if (!old) {
                old = qatomic_cmpxchg(disp, 0, ofs);
            }
            if (!old || old == ofs) {
                if (!qatomic_read(&last->jmp_dest[n])) {
                    tb_add_jump(last, n, tb);
                }
                tb_link_set_valid(cpu, slot, id, pc);
            }
        }
    }
    return tb->tc.ptr;
}

/* Return the current PC from CPU, which may be cached in TB. */
static vaddr log_pc(""")])

sub("include/tcg/tcg.h", [("""/* Where a guest return continues if its address has been forgotten */
""", """const void *tb_link_miss(CPUArchState *env, uintptr_t last_n);
/* From the displacement of the comparison to the one of the jump */
#define TB_LINK_DISP 12
/* Where a guest return continues if its address has been forgotten */
""")])
sub("include/tcg/tcg-opc.h", [("DEF(goto_pc, 0, 1, 2, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)", "DEF(goto_pc, 0, 1, 2, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)\nDEF(goto_page, 0, 0, 5, TCG_OPF_BB_EXIT | TCG_OPF_BB_END | TCG_OPF_NOT_PRESENT)")])
sub("include/tcg/tcg-op-common.h", [("""/* The same for a return; @slot is the one of tb_jc_slot(). */
""", """/*
 * tcg_gen_goto_page() - a direct jump to another page
 * @how: 0 or 1: the exit of the block; 2: 64-bit addresses; 4: a jump back
 * @link_ofs: tb_link_page[] for these flags, in env
 * @pc_ofs: where the page is kept in env; its lower bits do not matter
 * @delta: the distance of the pages
 * @ofs: the position in the page
 */
void tcg_gen_goto_page(int how, intptr_t link_ofs, intptr_t pc_ofs,
                       int32_t delta, int ofs);
/* The same for a return; @slot is the one of tb_jc_slot(). */
""")])
sub("tcg/tcg-op.c", [("""void tcg_gen_return_to_pc(TCGv_i64 pc, intptr_t jc_ofs, int slot)
{
""", """void tcg_gen_goto_page(int how, intptr_t link_ofs, intptr_t pc_ofs,
                       int32_t delta, int ofs)
{
    plugin_gen_disable_mem_helpers();
#ifdef CONFIG_DEBUG_TCG
    tcg_debug_assert((tcg_ctx->goto_tb_issue_mask & (1 << (how & 1))) == 0);
    tcg_ctx->goto_tb_issue_mask |= 1 << (how & 1);
#endif
    tcg_gen_op5(INDEX_op_goto_page, 0, how, link_ofs, pc_ofs,
                (TCGArg)(tcg_target_long)delta, ofs);
}

void tcg_gen_return_to_pc(TCGv_i64 pc, intptr_t jc_ofs, int slot)
{
""")])
sub("tcg/tcg.c", [
("""    case INDEX_op_goto_ptr:
    case INDEX_op_goto_pc:
    case INDEX_op_qemu_ld_i32:
""", """    case INDEX_op_goto_ptr:
    case INDEX_op_goto_pc:
    case INDEX_op_goto_page:
    case INDEX_op_qemu_ld_i32:
"""),
("""        case INDEX_op_goto_ptr:
    case INDEX_op_goto_pc:
            /* Unconditional branches; everything following is dead.  */
""", """        case INDEX_op_goto_ptr:
        case INDEX_op_goto_pc:
        case INDEX_op_goto_page:
            /* Unconditional branches; everything following is dead.  */
"""),
])
sub("tcg/optimize.c", [("""        case INDEX_op_goto_ptr:
        case INDEX_op_goto_pc:
""", """        case INDEX_op_goto_ptr:
        case INDEX_op_goto_pc:
        case INDEX_op_goto_page:
""")])

sub("tcg/i386/tcg-target.c.inc", [
("""static const tcg_insn_unit *tcg_ras_miss;
""", """static const tcg_insn_unit *tcg_ras_miss;
static const tcg_insn_unit *tcg_link_miss;
"""),
("""void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
""", """static void tcg_out_goto_page(TCGContext *s, const TCGArg *args)
{
    uintptr_t tb = (uintptr_t)tcg_splitwx_to_rx((void *)s->gen_tb);
    int n = args[0] & 1, rexw = args[0] & 2 ? P_REXW : 0;
    intptr_t link_ofs = args[1], pc_ofs = args[2], delta = args[3];
    int ofs = args[4];
    TCGReg pc = TCG_REG_ECX, t = TCG_REG_EAX;
    tcg_insn_unit *exit = NULL, *miss;
    int gap;

    if (args[0] & 4) {
        /* This can be part of a loop: see gen_tb_start() */
        tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0,
                             NEG_OFS(icount_decr.u32));
        tcg_out8(s, 0);
        tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
        exit = s->code_ptr;
        s->code_ptr += 4;
    }

    tcg_out_ld(s, TCG_TYPE_I64, pc, TCG_AREG0, pc_ofs);
    tgen_arithi(s, ARITH_ADD + rexw, pc, delta, 0);
    tgen_arithi(s, ARITH_OR + rexw, pc, TB_LINK_LOW, 0);
    tcg_out_st(s, TCG_TYPE_I64, pc, TCG_AREG0, pc_ofs);
    tcg_out_ld(s, TCG_TYPE_PTR, t, TCG_AREG0, link_ofs);
    /*
     * tb_link_miss() writes the displacement (once): it must be aligned.
     * Entry 0 is never valid.
     */
    gap = -((uintptr_t)s->code_ptr + 3) & 3;
    if (gap) {
        tcg_out_nopn(s, gap);
    }
    tcg_out_opc(s, OPC_CMP_GvEv + P_REXW, pc, 0, t);
    tcg_out8(s, 0x80 | LOWREGMASK(pc) << 3 | LOWREGMASK(t));
    tcg_debug_assert(((uintptr_t)s->code_ptr & 3) == 0);
    tcg_out32(s, 0);
    tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
    miss = s->code_ptr;
    s->code_ptr += 4;
    /* A prefix without a meaning, instead of a NOP */
    tcg_out8(s, 0x2e);
    tcg_out_goto_tb(s, n);
    tcg_debug_assert(s->gen_tb->jmp_insn_offset[n] ==
                     tcg_ptr_byte_diff(miss - 6, s->code_buf) + TB_LINK_DISP);

    /*
     * This is the cold section, and here is where the jump goes if it is not
     * linked.
     */
    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_ADD, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, ofs - TB_LINK_LOW);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_EDX, tb | n);
    tcg_out_jmp(s, tcg_link_miss);

    if (exit) {
        tcg_patch32(exit, s->code_ptr - exit - 4);
        tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_ADD, TCG_AREG0,
                             pc_ofs);
        tcg_out32(s, delta);
        tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_AND, TCG_AREG0,
                             pc_ofs);
        tcg_out32(s, -(1 << TB_JC_PAGE_SHIFT));
        tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_OR, TCG_AREG0,
                             pc_ofs);
        tcg_out32(s, ofs);
        tcg_out_jmp(s, tcg_code_gen_epilogue);
    }
    tcg_out_section(s, false);
}

void tb_target_set_jmp_target(const TranslationBlock *tb, int n,
"""),
("""    case INDEX_op_x86_ras_push:
        tcg_out_ras_push(s, a0, a1);
        break;
""", """    case INDEX_op_x86_ras_push:
        tcg_out_ras_push(s, a0, a1);
        break;
    case INDEX_op_goto_page:
        tcg_out_goto_page(s, args);
        break;
"""),
("""    tcg_out_ras_stubs(s);
    tcg_out_ldst_thunks(s);
}""", """    tcg_out_ras_stubs(s);

    /* RDX is the parameter of tb_link_miss(). */
    tcg_link_miss = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[1], TCG_REG_EDX);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_call_begin(s);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)tb_link_miss);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);

    tcg_out_ldst_thunks(s);
}"""),
])

sub("target/i386/tcg/translate.c", [
("""    if (tb_cflags(s->base.tb) & CF_PCREL) {
        gen_pcrel_tl(s, cpu_eip, new_pc);
        /*
         * If we can prove the branch does not leave the page and we have
""", """#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    /* To another page: this needs a check, see tb_link_miss(). */
    if (use_goto_tb && gen_eip_page_only(s) &&
        !translator_is_same_page(&s->base, new_pc)) {
        int64_t delta = (new_pc & TARGET_PAGE_MASK) -
                        (s->pc_save & TARGET_PAGE_MASK);
        int slot = gen_goto_eip_slot(s);

        if (slot >= 0 && delta == (int32_t)delta) {
            bool back = CODE64(s) ? delta < 0
                                  : (uint32_t)new_pc < (uint32_t)s->pc_save;

            tcg_gen_goto_page(tb_num | CODE64(s) << 1 | back << 2,
                              (intptr_t)offsetof(X86CPU,
                                                 parent_obj.tb_link_page[slot]) -
                              (intptr_t)offsetof(X86CPU, env),
                              offsetof(CPUX86State, eip), delta,
                              new_pc & ~TARGET_PAGE_MASK);
            s->base.is_jmp = DISAS_NORETURN;
            return;
        }
    }
#endif

    if (tb_cflags(s->base.tb) & CF_PCREL) {
        gen_pcrel_tl(s, cpu_eip, new_pc);
        /*
         * If we can prove the branch does not leave the page and we have
"""),
])
