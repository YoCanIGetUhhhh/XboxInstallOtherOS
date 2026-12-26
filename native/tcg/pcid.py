#!/usr/bin/env python3
"""Step 1: keep the translations of recently used guest address spaces (PCID), keep global (kernel) ones, precise large-page flushes, growing TLBs, cheap flushes, per-page record of which vCPU may write."""
import sys
T=sys.argv[1]
def R(p,pairs):
    p=T+"/"+p; s=open(p).read()
    for a,b in pairs:
        assert s.count(a)==1,(p,s.count(a),a[:120]); s=s.replace(a,b)
    open(p,"w").write(s)

R("include/hw/core/cpu.h",[
("""    uint8_t tlb_fill_flags;
""","""    uint8_t tlb_fill_flags;

    /*
     * @scope: where the translation is valid, see tlb_switch_context().
     * In the current address space, in all of them (global page), or it
     * does not depend on guest page tables at all.
     */
    uint8_t scope;
#define TLB_SCOPE_CONTEXT 0
#define TLB_SCOPE_GLOBAL  1
#define TLB_SCOPE_PHYS    2
"""),
("""/* Use a fully associative victim tlb of 8 entries. */
#define CPU_VTLB_SIZE 8
""","""/* Use a fully associative victim tlb of 8 entries. */
#define CPU_VTLB_SIZE 8

/* Large pages up to this size are flushed precisely (x86: 2MB and 4MB). */
#define TLB_LARGE_PAGE_BITS 22
#define TLB_HUGE_PAGE_BITS  30
#define TLB_HUGE_PAGES      8

/* A flush only touches the groups of 64 entries which were used. */
#define TLB_GROUP_BITS      6
#define TLB_MAX_GROUPS      256
"""),
("""     * (addr & large_page_mask) == large_page_addr.
     */
    vaddr large_page_addr;
    vaddr large_page_mask;
    /* host time (in ns) at the beginning of the time window */
    int64_t window_begin_ns;
    /* maximum number of entries observed in the window */
    size_t window_max_entries;
    size_t n_used_entries;
""","""     * (addr & large_page_mask) == large_page_addr.
     */
    vaddr large_page_addr;
    vaddr large_page_mask;
    /*
     * The region above only covers pages up to TLB_LARGE_PAGE_BITS.
     * Larger pages are remembered by their number.
     */
    unsigned n_huge_pages;
    vaddr huge_page[TLB_HUGE_PAGES];
    /* Entries pushed out since the table was last enlarged. */
    size_t n_evicted;
    /* The groups of entries which are in use. */
    uint64_t used[TLB_MAX_GROUPS / 64];
"""),
("""    uint16_t dirty;
    /*
     * Statistics.""","""    uint16_t dirty;
    /* Guest address spaces, see tlb_switch_context(). */
    struct CPUTLBContexts *ctxs;
    /*
     * Statistics."""),
("""    CPUTLBDesc d[NB_MMU_MODES];
""","""    CPUTLBDesc *d[NB_MMU_MODES];
"""),
("""    struct CPUJumpCache *tb_jmp_cache;
""","""    /* [0] is for the current address space, [1] for the upper (kernel) half */
    struct CPUJumpCache *tb_jmp_cache[2];
"""),
])

R("include/exec/cputlb.h",[
("""void tlb_reset_dirty(CPUState *cpu, ram_addr_t start1, ram_addr_t length);
""","""void tlb_reset_dirty(CPUState *cpu, ram_addr_t start, ram_addr_t start1,
                     ram_addr_t length);
"""),
("""/**
 * tlb_set_page_full:
""","""#if defined(CONFIG_TCG) && !defined(CONFIG_USER_ONLY)
/**
 * tlb_switch_context:
 * @cpu: CPU context, must be the current one
 * @tag: number of the address space the guest switches to
 * @keep: the translations cached for @tag before are still valid
 * @idxmap: the mmu indexes which depend on the address space
 *
 * The other mmu indexes keep their entries as long as all of those are
 * marked global.  tlb_flush() and the likes cover all address spaces.
 */
void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep,
                        uint16_t idxmap);

/**
 * tlb_flush_page_context:
 * @cpu: CPU context, must be the current one
 * @addr: virtual address of page to be flushed
 * @idxmap: the mmu indexes to flush
 *
 * Flush one page from the current address space, and from the other ones
 * if the page can be global.
 */
void tlb_flush_page_context(CPUState *cpu, vaddr addr, uint16_t idxmap);

/* Forget all jump cache entries of the other address spaces. */
void tlb_contexts_drop_jmp_cache(CPUState *cpu);
#endif

/**
 * tlb_set_page_full:
"""),
])

R("accel/tcg/tb-internal.h",[
("""#define CPU_TLB_DYN_MIN_BITS 6
#define CPU_TLB_DYN_DEFAULT_BITS 8
""","""#define CPU_TLB_DYN_DEFAULT_BITS 9
"""),
("""    MIN(22, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)""","""    MIN(14, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)"""),
("""    MIN_CONST(22, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)""","""    MIN_CONST(14, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)"""),
])

R("accel/tcg/tb-jmp-cache.h",[
("""typedef struct CPUJumpCache {
    struct rcu_head rcu;
""","""typedef struct CPUJumpCache {
    struct rcu_head rcu;
    /* One bit for each 1/64 of the array that is in use. */
    uint64_t used;
"""),
("""#endif /* ACCEL_TCG_TB_JMP_CACHE_H */""","""static inline CPUJumpCache *tb_jmp_cache_for(CPUState *cpu, vaddr pc)
{
    return cpu->tb_jmp_cache[pc >> 63];
}

static inline void tb_jmp_cache_set(CPUState *cpu, uint32_t hash, vaddr pc,
                                    TranslationBlock *tb)
{
    CPUJumpCache *jc = tb_jmp_cache_for(cpu, pc);

    jc->array[hash].pc = pc;
    qatomic_set(&jc->array[hash].tb, tb);
    jc->used |= 1ull << (hash >> (TB_JMP_CACHE_BITS - 6));
}

static inline void tb_jmp_cache_flush(CPUJumpCache *jc)
{
    const int n = TB_JMP_CACHE_SIZE / 64;

    for (uint64_t used = jc->used; used; used &= used - 1) {
        int i0 = ctz64(used) * n;

        for (int i = 0; i < n; i++) {
            qatomic_set(&jc->array[i0 + i].tb, NULL);
        }
    }
    jc->used = 0;
}

#endif /* ACCEL_TCG_TB_JMP_CACHE_H */"""),
("""#include "qemu/rcu.h"
""","""#include "qemu/rcu.h"
#include "qemu/host-utils.h"
#include "hw/core/cpu.h"
"""),
])

R("accel/tcg/cpu-exec.c",[
("""    jc = cpu->tb_jmp_cache;

    tb = qatomic_read(&jc->array[hash].tb);
""","""    jc = tb_jmp_cache_for(cpu, pc);

    tb = qatomic_read(&jc->array[hash].tb);
"""),
("""    jc->array[hash].pc = pc;
    qatomic_set(&jc->array[hash].tb, tb);

hit:
""","""    tb_jmp_cache_set(cpu, hash, pc, tb);

hit:
"""),
("""                CPUJumpCache *jc;
                uint32_t h;

""",""),
("""                h = tb_jmp_cache_hash_func(pc);
                jc = cpu->tb_jmp_cache;
                jc->array[h].pc = pc;
                qatomic_set(&jc->array[h].tb, tb);
""","""                tb_jmp_cache_set(cpu, tb_jmp_cache_hash_func(pc), pc, tb);
"""),
("""    cpu->tb_jmp_cache = g_new0(CPUJumpCache, 1);
""","""    cpu->tb_jmp_cache[0] = g_new0(CPUJumpCache, 1);
    cpu->tb_jmp_cache[1] = g_new0(CPUJumpCache, 1);
"""),
("""    tlb_destroy(cpu);
    g_free_rcu(cpu->tb_jmp_cache, rcu);
""","""    tlb_destroy(cpu);
    g_free_rcu(cpu->tb_jmp_cache[0], rcu);
    g_free_rcu(cpu->tb_jmp_cache[1], rcu);
"""),
])

R("accel/tcg/translate-all.c",[
("""    CPUJumpCache *jc = cpu->tb_jmp_cache;

    /* During early initialization, the cache may not yet be allocated. */
    if (unlikely(jc == NULL)) {
        return;
    }

    for (int i = 0; i < TB_JMP_CACHE_SIZE; i++) {
        qatomic_set(&jc->array[i].tb, NULL);
    }
""","""    /* During early initialization, the cache may not yet be allocated. */
    if (unlikely(cpu->tb_jmp_cache[1] == NULL)) {
        return;
    }

    tb_jmp_cache_flush(cpu->tb_jmp_cache[0]);
    tb_jmp_cache_flush(cpu->tb_jmp_cache[1]);
#ifndef CONFIG_USER_ONLY
    tlb_contexts_drop_jmp_cache(cpu);
#endif
"""),
])

R("accel/tcg/tb-maint.c",[
("""static void tb_jmp_cache_inval_tb(TranslationBlock *tb)
{
    CPUState *cpu;

    if (tb_cflags(tb) & CF_PCREL) {
        /* A TB may be at any virtual address */
        CPU_FOREACH(cpu) {
            tcg_flush_jmp_cache(cpu);
        }
    } else {
        uint32_t h = tb_jmp_cache_hash_func(tb->pc);

        CPU_FOREACH(cpu) {
            CPUJumpCache *jc = cpu->tb_jmp_cache;

            if (qatomic_read(&jc->array[h].tb) == tb) {
                qatomic_set(&jc->array[h].tb, NULL);
            }
        }
    }
}

""",""),
("""    /* remove the TB from the hash list */
    tb_jmp_cache_inval_tb(tb);
""","""    /*
     * The TB may still be in the jump caches.  Lookups check the cflags and
     * never ask for CF_INVALID, and the memory is only reused by tb_flush(),
     * which clears the jump caches.
     */
"""),
])

R("system/physmem.c",[
("""        tlb_reset_dirty(cpu, start1, length);
""","""        tlb_reset_dirty(cpu, start, start1, length);
"""),
])

# ---------------------------------------------------------------- cputlb.c
p=T+"/accel/tcg/cputlb.c"; s=open(p).read()
def cut(a,b,new):
    """replace from the first occurrence of a up to (not including) b"""
    global s
    assert s.count(a)==1,(s.count(a),a[:100]); i=s.index(a); j=s.index(b,i+len(a)); s=s[:i]+new+s[j:]
def rep(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:100]); s=s.replace(a,b)

cut("static void tlb_window_reset(","/* flush_all_helper: run fn across all cpus",r'''/*
 * Guest address spaces.
 *
 * The guest may give numbers to its address spaces (x86: PCID) and go back
 * to one without a flush.  The entries of the mmu indexes in @idxmap belong
 * to the address space @cur; those of the others are parked in @ctx.
 * Everything here is protected by tlb_c.lock, except that the vCPU itself
 * may read without it.
 */
#define TLB_NB_CTX 8

typedef struct CPUTLBContext {
    uint32_t tag;
    bool used;
    bool stale;                 /* flush the TLB before use */
    bool jc_stale;              /* flush the jump cache before use */
    uint16_t dirty;             /* tables with entries, unless current */
    uint64_t last_used;
    CPUJumpCache *jc;
    CPUTLBDescFast f[NB_MMU_MODES];
    CPUTLBDesc d[NB_MMU_MODES];
} CPUTLBContext;

typedef struct CPUTLBContexts {
    uint16_t idxmap;
    uint16_t nonglobal;         /* other tables with non-global entries */
    bool nonglobal_code;        /* upper half has non-global code */
    bool global_low;            /* lower half has global pages */
    CPUTLBContext *cur;
    uint64_t clock;
    CPUTLBContext ctx[TLB_NB_CTX];
} CPUTLBContexts;

/*
 * For each page of guest RAM, the vCPUs that may have a TLB entry which allows
 * direct writes.  Only those need to be searched by tlb_reset_dirty().
 * A bit is changed with the lock of that vCPU held.  The last bit stands for
 * all further vCPUs and is never cleared.
 */
static uint16_t *tlb_writers;
static size_t tlb_writers_pages;

static inline uint16_t tlb_writers_bit(CPUState *cpu)
{
    return 1 << MIN(cpu->cpu_index, 15);
}

static void tlb_writers_init(void)
{
    static gsize once;

    if (g_once_init_enter(&once)) {
        ram_addr_t end = 0;
        RAMBlock *block;

        WITH_RCU_READ_LOCK_GUARD() {
            RAMBLOCK_FOREACH(block) {
                end = MAX(end, block->offset + block->max_length);
            }
        }
        tlb_writers = g_new0(uint16_t, end >> TARGET_PAGE_BITS);
        qatomic_store_release(&tlb_writers_pages, end >> TARGET_PAGE_BITS);
        g_once_init_leave(&once, 1);
    }
}

/* Called with tlb_c.lock held.  Includes a full memory barrier. */
static inline void tlb_writers_add(CPUState *cpu, ram_addr_t addr)
{
    size_t page = addr >> TARGET_PAGE_BITS;
    uint16_t bit = tlb_writers_bit(cpu);

    if (likely(page < tlb_writers_pages) &&
        !(qatomic_read(&tlb_writers[page]) & bit)) {
        qatomic_or(&tlb_writers[page], bit);
    } else {
        smp_mb();
    }
}

static bool tlb_writers_test(CPUState *cpu, ram_addr_t start, ram_addr_t length)
{
    size_t page = start >> TARGET_PAGE_BITS;
    size_t last = (start + length - 1) >> TARGET_PAGE_BITS;
    uint16_t bit = tlb_writers_bit(cpu);

    /* Pairs with tlb_writers_add(): it sees that the page is clean, or else
       we see the bit and wait for the lock. */
    smp_mb();
    if (last >= qatomic_load_acquire(&tlb_writers_pages)) {
        return true;
    }
    for (; page <= last; page++) {
        if (qatomic_read(&tlb_writers[page]) & bit) {
            return true;
        }
    }
    return false;
}

/* Called with tlb_c.lock held. */
static void tlb_writers_clear(CPUState *cpu, ram_addr_t start, ram_addr_t length)
{
    size_t page = start >> TARGET_PAGE_BITS;
    size_t last = (start + length - 1) >> TARGET_PAGE_BITS;
    uint16_t bit = tlb_writers_bit(cpu);

    if (cpu->cpu_index < 15 && last < tlb_writers_pages) {
        for (; page <= last; page++) {
            if (qatomic_read(&tlb_writers[page]) & bit) {
                qatomic_and(&tlb_writers[page], (uint16_t)~bit);
            }
        }
    }
}

static void tb_jmp_cache_clear_page(CPUJumpCache *jc, vaddr page_addr)
{
    int i, i0;

    i0 = tb_jmp_cache_hash_page(page_addr);
    for (i = 0; i < TB_JMP_PAGE_SIZE; i++) {
        if (((jc->array[i0 + i].pc ^ page_addr) & TARGET_PAGE_MASK) == 0) {
            qatomic_set(&jc->array[i0 + i].tb, NULL);
        }
    }
}

/*
 * Discard jump cache entries for any tb which might potentially
 * overlap the flushed page, which includes the previous.
 */
static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    if (unlikely(!cpu->tb_jmp_cache[1])) {
        return;
    }
    tb_jmp_cache_clear_page(tb_jmp_cache_for(cpu, page - TARGET_PAGE_SIZE),
                            page - TARGET_PAGE_SIZE);
    tb_jmp_cache_clear_page(tb_jmp_cache_for(cpu, page), page);

    if (all && !((page - TARGET_PAGE_SIZE) >> 63)) {
        for (int i = 0; i < TLB_NB_CTX; i++) {
            CPUTLBContext *ctx = &cs->ctx[i];

            if (ctx->used && ctx != cs->cur && !ctx->stale && !ctx->jc_stale) {
                tb_jmp_cache_clear_page(ctx->jc, page - TARGET_PAGE_SIZE);
                tb_jmp_cache_clear_page(ctx->jc, page);
            }
        }
    }
}

static inline void tlb_mark_used(CPUTLBDesc *desc, size_t index)
{
    size_t group = index >> TLB_GROUP_BITS;

    desc->used[group / 64] |= 1ull << (group % 64);
}

static void tlb_mmu_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
{
    QEMU_BUILD_BUG_ON((1 << CPU_TLB_DYN_MAX_BITS) >
                      (TLB_MAX_GROUPS << TLB_GROUP_BITS));

    fast->mask = (n - 1) << CPU_TLB_ENTRY_BITS;
    fast->table = g_new(CPUTLBEntry, n);
    desc->fulltlb = g_new(CPUTLBEntryFull, n);
    memset(fast->table, -1, sizeof_tlb(fast));
    memset(desc->used, 0, sizeof(desc->used));
}

/* Double the size of the table.  The entries stay valid. */
static void tlb_mmu_grow(CPUState *cpu, CPUTLBDesc *desc, CPUTLBDescFast *fast)
{
    CPUTLBEntryFull *old_full = desc->fulltlb;
    CPUTLBDescFast old = *fast, new;
    CPUTLBDesc tmp;
    size_t n = tlb_n_entries(fast);

    tlb_mmu_alloc(&tmp, &new, n * 2);
    for (size_t i = 0; i < n; i++) {
        CPUTLBEntry *te = &old.table[i];
        uint64_t addr = te->addr_read;
        size_t index;

        addr = addr == -1 ? te->addr_write : addr;
        addr = addr == -1 ? te->addr_code : addr;
        if (addr == -1) {
            continue;
        }
        index = (addr >> TARGET_PAGE_BITS) & (n * 2 - 1);
        tmp.fulltlb[index] = old_full[i];
        tlb_mark_used(&tmp, index);
    }

    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    /* Another vCPU may have changed addr_write, so copy with the lock. */
    for (size_t i = 0; i < n; i++) {
        CPUTLBEntry *te = &old.table[i];
        uint64_t addr = te->addr_read;

        addr = addr == -1 ? te->addr_write : addr;
        addr = addr == -1 ? te->addr_code : addr;
        if (addr != -1) {
            new.table[(addr >> TARGET_PAGE_BITS) & (n * 2 - 1)] = *te;
        }
    }
    desc->fulltlb = tmp.fulltlb;
    memcpy(desc->used, tmp.used, sizeof(desc->used));
    desc->n_evicted = 0;
    *fast = new;
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    g_free(old.table);
    g_free(old_full);
}

static void tlb_mmu_flush_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast)
{
    desc->large_page_addr = -1;
    desc->large_page_mask = -1;
    desc->n_huge_pages = 0;
    desc->n_evicted /= 2;
    desc->vindex = 0;
    for (int i = 0; i < ARRAY_SIZE(desc->used); i++) {
        for (uint64_t used = desc->used[i]; used; used &= used - 1) {
            size_t group = i * 64 + ctz64(used);

            memset(&fast->table[group << TLB_GROUP_BITS], -1,
                   sizeof(CPUTLBEntry) << TLB_GROUP_BITS);
        }
        desc->used[i] = 0;
    }
    memset(desc->vtable, -1, sizeof(desc->vtable));
}

static void tlb_flush_one_mmuidx_locked(CPUState *cpu, int mmu_idx)
{
    tlb_mmu_flush_locked(cpu->neg.tlb.d[mmu_idx], &cpu->neg.tlb.f[mmu_idx]);
}

static void tlb_mmu_init(CPUTLBDesc *desc, CPUTLBDescFast *fast)
{
    tlb_mmu_alloc(desc, fast, 1 << CPU_TLB_DYN_DEFAULT_BITS);
    tlb_mmu_flush_locked(desc, fast);
}

void tlb_init(CPUState *cpu)
{
    CPUTLBContexts *cs = g_new0(CPUTLBContexts, 1);
    int i;

    qemu_spin_init(&cpu->neg.tlb.c.lock);

    /* All tlbs are initialized flushed. */
    cpu->neg.tlb.c.dirty = 0;
    cpu->neg.tlb.c.ctxs = cs;

    cs->cur = &cs->ctx[0];
    cs->cur->used = true;
    cs->cur->jc = cpu->tb_jmp_cache[0];
    for (i = 0; i < NB_MMU_MODES; i++) {
        cpu->neg.tlb.d[i] = &cs->ctx[0].d[i];
        tlb_mmu_init(cpu->neg.tlb.d[i], &cpu->neg.tlb.f[i]);
    }
}

void tlb_destroy(CPUState *cpu)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    int i, j;

    qemu_spin_destroy(&cpu->neg.tlb.c.lock);
    for (i = 0; i < NB_MMU_MODES; i++) {
        g_free(cpu->neg.tlb.f[i].table);
        g_free(cpu->neg.tlb.d[i]->fulltlb);
    }
    for (j = 0; j < TLB_NB_CTX; j++) {
        CPUTLBContext *ctx = &cs->ctx[j];

        if (!ctx->used || ctx == cs->cur) {
            continue;
        }
        g_free_rcu(ctx->jc, rcu);
        for (i = 0; i < NB_MMU_MODES; i++) {
            if ((cs->idxmap >> i) & 1) {
                g_free(ctx->f[i].table);
                g_free(ctx->d[i].fulltlb);
            }
        }
    }
    g_free(cs);
    cpu->neg.tlb.c.ctxs = NULL;
}

void tlb_contexts_drop_jmp_cache(CPUState *cpu)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    if (cs) {
        for (int i = 0; i < TLB_NB_CTX; i++) {
            cs->ctx[i].jc_stale = &cs->ctx[i] != cs->cur;
        }
    }
}

static CPUTLBContext *tlb_find_context(CPUState *cpu, uint32_t tag, bool *keep)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBContext *ctx, *best = NULL;

    for (int i = 0; i < TLB_NB_CTX; i++) {
        ctx = &cs->ctx[i];
        if (ctx->used && ctx->tag == tag) {
            return ctx;
        }
        if (ctx != cs->cur &&
            (!best || (best->used && (!ctx->used ||
                                      ctx->last_used < best->last_used)))) {
            best = ctx;
        }
    }

    /* Take a new one, or the one that was not used for the longest time. */
    if (!best->used) {
        best->jc = g_new0(CPUJumpCache, 1);
        for (int i = 0; i < NB_MMU_MODES; i++) {
            if ((cs->idxmap >> i) & 1) {
                tlb_mmu_init(&best->d[i], &best->f[i]);
            }
        }
        best->used = true;
    }
    best->tag = tag;
    *keep = false;
    return best;
}

void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep, uint16_t idxmap)
{
    CPUTLBCommon *c = &cpu->neg.tlb.c;
    CPUTLBContexts *cs = c->ctxs;
    CPUTLBContext *cur = cs->cur;
    uint16_t work;

    assert_cpu_is_self(cpu);
    tcg_debug_assert(!cs->idxmap || cs->idxmap == idxmap);
    cs->idxmap = idxmap;

    if (cur->tag != tag) {
        CPUTLBContext *next = tlb_find_context(cpu, tag, &keep);

        qemu_spin_lock(&c->lock);
        for (work = idxmap; work != 0; work &= work - 1) {
            int i = ctz32(work);

            cur->f[i] = cpu->neg.tlb.f[i];
            cpu->neg.tlb.f[i] = next->f[i];
            cpu->neg.tlb.d[i] = &next->d[i];
        }
        cur->dirty = c->dirty & idxmap;
        c->dirty = (c->dirty & ~idxmap) | next->dirty;
        cs->cur = next;
        qemu_spin_unlock(&c->lock);

        cur->last_used = ++cs->clock;
        cpu->tb_jmp_cache[0] = next->jc;
        if (next->jc_stale && keep && !next->stale) {
            tb_jmp_cache_flush(next->jc);
        }
        keep &= !next->stale;
        next->stale = next->jc_stale = false;
    }

    work = (keep ? 0 : idxmap) | cs->nonglobal;
    work &= c->dirty;
    if (work) {
        qemu_spin_lock(&c->lock);
        c->dirty &= ~work;
        cs->nonglobal = 0;
        for (; work != 0; work &= work - 1) {
            tlb_flush_one_mmuidx_locked(cpu, ctz32(work));
        }
        qemu_spin_unlock(&c->lock);
    }
    if (!keep) {
        tb_jmp_cache_flush(cpu->tb_jmp_cache[0]);
    }
    if (unlikely(cs->nonglobal_code)) {
        tb_jmp_cache_flush(cpu->tb_jmp_cache[1]);
    }
}

''')

cut("static void tlb_flush_by_mmuidx_async_work(","void tlb_flush_by_mmuidx(CPUState *cpu, uint16_t idxmap)",r'''static void tlb_contexts_mark_stale_locked(CPUState *cpu)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    for (int i = 0; i < TLB_NB_CTX; i++) {
        cs->ctx[i].stale = &cs->ctx[i] != cs->cur;
    }
}

static void tlb_flush_by_mmuidx_async_work(CPUState *cpu, run_on_cpu_data data)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    uint16_t asked = data.host_int;
    uint16_t all_dirty, work, to_clean;

    assert_cpu_is_self(cpu);

    tlb_debug("mmu_idx:0x%04" PRIx16 "\\n", asked);

    qemu_spin_lock(&cpu->neg.tlb.c.lock);

    all_dirty = cpu->neg.tlb.c.dirty;
    to_clean = asked & all_dirty;
    all_dirty &= ~to_clean;
    cpu->neg.tlb.c.dirty = all_dirty;

    for (work = to_clean; work != 0; work &= work - 1) {
        tlb_flush_one_mmuidx_locked(cpu, ctz32(work));
    }

    cs->nonglobal &= ~asked;
    if (asked & cs->idxmap) {
        tlb_contexts_mark_stale_locked(cpu);
    }
    if (asked == ALL_MMUIDX_BITS) {
        cs->nonglobal_code = false;
        cs->global_low = false;
    }

    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    tcg_flush_jmp_cache(cpu);

    if (to_clean == ALL_MMUIDX_BITS) {
        qatomic_set(&cpu->neg.tlb.c.full_flush_count,
                    cpu->neg.tlb.c.full_flush_count + 1);
    } else {
        qatomic_set(&cpu->neg.tlb.c.part_flush_count,
                    cpu->neg.tlb.c.part_flush_count + ctpop16(to_clean));
        if (to_clean != asked) {
            qatomic_set(&cpu->neg.tlb.c.elide_flush_count,
                        cpu->neg.tlb.c.elide_flush_count +
                        ctpop16(asked & ~to_clean));
        }
    }
}

''')

cut("static void tlb_flush_vtlb_page_mask_locked(","/**\n * tlb_flush_page_by_mmuidx_async_0:",r'''static void tlb_flush_vtlb_page_mask_locked(CPUTLBDesc *d, vaddr page,
                                            vaddr mask)
{
    int k;

    for (k = 0; k < CPU_VTLB_SIZE; k++) {
        tlb_flush_entry_mask_locked(&d->vtable[k], page, mask);
    }
}

static bool tlb_in_huge_page(CPUTLBDesc *desc, vaddr page)
{
    if (desc->n_huge_pages > TLB_HUGE_PAGES) {
        return true;
    }
    for (int i = 0; i < desc->n_huge_pages; i++) {
        if (desc->huge_page[i] == page >> TLB_HUGE_PAGE_BITS) {
            return true;
        }
    }
    return false;
}

/* Flush all entries around @page which can come from the same large page. */
static void tlb_flush_large_page_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast,
                                        vaddr page)
{
    vaddr mask = MAKE_64BIT_MASK(TLB_LARGE_PAGE_BITS, 64 - TLB_LARGE_PAGE_BITS);
    size_t size = tlb_n_entries(fast);
    size_t n = MIN(size, 1 << (TLB_LARGE_PAGE_BITS - TARGET_PAGE_BITS));
    size_t first = ((page & mask) >> TARGET_PAGE_BITS) & (size - 1);

    for (size_t i = first; i < first + n; i += 1 << TLB_GROUP_BITS) {
        size_t group = i >> TLB_GROUP_BITS;

        if (!((desc->used[group / 64] >> (group % 64)) & 1)) {
            continue;
        }
        for (size_t j = 0; j < 1 << TLB_GROUP_BITS; j++) {
            tlb_flush_entry_mask_locked(&fast->table[i + j], page, mask);
        }
    }
    tlb_flush_vtlb_page_mask_locked(desc, page, mask);
}

static void tlb_flush_page_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast,
                                  vaddr page)
{
    /* Check if we need to flush more due to large pages.  */
    if (unlikely(desc->n_huge_pages) && tlb_in_huge_page(desc, page)) {
        tlb_mmu_flush_locked(desc, fast);
    } else if ((page & desc->large_page_mask) == desc->large_page_addr) {
        tlb_flush_large_page_locked(desc, fast, page);
    } else {
        size_t index = (page >> TARGET_PAGE_BITS) & (tlb_n_entries(fast) - 1);

        tlb_flush_entry_locked(&fast->table[index], page);
        tlb_flush_vtlb_page_mask_locked(desc, page, -1);
    }
}

static void tlb_flush_page_contexts(CPUState *cpu, vaddr addr,
                                    uint16_t idxmap, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    uint16_t work;

    assert_cpu_is_self(cpu);

    tlb_debug("page addr: %016" VADDR_PRIx " mmu_map:0x%x\\n", addr, idxmap);

    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    for (work = idxmap & cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        tlb_flush_page_locked(cpu->neg.tlb.d[i], &cpu->neg.tlb.f[i], addr);
    }
    for (int j = 0; all && j < TLB_NB_CTX; j++) {
        CPUTLBContext *ctx = &cs->ctx[j];

        if (!ctx->used || ctx->stale || ctx == cs->cur) {
            continue;
        }
        for (work = idxmap & ctx->dirty; work != 0; work &= work - 1) {
            int i = ctz32(work);

            tlb_flush_page_locked(&ctx->d[i], &ctx->f[i], addr);
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    tlb_flush_page_jmp_cache(cpu, addr, all);
}

void tlb_flush_page_context(CPUState *cpu, vaddr addr, uint16_t idxmap)
{
    addr &= TARGET_PAGE_MASK;
    tlb_flush_page_contexts(cpu, addr, idxmap,
                            (addr >> 63) || cpu->neg.tlb.c.ctxs->global_low);
}

''')

rep('''    int mmu_idx;

    assert_cpu_is_self(cpu);

    tlb_debug("page addr: %016" VADDR_PRIx " mmu_map:0x%x\\n", addr, idxmap);

    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    for (mmu_idx = 0; mmu_idx < NB_MMU_MODES; mmu_idx++) {
        if ((idxmap >> mmu_idx) & 1) {
            tlb_flush_page_locked(cpu, mmu_idx, addr);
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    /*
     * Discard jump cache entries for any tb which might potentially
     * overlap the flushed page, which includes the previous.
     */
    tb_jmp_cache_clear_page(cpu, addr - TARGET_PAGE_SIZE);
    tb_jmp_cache_clear_page(cpu, addr);
''','''    tlb_flush_page_contexts(cpu, addr, idxmap, true);
''')

# ranges are not used by x86: keep them simple
rep('''    CPUTLBDesc *d = &cpu->neg.tlb.d[midx];
    CPUTLBDescFast *f = &cpu->neg.tlb.f[midx];
''','''    CPUTLBDesc *d = cpu->neg.tlb.d[midx];
    CPUTLBDescFast *f = &cpu->neg.tlb.f[midx];
''')
rep('''    if (mask < f->mask || len > f->mask) {
''','''    if (mask < f->mask || len > f->mask || d->n_huge_pages) {
''')
rep('''        tlb_flush_one_mmuidx_locked(cpu, midx, get_clock_realtime());
        return;
''','''        tlb_flush_one_mmuidx_locked(cpu, midx);
        return;
''',2)
rep('''        if (tlb_flush_entry_mask_locked(entry, page, mask)) {
            tlb_n_used_entries_dec(cpu, midx);
        }
        tlb_flush_vtlb_page_mask_locked(cpu, midx, page, mask);
''','''        tlb_flush_entry_mask_locked(entry, page, mask);
        tlb_flush_vtlb_page_mask_locked(d, page, mask);
''')
rep('''            tlb_flush_range_locked(cpu, mmu_idx, d.addr, d.len, d.bits);
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
''','''            tlb_flush_range_locked(cpu, mmu_idx, d.addr, d.len, d.bits);
        }
    }
    tlb_contexts_mark_stale_locked(cpu);
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
''')
rep('''        tb_jmp_cache_clear_page(cpu, d.addr);
''','''        tb_jmp_cache_clear_page(tb_jmp_cache_for(cpu, d.addr), d.addr);
''')

# dirty tracking
cut("/* This is a cross vCPU call (i.e. another vCPU resetting the flags of","/* Our TLB does not support large pages, so remember",r'''static void tlb_reset_dirty_table_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast,
                                         uintptr_t start, uintptr_t length)
{
    for (int i = 0; i < ARRAY_SIZE(desc->used); i++) {
        for (uint64_t used = desc->used[i]; used; used &= used - 1) {
            CPUTLBEntry *te =
                &fast->table[(i * 64 + ctz64(used)) << TLB_GROUP_BITS];

            for (int j = 0; j < 1 << TLB_GROUP_BITS; j++) {
                tlb_reset_dirty_range_locked(&te[j], start, length);
            }
        }
    }
    for (int i = 0; i < CPU_VTLB_SIZE; i++) {
        tlb_reset_dirty_range_locked(&desc->vtable[i], start, length);
    }
}

/* This is a cross vCPU call (i.e. another vCPU resetting the flags of
 * the target vCPU).
 * We must take tlb_c.lock to avoid racing with another vCPU update. The only
 * thing actually updated is the target TLB entry ->addr_write flags.
 */
void tlb_reset_dirty(CPUState *cpu, ram_addr_t start, ram_addr_t start1,
                     ram_addr_t length)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    uint16_t work;

    if (!cs || !tlb_writers_test(cpu, start, length)) {
        return;
    }

    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    tlb_writers_clear(cpu, start, length);
    for (work = cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        tlb_reset_dirty_table_locked(cpu->neg.tlb.d[i], &cpu->neg.tlb.f[i],
                                     start1, length);
    }
    for (int j = 0; j < TLB_NB_CTX; j++) {
        CPUTLBContext *ctx = &cs->ctx[j];

        if (!ctx->used || ctx->stale || ctx == cs->cur) {
            continue;
        }
        for (work = ctx->dirty; work != 0; work &= work - 1) {
            int i = ctz32(work);

            tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
                                         start1, length);
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
}

/* Called with tlb_c.lock held */
static inline void tlb_set_dirty1_locked(CPUTLBEntry *tlb_entry,
                                         CPUTLBEntryFull *full,
                                         vaddr addr, ram_addr_t ram_addr)
{
    if (tlb_entry->addr_write == (addr | TLB_NOTDIRTY) &&
        full->xlat_section + addr == ram_addr) {
        tlb_entry->addr_write = addr;
    }
}

/* update the TLB corresponding to virtual page vaddr
   so that it is no longer dirty */
static void tlb_set_dirty(CPUState *cpu, vaddr addr, ram_addr_t ram_addr)
{
    uint16_t work;

    assert_cpu_is_self(cpu);

    addr &= TARGET_PAGE_MASK;
    ram_addr &= TARGET_PAGE_MASK;
    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    tlb_writers_add(cpu, ram_addr);
    if (cpu_physical_memory_is_clean(ram_addr)) {
        /* Another vCPU has just found code there. */
        qemu_spin_unlock(&cpu->neg.tlb.c.lock);
        return;
    }
    for (work = cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);
        CPUTLBDesc *desc = cpu->neg.tlb.d[i];
        size_t index = tlb_index(cpu, i, addr);

        tlb_set_dirty1_locked(&cpu->neg.tlb.f[i].table[index],
                              &desc->fulltlb[index], addr, ram_addr);
        for (int k = 0; k < CPU_VTLB_SIZE; k++) {
            tlb_set_dirty1_locked(&desc->vtable[k], &desc->vfulltlb[k],
                                  addr, ram_addr);
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
}

''')
rep('''        tlb_set_dirty(cpu, mem_vaddr);
''','''        tlb_set_dirty(cpu, mem_vaddr, ram_addr);
''')

cut("/* Our TLB does not support large pages, so remember","static inline void tlb_set_compare(",r'''/* Our TLB does not support large pages, so remember the area covered by
   large pages and flush all of the large page if one of its pages is
   invalidated.  */
static void tlb_add_large_page(CPUTLBDesc *desc, vaddr addr, unsigned lg_size)
{
    vaddr lp_addr = desc->large_page_addr;
    vaddr lp_mask = ~(((vaddr)1 << lg_size) - 1);

    if (lg_size > TLB_LARGE_PAGE_BITS) {
        vaddr nr = addr >> TLB_HUGE_PAGE_BITS;

        if (lg_size > TLB_HUGE_PAGE_BITS) {
            desc->n_huge_pages = TLB_HUGE_PAGES + 1;
        } else if (!desc->n_huge_pages || !tlb_in_huge_page(desc, addr)) {
            if (desc->n_huge_pages < TLB_HUGE_PAGES) {
                desc->huge_page[desc->n_huge_pages] = nr;
            }
            desc->n_huge_pages++;
        }
        return;
    }

    if (lp_addr == (vaddr)-1) {
        /* No previous large page.  */
        lp_addr = addr;
    } else {
        /* Extend the existing region to include the new page.
           This is a compromise between unnecessary flushes and
           the cost of maintaining a full variable size TLB.  */
        lp_mask &= desc->large_page_mask;
        while (((lp_addr ^ addr) & lp_mask) != 0) {
            lp_mask <<= 1;
        }
    }
    desc->large_page_addr = lp_addr & lp_mask;
    desc->large_page_mask = lp_mask;
}

''')

# tlb_set_page_full
rep('''    CPUTLBDesc *desc = &tlb->d[mmu_idx];
    MemoryRegionSection *section;
''','''    CPUTLBDesc *desc = tlb->d[mmu_idx];
    CPUTLBContexts *cs = tlb->c.ctxs;
    MemoryRegionSection *section;
''')
rep('''    bool is_ram, is_romd;

    assert_cpu_is_self(cpu);
''','''    bool is_ram, is_romd, direct_write = false;

    assert_cpu_is_self(cpu);
''')
rep('''        tlb_add_large_page(cpu, mmu_idx, addr, sz);
''','''        tlb_add_large_page(desc, addr, full->lg_page_size);
''')
rep('''            } else if (cpu_physical_memory_is_clean(iotlb)) {
                write_flags |= TLB_NOTDIRTY;
            }
''','''            } else if (cpu_physical_memory_is_clean(iotlb)) {
                write_flags |= TLB_NOTDIRTY;
            } else {
                direct_write = true;
            }
''')
rep('''    index = tlb_index(cpu, mmu_idx, addr_page);
    te = tlb_entry(cpu, mmu_idx, addr_page);

    /*
     * Hold the TLB lock''','''    /* A table which loses many entries is too small. */
    if (unlikely(desc->n_evicted > tlb_n_entries(&tlb->f[mmu_idx]) / 2) &&
        tlb_n_entries(&tlb->f[mmu_idx]) < 1 << CPU_TLB_DYN_MAX_BITS) {
        tlb_mmu_grow(cpu, desc, &tlb->f[mmu_idx]);
    }

    index = tlb_index(cpu, mmu_idx, addr_page);
    te = tlb_entry(cpu, mmu_idx, addr_page);

    /*
     * Hold the TLB lock''')
rep('''    tlb->c.dirty |= 1 << mmu_idx;

    /* Make sure there's no cached translation for the new page.  */
    tlb_flush_vtlb_page_locked(cpu, mmu_idx, addr_page);
''','''    tlb->c.dirty |= 1 << mmu_idx;
    tlb_mark_used(desc, index);

    if (full->scope == TLB_SCOPE_CONTEXT) {
        cs->nonglobal |= (1 << mmu_idx) & ~cs->idxmap;
        if ((prot & PAGE_EXEC) && (addr_page >> 63)) {
            cs->nonglobal_code = true;
        }
    } else if (full->scope == TLB_SCOPE_GLOBAL && !(addr_page >> 63)) {
        cs->global_low = true;
    }

    if (direct_write) {
        /* Look again, now that tlb_reset_dirty() has to wait for us. */
        tlb_writers_init();
        tlb_writers_add(cpu, iotlb);
        if (unlikely(cpu_physical_memory_is_clean(iotlb))) {
            write_flags |= TLB_NOTDIRTY;
        }
    }

    /* Make sure there's no cached translation for the new page.  */
    tlb_flush_vtlb_page_mask_locked(desc, addr_page, -1);
''')
rep('''        desc->vfulltlb[vidx] = desc->fulltlb[index];
        tlb_n_used_entries_dec(cpu, mmu_idx);
''','''        desc->vfulltlb[vidx] = desc->fulltlb[index];
        desc->n_evicted++;
''')
rep('''    copy_tlb_helper_locked(te, &tn);
    tlb_n_used_entries_inc(cpu, mmu_idx);
''','''    copy_tlb_helper_locked(te, &tn);
''')
rep('''            copy_tlb_helper_locked(vtlb, &tmptlb);
            qemu_spin_unlock(&cpu->neg.tlb.c.lock);
''','''            copy_tlb_helper_locked(vtlb, &tmptlb);
            tlb_mark_used(cpu->neg.tlb.d[mmu_idx], index);
            qemu_spin_unlock(&cpu->neg.tlb.c.lock);
''')
import re
s=re.sub(r"tlb\.d\[([\w>-]+)\]\.",r"tlb.d[\1]->",s)
open(p,"w").write(s)

# ---------------------------------------------------------------- x86
R("target/i386/cpu.h",[
('''    if (!(env->features[FEAT_7_0_EBX] & CPUID_7_0_EBX_SMEP)) {
        reserved_bits |= CR4_SMEP_MASK;
    }
''','''    if (!(env->features[FEAT_1_ECX] & CPUID_EXT_PCID)) {
        reserved_bits |= CR4_PCIDE_MASK;
    }
    if (!(env->features[FEAT_7_0_EBX] & CPUID_7_0_EBX_SMEP)) {
        reserved_bits |= CR4_SMEP_MASK;
    }
'''),
])
R("target/i386/cpu.c",[
('''          CPUID_EXT_FMA | CPUID_EXT_X2APIC | CPUID_EXT_KERNEL_FEATURES)
''','''          CPUID_EXT_FMA | CPUID_EXT_X2APIC | CPUID_EXT_PCID | \\
          CPUID_EXT_KERNEL_FEATURES)
'''),
("CPUID_EXT_PDCM, CPUID_EXT_PCID, CPUID_EXT_DCA,","CPUID_EXT_PDCM, CPUID_EXT_DCA,"),
])
R("target/i386/helper.c",[
('''         CR4_SMEP_MASK | CR4_SMAP_MASK | CR4_LA57_MASK)) {
''','''         CR4_SMEP_MASK | CR4_SMAP_MASK | CR4_LA57_MASK | CR4_PCIDE_MASK)) {
'''),
])
R("target/i386/tcg/system/misc_helper.c",[
('''    case 3:
        if ((env->efer & MSR_EFER_LMA) &&
''','''    case 3:
        if ((env->cr[4] & CR4_PCIDE_MASK) && (env->efer & MSR_EFER_LMA)) {
            /* The top bit says that nothing needs to be flushed. */
            keep = t0 >> 63;
            t0 &= ~(1ULL << 63);
            tag = t0 & 0xfff;
        }
        if ((env->efer & MSR_EFER_LMA) &&
'''),
('''            t0 &= 0xffffffffUL;
        }
        cpu_x86_update_cr3(env, t0);
''','''            t0 &= 0xffffffffUL;
        }
        if ((env->cr[0] & CR0_PG_MASK) && !(env->hflags & HF_GUEST_MASK)) {
            env->cr[3] = t0;
            tlb_switch_context(env_cpu(env), tag, keep, X86_CR3_MMUIDX_BITS);
            break;
        }
        cpu_x86_update_cr3(env, t0);
'''),
('''void helper_write_crN(CPUX86State *env, int reg, target_ulong t0)
{
    switch (reg) {
''','''/*
 * The kernel mode indexes with SMAP only ever hold supervisor pages, which are
 * normally global: those survive a change of CR3.
 */
#define X86_CR3_MMUIDX_BITS ((1 << MMU_USER64_IDX) | (1 << MMU_USER32_IDX) | \\
                             (1 << MMU_KNOSMAP64_IDX) | (1 << MMU_KNOSMAP32_IDX))
#define X86_INVLPG_MMUIDX_BITS (X86_CR3_MMUIDX_BITS | \\
                                (1 << MMU_KSMAP64_IDX) | (1 << MMU_KSMAP32_IDX))

void helper_write_crN(CPUX86State *env, int reg, target_ulong t0)
{
    uint32_t tag = 0;
    bool keep = false;

    switch (reg) {
'''),
('''    tlb_flush_page(env_cpu(env), addr);
''','''    if (env->hflags & HF_GUEST_MASK) {
        tlb_flush_page(env_cpu(env), addr);
    } else {
        tlb_flush_page_context(env_cpu(env), addr, X86_INVLPG_MMUIDX_BITS);
    }
'''),
])
R("target/i386/tcg/system/excp_helper.c",[
('''    int prot;
    int page_size;
} TranslateResult;
''','''    int prot;
    int page_size;
    int scope;
} TranslateResult;
'''),
('''        page_size = 0x40000000;
        paddr = in->addr;
''','''        page_size = 0x40000000;
        pte = 0;
        paddr = in->addr;
'''),
('''    out->prot = prot;
    out->page_size = page_size;
    return true;

 do_fault_rsvd:
''','''    out->prot = prot;
    out->page_size = page_size;
    out->scope = (pte & PG_GLOBAL_MASK) && (env->cr[4] & CR4_PGE_MASK)
                 ? TLB_SCOPE_GLOBAL : TLB_SCOPE_CONTEXT;
    return true;

 do_fault_rsvd:
'''),
('''                err->stage2 = S2_GPA;
                return false;
            }
            return true;
''','''                err->stage2 = S2_GPA;
                return false;
            }
            out->scope = TLB_SCOPE_PHYS;
            return true;
'''),
('''    out->page_size = TARGET_PAGE_SIZE;
    return true;
''','''    out->page_size = TARGET_PAGE_SIZE;
    out->scope = mmu_idx == MMU_PHYS_IDX || mmu_idx == MMU_NESTED_IDX
                 ? TLB_SCOPE_PHYS : TLB_SCOPE_CONTEXT;
    return true;
'''),
('''        tlb_set_page_with_attrs(cs, addr & TARGET_PAGE_MASK,
                                out.paddr & TARGET_PAGE_MASK,
                                cpu_get_mem_attrs(env),
                                out.prot, mmu_idx, out.page_size);
        return true;
''','''        CPUTLBEntryFull full = {
            .phys_addr = out.paddr & TARGET_PAGE_MASK,
            .attrs = cpu_get_mem_attrs(env),
            .prot = out.prot,
            .lg_page_size = ctz64(out.page_size),
            .scope = out.scope,
        };

        tlb_set_page_full(cs, mmu_idx, addr & TARGET_PAGE_MASK, &full);
        return true;
'''),
])
