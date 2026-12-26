#!/usr/bin/env python3
"""Step 2 (after pcid.py): block lookup inside the generated code, two-level jump caches per address space."""
import sys,re
T=sys.argv[1]
def R(p,pairs):
    p=T+"/"+p; s=open(p).read()
    for a,b in pairs:
        assert s.count(a)==1,(p,s.count(a),a[:120]); s=s.replace(a,b)
    open(p,"w").write(s)

open(T+"/accel/tcg/tb-jmp-cache.h","w").write(r'''/*
 * The per-CPU TranslationBlock jump caches.
 *
 *  Copyright (c) 2003 Fabrice Bellard
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef ACCEL_TCG_TB_JMP_CACHE_H
#define ACCEL_TCG_TB_JMP_CACHE_H

#include "qemu/cacheinfo.h"
#include "exec/translation-block.h"
#include "hw/core/cpu.h"
#include "tcg/tcg.h"

/*
 * There is one jump cache for each value of tb->flags ("slot") that is in
 * use, so that generated code only has to compare the pc.  Slots with one of
 * the flags in tb_jc_private_flags belong to the current guest address space,
 * the others stay when the guest switches (see tlb_switch_context()).
 *
 * Only blocks with a cs_base of zero and without any special cflags are in
 * there.  An entry that is not in use has a code pointer that returns to the
 * main loop, therefore generated code never has to check for it.
 *
 * Generated code looks at @l1; everything in @l1 is also in @l2.  Only the
 * vCPU itself adds entries.  Other threads may replace the code pointer when
 * a block is invalidated, see tb_jc_invalidate().
 */
#define TB_JC_SLOTS      32
#define TB_JC_L1_BITS    12
#define TB_JC_L2_BITS    13     /* sets with two ways */
#define TB_JC_PAGE_BITS  7      /* sets that take the blocks of one page */
#define TB_JC_GROUPS     (1 << (TB_JC_L2_BITS - TB_JC_PAGE_BITS))
#define TB_JC_FILTER_BITS 16
#define TB_JC_HASH_MUL   0x9E3779B1u
#define TB_JC_ENTRY_BITS 4

typedef struct TBJumpEntry {
    vaddr pc;
    const void *code;
} TBJumpEntry;

QEMU_BUILD_BUG_ON(sizeof(TBJumpEntry) != 1 << TB_JC_ENTRY_BITS);

typedef struct CPUJumpCache {
    TBJumpEntry l1[1 << TB_JC_L1_BITS];
    TBJumpEntry l2[1 << TB_JC_L2_BITS][2];
    /* pages which may have entries */
    uint64_t pages[1 << (TB_JC_FILTER_BITS - 6)];
    /* groups of l2 with entries, one bit for each */
    uint64_t used[DIV_ROUND_UP(TB_JC_GROUPS, 64)];
    unsigned next_way;
} CPUJumpCache;

extern uint32_t tb_jc_private_flags;
extern uint32_t tb_jc_flags[TB_JC_SLOTS];
/* slots which belong to the current address space */
extern uint32_t tb_jc_private_slots;
extern CPUJumpCache *tb_jc_none;

#define TB_JC_NO_FLAGS   0xffffffffu

static inline uint32_t tb_jc_l1_hash(vaddr pc)
{
    return ((uint32_t)pc * TB_JC_HASH_MUL) >> (32 - TB_JC_L1_BITS);
}

/* Find the slot for blocks with these flags, or -1. */
static inline int tb_jc_find(uint32_t flags)
{
    uint32_t i = (flags * TB_JC_HASH_MUL) >> 27;

    for (int n = 0; n < TB_JC_SLOTS; n++) {
        uint32_t f = qatomic_read(&tb_jc_flags[i]);

        if (likely(f == flags)) {
            return i;
        }
        if (f == TB_JC_NO_FLAGS) {
            break;
        }
        i = (i + 1) % TB_JC_SLOTS;
    }
    return -1;
}

/* The same, and make a new one if necessary. */
int tb_jc_slot(uint32_t flags);

void tb_jc_init(CPUState *cpu);
TranslationBlock *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc);
void tb_jc_insert(CPUState *cpu, int slot, vaddr pc, TranslationBlock *tb);
void tb_jc_clear(CPUJumpCache *jc);
void tb_jc_clear_page(CPUJumpCache *jc, vaddr page);
void tb_jc_invalidate(TranslationBlock *tb);

/* cputlb.c: the jump cache of a vCPU for this slot and address space */
#define TB_JC_CONTEXTS   8
CPUJumpCache *tlb_context_jc(CPUState *cpu, int ctx, int slot);
void tlb_context_set_jc(CPUState *cpu, int slot, CPUJumpCache *jc);

static inline TranslationBlock *tb_jc_code_to_tb(const void *code)
{
    return (TranslationBlock *)(tcg_splitwx_to_rw(code) -
                                ROUND_UP(sizeof(TranslationBlock),
                                         qemu_icache_linesize));
}

#endif /* ACCEL_TCG_TB_JMP_CACHE_H */
''')

open(T+"/accel/tcg/tb-jmp-cache.c","w").write(r'''/*
 * The per-CPU TranslationBlock jump caches.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/atomic.h"
#include "qemu/cacheinfo.h"
#include "qemu/memalign.h"
#include "qemu/thread.h"
#include "exec/cpu-common.h"
#include "exec/cpu-defs.h"
#include "exec/exec-all.h"
#include "exec/target_page.h"
#include "exec/tb-flush.h"
#include "tcg/tcg.h"
#include "tb-jmp-cache.h"

static inline uint32_t tb_jc_l2_hash(vaddr pc)
{
    uint32_t page = ((uint32_t)(pc >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
                    >> (32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS);

    return (page << TB_JC_PAGE_BITS) |
           ((pc ^ (pc >> 5)) & ((1 << TB_JC_PAGE_BITS) - 1));
}

uint32_t tb_jc_private_flags;
uint32_t tb_jc_private_slots;
uint32_t tb_jc_flags[TB_JC_SLOTS] = { [0 ... TB_JC_SLOTS - 1] = TB_JC_NO_FLAGS };
CPUJumpCache *tb_jc_none;

#define TB_JC_MULTI  0x80000000u    /* in tb->jc_cpus: not only at tb->pc */

static uint32_t tb_jc_cpu_bit(CPUState *cpu)
{
    return 1u << MIN(cpu->cpu_index, 30);
}

int tb_jc_slot(uint32_t flags)
{
    static QemuSpin lock;
    int slot = tb_jc_find(flags);

    if (slot >= 0) {
        return slot;
    }

    qemu_spin_lock(&lock);
    slot = tb_jc_find(flags);
    if (slot < 0) {
        uint32_t i = (flags * TB_JC_HASH_MUL) >> 27;

        for (int n = 0; n < TB_JC_SLOTS; n++) {
            if (tb_jc_flags[i] == TB_JC_NO_FLAGS) {
                if (flags & tb_jc_private_flags) {
                    qatomic_or(&tb_jc_private_slots, 1u << i);
                }
                qatomic_store_release(&tb_jc_flags[i], flags);
                slot = i;
                break;
            }
            i = (i + 1) % TB_JC_SLOTS;
        }
    }
    qemu_spin_unlock(&lock);
    return slot;
}

static void tb_jc_fill_empty(TBJumpEntry *e, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        e[i].pc = -1;
        e[i].code = tcg_code_gen_epilogue;
    }
}

static CPUJumpCache *tb_jc_new(void)
{
    CPUJumpCache *jc = qemu_memalign(64, sizeof(*jc));

    tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
    tb_jc_fill_empty(jc->l2[0], ARRAY_SIZE(jc->l2) * 2);
    memset(jc->pages, 0, sizeof(jc->pages));
    memset(jc->used, 0, sizeof(jc->used));
    jc->next_way = 0;
    return jc;
}

void tb_jc_init(CPUState *cpu)
{
    if (!tb_jc_none) {
        /* Never written, takes the place of those not allocated yet. */
        tb_jc_none = tb_jc_new();
    }
    for (int i = 0; i < TB_JC_SLOTS; i++) {
        cpu->tb_jmp_cache[i] = tb_jc_none;
    }
}

static inline void tb_jc_filter_add(CPUJumpCache *jc, vaddr page)
{
    uint32_t h = ((uint32_t)(page >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
                 >> (32 - TB_JC_FILTER_BITS);

    jc->pages[h / 64] |= 1ull << (h % 64);
}

static inline bool tb_jc_filter_test(CPUJumpCache *jc, vaddr page)
{
    uint32_t h = ((uint32_t)(page >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
                 >> (32 - TB_JC_FILTER_BITS);

    return (jc->pages[h / 64] >> (h % 64)) & 1;
}

static inline void tb_jc_remove_l1(CPUJumpCache *jc, vaddr pc)
{
    TBJumpEntry *e = &jc->l1[tb_jc_l1_hash(pc)];

    if (qatomic_read(&e->pc) == pc) {
        qatomic_set(&e->code, tcg_code_gen_epilogue);
    }
}

TranslationBlock *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc)
{
    CPUJumpCache *jc = cpu->tb_jmp_cache[slot];
    TBJumpEntry *e1, *e2 = jc->l2[tb_jc_l2_hash(pc)];
    const void *code;

    if (e2->pc != pc && (++e2)->pc != pc) {
        return NULL;
    }
    code = qatomic_read(&e2->code);
    if (code == tcg_code_gen_epilogue) {
        return NULL;
    }

    e1 = &jc->l1[tb_jc_l1_hash(pc)];
    e1->pc = pc;
    qatomic_set(&e1->code, code);

    /* Pairs with tb_jc_invalidate(), which removes from l2 first. */
    smp_mb();
    if (unlikely(qatomic_read(&e2->code) != code)) {
        qatomic_set(&e1->code, tcg_code_gen_epilogue);
        return NULL;
    }
    return tb_jc_code_to_tb(code);
}

void tb_jc_insert(CPUState *cpu, int slot, vaddr pc, TranslationBlock *tb)
{
    CPUJumpCache *jc = cpu->tb_jmp_cache[slot];
    TBJumpEntry *e1, *e2;
    uint32_t bits, set;

    if (unlikely(jc == tb_jc_none)) {
        jc = tb_jc_new();
        tlb_context_set_jc(cpu, slot, jc);
    }

    /* Tell tb_jc_invalidate() where to look. */
    bits = tb_jc_cpu_bit(cpu) | (tb->pc != pc ? TB_JC_MULTI : 0);
    if (bits & ~qatomic_read(&tb->jc_cpus)) {
        qatomic_or(&tb->jc_cpus, bits);
    }

    set = tb_jc_l2_hash(pc);
    jc->used[set >> (TB_JC_PAGE_BITS + 6)] |=
        1ull << ((set >> TB_JC_PAGE_BITS) % 64);
    tb_jc_filter_add(jc, pc);
    if (tb_page_addr1(tb) != -1) {
        tb_jc_filter_add(jc, pc + TARGET_PAGE_SIZE);
    }

    e2 = jc->l2[set];
    if (e2[0].pc != pc) {
        if (e2[1].pc == pc || e2[1].code == tcg_code_gen_epilogue) {
            e2++;
        } else if (e2[0].code != tcg_code_gen_epilogue) {
            e2 += jc->next_way++ & 1;
        }
        if (e2->pc != pc) {
            /* Everything in l1 must also be in l2. */
            tb_jc_remove_l1(jc, e2->pc);
        }
    }
    e1 = &jc->l1[tb_jc_l1_hash(pc)];
    qatomic_set(&e2->pc, pc);
    qatomic_set(&e2->code, tb->tc.ptr);
    qatomic_set(&e1->pc, pc);
    qatomic_set(&e1->code, tb->tc.ptr);

    /* Pairs with tb_jc_invalidate(). */
    smp_mb();
    if (unlikely(tb_cflags(tb) & CF_INVALID)) {
        qatomic_set(&e2->code, tcg_code_gen_epilogue);
        qatomic_set(&e1->code, tcg_code_gen_epilogue);
    }
}

/* Called by the vCPU, or while it is not running. */
void tb_jc_clear(CPUJumpCache *jc)
{
    int n = 0;

    for (int i = 0; i < ARRAY_SIZE(jc->used); i++) {
        n += ctpop64(jc->used[i]);
    }
    if (n == 0) {
        return;
    }
    if (n > TB_JC_GROUPS / 4) {
        tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
        tb_jc_fill_empty(jc->l2[0], ARRAY_SIZE(jc->l2) * 2);
    } else {
        for (int i = 0; i < ARRAY_SIZE(jc->used); i++) {
            for (uint64_t used = jc->used[i]; used; used &= used - 1) {
                TBJumpEntry *e =
                    jc->l2[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS];

                for (int j = 0; j < 2 << TB_JC_PAGE_BITS; j++) {
                    if (e[j].pc != -1) {
                        TBJumpEntry *e1 = &jc->l1[tb_jc_l1_hash(e[j].pc)];

                        e1->pc = -1;
                        e1->code = tcg_code_gen_epilogue;
                        e[j].pc = -1;
                        e[j].code = tcg_code_gen_epilogue;
                    }
                }
            }
        }
    }
    memset(jc->pages, 0, sizeof(jc->pages));
    memset(jc->used, 0, sizeof(jc->used));
}

/* Remove the blocks with code from this page, also those that start before. */
void tb_jc_clear_page(CPUJumpCache *jc, vaddr page)
{
    if (likely(!tb_jc_filter_test(jc, page))) {
        return;
    }
    for (vaddr p = page - TARGET_PAGE_SIZE; ; p = page) {
        TBJumpEntry *e = jc->l2[tb_jc_l2_hash(p) & -(1 << TB_JC_PAGE_BITS)];

        for (int j = 0; j < 2 << TB_JC_PAGE_BITS; j++) {
            if (((e[j].pc ^ p) & TARGET_PAGE_MASK) == 0) {
                tb_jc_remove_l1(jc, e[j].pc);
                qatomic_set(&e[j].code, tcg_code_gen_epilogue);
            }
        }
        if (p == page) {
            break;
        }
    }
}

static void tb_jc_drop_work(CPUState *cpu, run_on_cpu_data data)
{
    qatomic_set(&cpu->tb_jc_drop_queued, false);
    smp_mb();
    tcg_flush_jmp_cache(cpu);
}

/*
 * Remove a block from all jump caches.  It must be marked CF_INVALID already.
 * Another vCPU can still be about to jump to it: that is the same as if it was
 * running the block already.
 */
void tb_jc_invalidate(TranslationBlock *tb)
{
    uint32_t cpus;
    CPUState *cpu;
    int slot;

    /* Pairs with tb_jc_insert(). */
    smp_mb();
    cpus = qatomic_read(&tb->jc_cpus);
    if (!cpus) {
        return;
    }
    slot = tb_jc_find(tb->flags);
    assert(slot >= 0);

    CPU_FOREACH(cpu) {
        if (!(cpus & tb_jc_cpu_bit(cpu))) {
            continue;
        }
        if (cpus & TB_JC_MULTI) {
            /*
             * It has been used at several addresses.  This is rare: forget
             * everything.  The other vCPU does so before it starts the
             * next block.
             */
            if (cpu == current_cpu) {
                tcg_flush_jmp_cache(cpu);
            } else if (!qatomic_xchg(&cpu->tb_jc_drop_queued, true)) {
                async_run_on_cpu(cpu, tb_jc_drop_work, RUN_ON_CPU_NULL);
            }
            continue;
        }
        for (int i = 0; i < TB_JC_CONTEXTS; i++) {
            CPUJumpCache *jc = tlb_context_jc(cpu, i, slot);

            if (jc) {
                TBJumpEntry *e = jc->l2[tb_jc_l2_hash(tb->pc)];

                for (int j = 0; j < 2; j++) {
                    if (qatomic_read(&e[j].pc) == tb->pc) {
                        qatomic_set(&e[j].code, tcg_code_gen_epilogue);
                    }
                }
                smp_mb();
                tb_jc_remove_l1(jc, tb->pc);
            }
        }
    }
}
''')

R("accel/tcg/meson.build",[("  'tb-maint.c',\n","  'tb-maint.c',\n  'tb-jmp-cache.c',\n")])

R("include/exec/translation-block.h",[
("""    uint16_t size;
    uint16_t icount;
""","""    uint16_t size;
    uint16_t icount;

    /* vCPUs which have it in a jump cache, see tb_jc_invalidate() */
    uint32_t jc_cpus;
"""),
])
R("include/hw/core/cpu.h",[
("""    /* [0] is for the current address space, [1] for the upper (kernel) half */
    struct CPUJumpCache *tb_jmp_cache[2];
""","""    /* see accel/tcg/tb-jmp-cache.h */
    struct CPUJumpCache *tb_jmp_cache[32];
    bool tb_jc_drop_queued;
"""),
])

# ---- block hash header: the old jump cache hash is gone
p=T+"/accel/tcg/tb-hash.h"; s=open(p).read()
i=s.index("#ifdef CONFIG_SOFTMMU"); j=s.index("static inline\nuint32_t tb_hash_func("); s=s[:i]+s[j:]; open(p,"w").write(s)

R("accel/tcg/cpu-exec.c",[
("""    TranslationBlock *tb;
    CPUJumpCache *jc;
    uint32_t hash;
""","""    TranslationBlock *tb;
    int slot = -1;
"""),
("""    hash = tb_jmp_cache_hash_func(pc);
    jc = tb_jmp_cache_for(cpu, pc);

    tb = qatomic_read(&jc->array[hash].tb);
    if (likely(tb &&
               jc->array[hash].pc == pc &&
               tb->cs_base == cs_base &&
               tb->flags == flags &&
               tb_cflags(tb) == cflags)) {
        goto hit;
    }
""","""    if (likely(cs_base == 0 && cflags == cpu->tcg_cflags)) {
        slot = tb_jc_find(flags);
        if (likely(slot >= 0)) {
            TBJumpEntry *e =
                &cpu->tb_jmp_cache[slot]->l1[tb_jc_l1_hash(pc)];
            const void *code = qatomic_read(&e->code);

            if (e->pc == pc && code != tcg_code_gen_epilogue) {
                return tb_jc_code_to_tb(code);
            }
            tb = tb_jc_lookup_l2(cpu, slot, pc);
            if (tb) {
                return tb;
            }
        }
    }
"""),
("""    tb_jmp_cache_set(cpu, hash, pc, tb);

hit:
    /*
     * As long as tb is not NULL, the contents are consistent.  Therefore,
     * the virtual PC has to match for non-CF_PCREL translations.
     */
    assert((tb_cflags(tb) & CF_PCREL) || tb->pc == pc);
    return tb;
""","""    if (likely(slot >= 0)) {
        tb_jc_insert(cpu, slot, pc, tb);
    }
    return tb;
"""),
("""                tb_jmp_cache_set(cpu, tb_jmp_cache_hash_func(pc), pc, tb);
""","""                if (cs_base == 0 && tb_cflags(tb) == cpu->tcg_cflags &&
                    cflags == cpu->tcg_cflags) {
                    int slot = tb_jc_find(flags);

                    if (likely(slot >= 0)) {
                        tb_jc_insert(cpu, slot, pc, tb);
                    }
                }
"""),
("""    cpu->tb_jmp_cache[0] = g_new0(CPUJumpCache, 1);
    cpu->tb_jmp_cache[1] = g_new0(CPUJumpCache, 1);
""","""    tb_jc_init(cpu);
"""),
("""    tlb_destroy(cpu);
    g_free_rcu(cpu->tb_jmp_cache[0], rcu);
    g_free_rcu(cpu->tb_jmp_cache[1], rcu);
""","""    tlb_destroy(cpu);
"""),
])
R("accel/tcg/translate-all.c",[
("""    /* During early initialization, the cache may not yet be allocated. */
    if (unlikely(cpu->tb_jmp_cache[1] == NULL)) {
        return;
    }

    tb_jmp_cache_flush(cpu->tb_jmp_cache[0]);
    tb_jmp_cache_flush(cpu->tb_jmp_cache[1]);
#ifndef CONFIG_USER_ONLY
    tlb_contexts_drop_jmp_cache(cpu);
#endif
""","""    /* During early initialization, the cache may not yet be allocated. */
    if (unlikely(cpu->tb_jmp_cache[0] == NULL)) {
        return;
    }
    for (int i = 0; i < TB_JC_SLOTS; i++) {
        tb_jc_clear(cpu->tb_jmp_cache[i]);
    }
    tlb_contexts_drop_jmp_cache(cpu);
"""),
("""    if (!(cflags & CF_PCREL)) {
        tb->pc = pc;
    }
""","""    /* With CF_PCREL this is only a hint for tb_jc_invalidate(). */
    tb->pc = pc;
    tb->jc_cpus = 0;
"""),
])
R("accel/tcg/tb-maint.c",[
("""    /*
     * The TB may still be in the jump caches.  Lookups check the cflags and
     * never ask for CF_INVALID, and the memory is only reused by tb_flush(),
     * which clears the jump caches.
     */
""","""    tb_jc_invalidate(tb);
"""),
])

# ---- cputlb.c
p=T+"/accel/tcg/cputlb.c"; s=open(p).read()
def rep(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:100]); s=s.replace(a,b)
def cut(a,b,new):
    global s
    assert s.count(a)==1,(s.count(a),a[:100]); i=s.index(a); j=s.index(b,i+len(a)); s=s[:i]+new+s[j:]
rep("""#define TLB_NB_CTX 8
""","""#define TLB_NB_CTX TB_JC_CONTEXTS
""")
rep("""    CPUJumpCache *jc;
    CPUTLBDescFast f[NB_MMU_MODES];
""","""    CPUJumpCache *jc[TB_JC_SLOTS];
    CPUTLBDescFast f[NB_MMU_MODES];
""")
rep("""    bool nonglobal_code;        /* upper half has non-global code */
""","""    bool nonglobal_code;        /* the kernel has non-global code */
""")
cut("static void tb_jmp_cache_clear_page(CPUJumpCache *jc, vaddr page_addr)","static inline void tlb_mark_used(",r'''CPUJumpCache *tlb_context_jc(CPUState *cpu, int ctx, int slot)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    /* The shared ones are kept in the first context. */
    return qatomic_load_acquire(&cs->ctx[ctx].jc[slot]);
}

void tlb_context_set_jc(CPUState *cpu, int slot, CPUJumpCache *jc)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBContext *ctx =
        (tb_jc_private_slots >> slot) & 1 ? cs->cur : &cs->ctx[0];

    qatomic_store_release(&ctx->jc[slot], jc);
    cpu->tb_jmp_cache[slot] = jc;
}

/* Forget the blocks from a page whose mapping has changed. */
static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    for (int slot = 0; slot < TB_JC_SLOTS; slot++) {
        if (cpu->tb_jmp_cache[slot] != tb_jc_none) {
            tb_jc_clear_page(cpu->tb_jmp_cache[slot], page);
        }
    }
    for (int i = 0; all && i < TLB_NB_CTX; i++) {
        CPUTLBContext *ctx = &cs->ctx[i];

        if (ctx->used && ctx != cs->cur && !ctx->stale && !ctx->jc_stale) {
            for (uint32_t m = tb_jc_private_slots; m; m &= m - 1) {
                if (ctx->jc[ctz32(m)]) {
                    tb_jc_clear_page(ctx->jc[ctz32(m)], page);
                }
            }
        }
    }
}

/* The jump caches that belong to the current address space, or the others. */
static void tlb_clear_jmp_cache(CPUState *cpu, bool private)
{
    uint32_t m = private ? tb_jc_private_slots : ~tb_jc_private_slots;

    for (; m; m &= m - 1) {
        tb_jc_clear(cpu->tb_jmp_cache[ctz32(m)]);
    }
}

''')
rep("""    cs->cur->jc = cpu->tb_jmp_cache[0];
""","")
rep("""        if (!ctx->used || ctx == cs->cur) {
            continue;
        }
        g_free_rcu(ctx->jc, rcu);
""","""        for (i = 0; i < TB_JC_SLOTS; i++) {
            qemu_vfree(ctx->jc[i]);
        }
        if (!ctx->used || ctx == cs->cur) {
            continue;
        }
""")
rep("""        best->jc = g_new0(CPUJumpCache, 1);
""","")
rep("""        cpu->tb_jmp_cache[0] = next->jc;
        if (next->jc_stale && keep && !next->stale) {
            tb_jmp_cache_flush(next->jc);
        }
        keep &= !next->stale;
        next->stale = next->jc_stale = false;
""","""        for (uint32_t m = tb_jc_private_slots; m; m &= m - 1) {
            int i = ctz32(m);

            cpu->tb_jmp_cache[i] = next->jc[i] ? next->jc[i] : tb_jc_none;
        }
        keep &= !next->stale;
        if (next->jc_stale && keep) {
            tlb_clear_jmp_cache(cpu, true);
        }
        next->stale = next->jc_stale = false;
""")
rep("""        tb_jmp_cache_flush(cpu->tb_jmp_cache[0]);
""","""        tlb_clear_jmp_cache(cpu, true);
""")
rep("""        tb_jmp_cache_flush(cpu->tb_jmp_cache[1]);
""","""        tlb_clear_jmp_cache(cpu, false);
""")
rep('#include "tb-hash.h"\n','#include "tb-hash.h"\n#include "tb-jmp-cache.h"\n#include "qemu/memalign.h"\n')
# ranges (not x86)
cut("""    /*
     * If the length is larger than the jump cache size, then it will take""","static void tlb_flush_range_by_mmuidx_async_1(","""    tcg_flush_jmp_cache(cpu);
}

""")
rep("""    if (full->scope == TLB_SCOPE_CONTEXT) {
        cs->nonglobal |= (1 << mmu_idx) & ~cs->idxmap;
        if ((prot & PAGE_EXEC) && (addr_page >> 63)) {
            cs->nonglobal_code = true;
        }
""","""    if (full->scope == TLB_SCOPE_CONTEXT) {
        cs->nonglobal |= (1 << mmu_idx) & ~cs->idxmap;
        if (prot & PAGE_EXEC) {
            cs->nonglobal_code = true;
        }
""")
open(p,"w").write(s)

R("include/hw/core/cpu.h",[
("""     * In the current address space, in all of them (global page), or it
     * does not depend on guest page tables at all.
     */
    uint8_t scope;
#define TLB_SCOPE_CONTEXT 0
#define TLB_SCOPE_GLOBAL  1
#define TLB_SCOPE_PHYS    2
""","""     * In the current address space, in all of them (global page), or it
     * does not depend on guest page tables at all.  TLB_SCOPE_USER is
     * like TLB_SCOPE_CONTEXT, but only for code in tb_jc_private_slots.
     */
    uint8_t scope;
#define TLB_SCOPE_CONTEXT 0
#define TLB_SCOPE_GLOBAL  1
#define TLB_SCOPE_PHYS    2
#define TLB_SCOPE_USER    3
"""),
])
R("target/i386/tcg/system/excp_helper.c",[
("""                 ? TLB_SCOPE_GLOBAL : TLB_SCOPE_CONTEXT;
    return true;

 do_fault_rsvd:
""","""                 ? TLB_SCOPE_GLOBAL
                 : is_user ? TLB_SCOPE_USER : TLB_SCOPE_CONTEXT;
    return true;

 do_fault_rsvd:
"""),
("""                 ? TLB_SCOPE_PHYS : TLB_SCOPE_CONTEXT;
""","""                 ? TLB_SCOPE_PHYS
                 : is_mmu_index_user(mmu_idx) ? TLB_SCOPE_USER
                 : TLB_SCOPE_CONTEXT;
"""),
])

# ---- generated code
R("include/tcg/tcg-opc.h",[
("DEF(goto_ptr, 0, 1, 0, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)\n",
 "DEF(goto_ptr, 0, 1, 0, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)\n"
 "/* look up the pc in the jump cache at env + arg, and go there */\n"
 "DEF(goto_pc, 0, 1, 1, TCG_OPF_BB_EXIT | TCG_OPF_BB_END)\n"),
])
R("include/tcg/tcg-op-common.h",[
("void tcg_gen_lookup_and_goto_ptr(void);\n",
 "void tcg_gen_lookup_and_goto_ptr(void);\n\n"
 "/*\n * tcg_gen_goto_pc() - the same, but look in a jump cache first\n"
 " * @pc: the guest pc, as in cpu_get_tb_cpu_state()\n"
 " * @jc_ofs: offset of the pointer to the jump cache from env\n */\n"
 "void tcg_gen_goto_pc(TCGv_i64 pc, intptr_t jc_ofs);\n"),
])
R("tcg/tcg-op.c",[
("void tcg_gen_lookup_and_goto_ptr(void)\n{\n","""void tcg_gen_goto_pc(TCGv_i64 pc, intptr_t jc_ofs)
{
    plugin_gen_disable_mem_helpers();
    tcg_gen_op2(INDEX_op_goto_pc, TCG_TYPE_I64, tcgv_i64_arg(pc), jc_ofs);
}

void tcg_gen_lookup_and_goto_ptr(void)
{
"""),
])
s=open(T+"/tcg/tcg.c").read()
assert s.count("case INDEX_op_goto_ptr:\n")==2
s=s.replace("case INDEX_op_goto_ptr:\n","case INDEX_op_goto_ptr:\n    case INDEX_op_goto_pc:\n")
open(T+"/tcg/tcg.c","w").write(s)
s=open(T+"/tcg/optimize.c").read(); s=s.replace("        case INDEX_op_goto_ptr:\n","        case INDEX_op_goto_ptr:\n        case INDEX_op_goto_pc:\n"); open(T+"/tcg/optimize.c","w").write(s)

R("tcg/i386/tcg-target.c.inc",[
("""    case INDEX_op_goto_ptr:
        /* jmp to the given host address (could be epilogue) */
        tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, a0);
        break;
""","""    case INDEX_op_goto_ptr:
        /* jmp to the given host address (could be epilogue) */
        tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, a0);
        break;
    case INDEX_op_goto_pc:
        /* No other register is live here. */
        {
            TCGReg t = a0 == TCG_REG_EAX ? TCG_REG_ECX : TCG_REG_EAX;

            /* t = tb_jc_l1_hash(pc) << TB_JC_ENTRY_BITS */
            tcg_out_modrm(s, OPC_IMUL_GvEvIz, t, a0);
            tcg_out32(s, TB_JC_HASH_MUL);
            tcg_out_shifti(s, SHIFT_SHR, t,
                           32 - TB_JC_L1_BITS - TB_JC_ENTRY_BITS);
            tgen_arithi(s, ARITH_AND, t,
                        ((1 << TB_JC_L1_BITS) - 1) << TB_JC_ENTRY_BITS, 0);
            tcg_out_modrm_offset(s, OPC_ARITH_GvEv + (ARITH_ADD << 3) + P_REXW,
                                 t, TCG_AREG0, a1);
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, a0, t,
                                 offsetof(TBJumpEntry, pc));
            tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
            tcg_out32(s, tcg_pcrel_diff(s, tcg_goto_pc_miss) - 4);
            tcg_out_modrm_offset(s, OPC_GRP5, EXT5_JMPN_Ev, t,
                                 offsetof(TBJumpEntry, code));
        }
        break;
"""),
("""    case INDEX_op_goto_ptr:
        return C_O0_I1(r);
""","""    case INDEX_op_goto_ptr:
    case INDEX_op_goto_pc:
        return C_O0_I1(r);
"""),
("""    tcg_out_opc(s, OPC_RET, 0, 0, 0);
}

static void tcg_out_tb_start(TCGContext *s)
""","""    tcg_out_opc(s, OPC_RET, 0, 0, 0);

    /* goto_pc comes here if the block is not in the first jump cache. */
    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);
}

static void tcg_out_tb_start(TCGContext *s)
"""),
("""static void tcg_target_qemu_prologue(TCGContext *s)
{
""","""static void tcg_target_qemu_prologue(TCGContext *s)
{
"""),
])
s=open(T+"/tcg/i386/tcg-target.c.inc").read()
a="static void tcg_out_branch(TCGContext *s, int call, const tcg_insn_unit *dest)\n"
assert s.count(a)==1
s=s.replace(a,"static const tcg_insn_unit *tcg_goto_pc_miss;\n\n"+a); open(T+"/tcg/i386/tcg-target.c.inc","w").write(s)

R("target/i386/tcg/translate.c",[
("""        tcg_gen_lookup_and_goto_ptr();
""","""        gen_goto_eip(s);
"""),
("""static void
gen_eob(DisasContext *s, int mode)
""","""/*
 * Go on at cpu_eip.  In protected mode without a code segment base, a near
 * jump does not change any of the flags for the next block.
 */
static void gen_goto_eip(DisasContext *s)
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

static void
gen_eob(DisasContext *s, int mode)
"""),
("""#include "exec/translator.h"
""","""#include "exec/translator.h"
#include "../../../accel/tcg/tb-jmp-cache.h"
"""),
("""void tcg_x86_init(void)
{
""","""void tcg_x86_init(void)
{
#ifndef CONFIG_USER_ONLY
    /* User mode code belongs to the address space, the kernel is shared. */
    tb_jc_private_flags = HF_CPL_MASK;
#endif
"""),
])
R("target/i386/tcg/system/bpt_helper.c",[
('#include "exec/helper-proto.h"\n','#include "exec/helper-proto.h"\n#include "exec/tb-flush.h"\n'),
("                                        &env->cpu_breakpoint[index]);\n",
 "                                        &env->cpu_breakpoint[index]);\n"
 "            /* The jump cache skips the breakpoint check. */\n"
 "            tcg_flush_jmp_cache(cs);\n"),
])
R("target/i386/cpu.h",[
("""    if (env->hflags & HF_CS64_MASK) {
        *cs_base = 0;
""","""    if (env->hflags & HF_CS64_MASK) {
        /* No effect in 64-bit mode; do not translate everything twice. */
        *flags |= HF_SS32_MASK;
        *cs_base = 0;
"""),
])
R("target/i386/tcg/seg_helper.c",[
("""            eflags_mask &= 0xffff;
        }
        cpu_load_eflags(env, new_eflags, eflags_mask);
    }
""","""            eflags_mask &= 0xffff;
        }
        cpu_load_eflags(env, new_eflags, eflags_mask);
        if (QTAILQ_EMPTY(&env_cpu(env)->breakpoints)) {
            /*
             * RF only has an effect on breakpoints, for one instruction.
             * Without it, there is no need for a block of its own.
             */
            env->eflags &= ~RF_MASK;
        }
    }
"""),
])
s=open(T+"/tcg/tcg.c").read()
a='#include "tcg-internal.h"\n'; assert s.count(a)>=1,"tcg-internal"
s=s.replace(a,a+'#include "exec/helper-proto-common.h"\n#include "../accel/tcg/tb-jmp-cache.h"\n',1); open(T+"/tcg/tcg.c","w").write(s)

# The stub in the prologue may need the constant pool, and so memory from tcg_malloc(): do not share that
# between the threads, which all start with a copy of tcg_init_ctx.
s=open(T+"/tcg/tcg.c").read()
a="""    *s = tcg_init_ctx;
"""
assert s.count(a)==1
s=s.replace(a,a+"""    s->pool_cur = NULL;
    s->pool_end = NULL;
    s->pool_first = NULL;
    s->pool_current = NULL;
    s->pool_first_large = NULL;
"""); open(T+"/tcg/tcg.c","w").write(s)
