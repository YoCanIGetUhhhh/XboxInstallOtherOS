#!/usr/bin/env python3
"""Step 5 (after compact.py): lookups do not touch the block headers; code pages are protected without searching whole TLBs."""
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

R("accel/tcg/tb-internal.h",[
("    MIN(14, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)","    MIN(12, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)"),
("    MIN_CONST(14, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)","    MIN_CONST(12, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)"),
])
R("include/hw/core/cpu.h",[("#define TLB_MAX_GROUPS      256\n","#define TLB_MAX_GROUPS      64\n")])

# ---- which TLB entries can write to a page
cut("accel/tcg/cputlb.c","/*\n * For each page of guest RAM, the vCPUs that may have a TLB entry which allows","CPUJumpCache *tlb_context_jc(",r'''/*
 * For each page of guest RAM, remember which TLB entries may allow direct
 * writes, so that tlb_reset_dirty() does not have to search for them:
 *
 *   bits 0..14   vCPUs, the last one stands for all others and stays set
 *   bit  15      there are more places than recorded
 *   bits 16..63  up to three places: the lowest bits of the virtual page
 *                number, enough for the index in any of the TLBs; +1, and
 *                zero if not in use
 *
 * A vCPU adds itself with its tlb_c.lock held.
 */
#define TLB_WRITER_CPUS   0x7fffull
#define TLB_WRITER_MORE   0x8000ull
QEMU_BUILD_BUG_ON(CPU_TLB_DYN_MAX_BITS > 15);

static uint64_t *tlb_writers;
static size_t tlb_writers_pages;

static inline uint64_t tlb_writers_bit(CPUState *cpu)
{
    return 1ull << MIN(cpu->cpu_index, 14);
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
        tlb_writers = g_new0(uint64_t, end >> TARGET_PAGE_BITS);
        qatomic_store_release(&tlb_writers_pages, end >> TARGET_PAGE_BITS);
        g_once_init_leave(&once, 1);
    }
}

/* Called with tlb_c.lock held.  Includes a full memory barrier. */
static inline void tlb_writers_add(CPUState *cpu, vaddr va, ram_addr_t addr)
{
    size_t page = addr >> TARGET_PAGE_BITS;
    uint64_t place = ((va >> TARGET_PAGE_BITS) & 0x7fff) + 1;
    uint64_t *p, old, new, seen;

    if (unlikely(page >= tlb_writers_pages)) {
        smp_mb();
        return;
    }
    p = &tlb_writers[page];
    old = qatomic_read(p);
    for (;;) {
        new = old | tlb_writers_bit(cpu);
        for (int shift = 16; ; shift += 16) {
            uint64_t x;

            if (shift == 64) {
                new |= TLB_WRITER_MORE;
                break;
            }
            x = (old >> shift) & 0xffff;
            if (x == place) {
                break;
            }
            if (x == 0) {
                new |= place << shift;
                break;
            }
        }
        if (new == old) {
            smp_mb();
            return;
        }
        seen = qatomic_cmpxchg(p, old, new);
        if (seen == old) {
            return;
        }
        old = seen;
    }
}

''')
cut("accel/tcg/cputlb.c","/* This is a cross vCPU call (i.e. another vCPU resetting the flags of","/* Called with tlb_c.lock held */\nstatic inline void tlb_set_dirty1_locked(",r'''/* The same if the entries can only be at some places. */
static void tlb_reset_dirty_places_locked(CPUTLBDesc *desc,
                                          CPUTLBDescFast *fast, uint64_t rec,
                                          uintptr_t start, uintptr_t length)
{
    size_t mask = tlb_n_entries(fast) - 1;

    for (rec >>= 16; rec; rec >>= 16) {
        tlb_reset_dirty_range_locked(&fast->table[((rec & 0xffff) - 1) & mask],
                                     start, length);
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
    size_t page = start >> TARGET_PAGE_BITS;
    size_t last = (start + length - 1) >> TARGET_PAGE_BITS;
    uint64_t bit = tlb_writers_bit(cpu);
    uint64_t rec = TLB_WRITER_MORE;
    bool all;
    uint16_t work;

    if (!cs) {
        return;
    }

    /*
     * Pairs with tlb_writers_add(): either that vCPU sees that the page is
     * clean, or else we see the bit and wait for the lock.
     */
    smp_mb();
    if (last < qatomic_load_acquire(&tlb_writers_pages)) {
        if (page == last) {
            rec = qatomic_read(&tlb_writers[page]);
            if (!(rec & bit)) {
                return;
            }
        } else {
            bool found = false;

            for (size_t i = page; i <= last && !found; i++) {
                found = qatomic_read(&tlb_writers[i]) & bit;
            }
            if (!found) {
                return;
            }
        }
    }

    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    if (last < tlb_writers_pages && cpu->cpu_index < 14) {
        for (size_t i = page; i <= last; i++) {
            uint64_t old = qatomic_read(&tlb_writers[i]), new, seen;

            while (old & bit) {
                /* The places are shared by all vCPUs. */
                new = old & ~bit;
                new = new & TLB_WRITER_CPUS ? new : 0;
                seen = qatomic_cmpxchg(&tlb_writers[i], old, new);
                if (seen == old) {
                    if (page == last) {
                        rec = old;
                    }
                    break;
                }
                old = seen;
            }
        }
    }
    all = rec & TLB_WRITER_MORE;

    for (work = cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        if (all) {
            tlb_reset_dirty_table_locked(cpu->neg.tlb.d[i],
                                         &cpu->neg.tlb.f[TLB_F(i)],
                                         start1, length);
        } else {
            tlb_reset_dirty_places_locked(cpu->neg.tlb.d[i],
                                          &cpu->neg.tlb.f[TLB_F(i)], rec,
                                          start1, length);
        }
    }
    for (int j = 0; j < TLB_NB_CTX; j++) {
        CPUTLBContext *ctx = &cs->ctx[j];

        if (!ctx->used || ctx->stale || ctx == cs->cur) {
            continue;
        }
        for (work = ctx->dirty; work != 0; work &= work - 1) {
            int i = ctz32(work);

            if (all) {
                tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
                                             start1, length);
            } else {
                tlb_reset_dirty_places_locked(&ctx->d[i], &ctx->f[i], rec,
                                              start1, length);
            }
        }
    }
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
}

''')
R("accel/tcg/cputlb.c",[
("    tlb_writers_add(cpu, ram_addr);\n    if (cpu_physical_memory_is_clean(ram_addr)) {\n","    tlb_writers_add(cpu, addr, ram_addr);\n    if (cpu_physical_memory_is_clean(ram_addr)) {\n"),
("        tlb_writers_add(cpu, iotlb);\n","        tlb_writers_add(cpu, addr_page, iotlb);\n"),
])

# ---- lookups
R("accel/tcg/tb-jmp-cache.h",[
("TranslationBlock *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc);\n","const void *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc);\n"),
])
R("accel/tcg/tb-jmp-cache.c",[
("TranslationBlock *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc)\n","/* Return the code of the block at @pc, or NULL. */\nconst void *tb_jc_lookup_l2(CPUState *cpu, int slot, vaddr pc)\n"),
("""    e1 = &jc->l1[tb_jc_l1_hash(pc)];
    e1->pc = pc;
    qatomic_set(&e1->code, code);
""","""    __builtin_prefetch(code);
    __builtin_prefetch(code + 64);

    e1 = &jc->l1[tb_jc_l1_hash(pc)];
    e1->pc = pc;
    qatomic_set(&e1->code, code);
"""),
("""    return tb_jc_code_to_tb(code);
}

void tb_jc_insert(""","""    return code;
}

void tb_jc_insert("""),
])
R("accel/tcg/cpu-exec.c",[
("""            tb = tb_jc_lookup_l2(cpu, slot, pc);
            if (tb) {
                return tb;
            }
""","""            code = tb_jc_lookup_l2(cpu, slot, pc);
            if (code) {
                return tb_jc_code_to_tb(code);
            }
"""),
("""    cpu_get_tb_cpu_state(env, &pc, &cs_base, &flags);

    cflags = curr_cflags(cpu);
    if (check_for_breakpoints(cpu, pc, &cflags)) {
        cpu_loop_exit(cpu);
    }
""","""    cpu_get_tb_cpu_state(env, &pc, &cs_base, &flags);

    cflags = curr_cflags(cpu);

    /* The usual case: it has only been pushed out of the first jump cache. */
    if (likely(cs_base == 0 && cflags == cpu->tcg_cflags &&
               QTAILQ_EMPTY(&cpu->breakpoints) &&
               !qemu_loglevel_mask(CPU_LOG_TB_CPU | CPU_LOG_EXEC))) {
        int slot = tb_jc_find(flags);

        if (likely(slot >= 0)) {
            const void *code = tb_jc_lookup_l2(cpu, slot, pc);

            if (likely(code)) {
                return code;
            }
        }
    }

    if (check_for_breakpoints(cpu, pc, &cflags)) {
        cpu_loop_exit(cpu);
    }
"""),
])
