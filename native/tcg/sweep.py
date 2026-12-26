#!/usr/bin/env python3
"""sweep.py <qemu-src> (after keep.py, store2.py, ccguess.py): space for translated code is made ahead of time, by a thread.

When the buffer was full, all virtual CPUs stopped, one of them took the blocks of the two oldest regions out of all lists
(30 to 40 ms), and all jump caches were empty after that.  A browser of 2026 fills the buffer while it starts, so this happened
two or three times per second.  Now a thread does it as soon as only one region is free, while the virtual CPUs go on: they
only come out of the generated code for a moment, and lose no other blocks from their jump caches.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("sweep.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("sweep: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Regions: how many are free, and which one is being emptied
# ---------------------------------------------------------------------------------------------------------------------
sub("include/tcg/tcg.h", [("""int tcg_region_victim(void);
""", """int tcg_region_victim(void);
/* So many regions have space, or can be emptied; and is this address in one that is being emptied? */
int tcg_region_spare(int *full);
bool tcg_region_leaving(const void *p);
/* Called when a thread has taken a region, and not many are left */
extern void (*tcg_region_low)(void);
#define TCG_REGION_SPARE 2
""")])
sub("tcg/region.c", [
("""bool tcg_region_alloc(TCGContext *s)
{
    struct tcg_region_blocks *rb = NULL;
    size_t r;
""", """void (*tcg_region_low)(void);

int tcg_region_spare(int *full)
{
    int n = 0, nb_full = 0;

    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *b = region_blocks + i * blocks_size;
        int state = qatomic_read(&b->state);

        n += state == REGION_FREE;
        nb_full += state == REGION_FULL || state == REGION_EVICT;
    }
    if (full) {
        *full = nb_full;
    }
    return n;
}

bool tcg_region_leaving(const void *p)
{
    return qatomic_read(&tc_ptr_to_region_blocks(p)->state) == REGION_EVICT;
}

bool tcg_region_alloc(TCGContext *s)
{
    struct tcg_region_blocks *rb = NULL;
    size_t r;
"""),
("""        tcg_region_assign(s, r);
    }
    qemu_mutex_unlock(&region.lock);
    return !rb;
""", """        tcg_region_assign(s, r);
    }
    qemu_mutex_unlock(&region.lock);
    if (tcg_region_low && tcg_region_spare(NULL) < TCG_REGION_SPARE) {
        tcg_region_low();
    }
    return !rb;
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# 2. Jump caches: all blocks of a region, from another thread
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/tb-jmp-cache.h", [("""void tb_jc_invalidate(TranslationBlock *tb);
""", """void tb_jc_invalidate(TranslationBlock *tb);
/* Remove all blocks with code in this area; they must be marked CF_INVALID already.  For a thread that is not a vCPU. */
void tb_jc_forget_area(const char *start, size_t size);
/* The same for the return addresses, called by the vCPU */
void tb_ras_forget_area(CPUState *cpu, const char *start, size_t size);
""")])
sub("accel/tcg/tb-jmp-cache.c", [("""void tb_ras_init(CPUState *cpu)
{
""", """static void tb_jc_forget_in(CPUJumpCache *jc, const char *start, size_t size)
{
    TBJumpTable *t, *now;

    for (now = qatomic_rcu_read(&jc->l2); ;) {
        t = now;
        for (int i = 0; i < ARRAY_SIZE(t->used); i++) {
            for (uint64_t used = qatomic_read(&t->used[i]); used; used &= used - 1) {
                TBJumpEntry *e = t->e[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS];

                for (int j = 0; j < 2 << TB_JC_PAGE_BITS; j++) {
                    const char *code = qatomic_read(&e[j].code);

                    if (unlikely((size_t)(code - start) < size)) {
                        /* The vCPU can write a new entry at the same time. */
                        qatomic_cmpxchg(&e[j].code, (const void *)code, tcg_code_gen_epilogue);
                        /* Pairs with tb_jc_lookup_l2() */
                        smp_mb();
                        tb_jc_remove_l1(jc, qatomic_read(&e[j].pc));
                    }
                }
            }
        }
        /* Pairs with tb_jc_resize() */
        smp_mb();
        now = qatomic_rcu_read(&jc->l2);
        if (now == t) {
            break;
        }
    }
}

void tb_jc_forget_area(const char *start, size_t size)
{
    CPUState *cpu;

    /* Pairs with tb_jc_insert(). */
    smp_mb();
    RCU_READ_LOCK_GUARD();
    CPU_FOREACH(cpu) {
        for (int i = 0; i < TB_JC_CONTEXTS; i++) {
            for (int slot = 0; slot < TB_JC_SLOTS; slot++) {
                CPUJumpCache *jc = tlb_context_jc(cpu, i, slot);

                if (jc && jc != tb_jc_none) {
                    tb_jc_forget_in(jc, start, size);
                }
            }
        }
    }
}

void tb_ras_forget_area(CPUState *cpu, const char *start, size_t size)
{
    for (uint64_t *p = cpu->neg.ras_sp; p < cpu->neg.ras_base; p += 2) {
        if ((size_t)((const char *)(uintptr_t)p[0] - start) < size) {
            p[0] = (uintptr_t)tcg_ras_drop;
            p[1] = TB_RAS_INVALID;
        }
    }
}

void tb_ras_init(CPUState *cpu)
{
""")])

# ---------------------------------------------------------------------------------------------------------------------
# 3. The thread
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/tb-maint.c", [
# Other threads invalidate blocks, too, when a device writes to memory.  To wait for them with RCU does not work here: a vCPU
# that waits for a lock of the guest stays in its loop as long as another vCPU waits for memory for its code.
("""void tb_htable_init(void)
{
    unsigned int mode = QHT_MODE_AUTO_RESIZE;

""", """/*
 * Threads that are not vCPUs hold it while they invalidate blocks: they can
 * still have a pointer to one that has just been taken out of all lists.
 */
static QemuMutex tb_outside_lock;

static void tb_wait_outside(void)
{
    qemu_mutex_lock(&tb_outside_lock);
    qemu_mutex_unlock(&tb_outside_lock);
}

void tb_htable_init(void)
{
    unsigned int mode = QHT_MODE_AUTO_RESIZE;

    qemu_mutex_init(&tb_outside_lock);
"""),
("""    struct page_collection *pages;
    tb_page_addr_t index, index_last;

    pages = page_collection_lock(start, last);
""", """    struct page_collection *pages;
    tb_page_addr_t index, index_last;
    bool outside = !current_cpu;

    if (outside) {
        qemu_mutex_lock(&tb_outside_lock);
    }
    pages = page_collection_lock(start, last);
"""),
("""        tb_invalidate_phys_page_range__locked(pages, pd,
                                              page_start, page_last, 0);
    }
    page_collection_unlock(pages);
}
""", """        tb_invalidate_phys_page_range__locked(pages, pd,
                                              page_start, page_last, 0);
    }
    page_collection_unlock(pages);
    if (outside) {
        qemu_mutex_unlock(&tb_outside_lock);
    }
}
"""),
("""    /* Until the main thread has no pointer to these blocks any more */
    synchronize_rcu();
    for (int i = 0; i < n; i++) {
        tcg_region_free(nr[i]);
""", """    tb_wait_outside();
    for (int i = 0; i < n; i++) {
        tcg_region_free(nr[i]);
"""),
# As soon as jmp_dest is zero, another vCPU can link the jump again and then jmp_list_next belongs to another list: the
# rest of this one was not looked at, and those jumps later went to code that was gone.  QEMU has that, too; there it needs
# two virtual CPUs in the same moment, but tb_supersede() does this to the blocks that run the most.
("""    TranslationBlock *tb;
    int n;

    qemu_spin_lock(&dest->jmp_lock);

    TB_FOR_EACH_JMP(dest, tb, n) {
        tb_reset_jump(tb, n);
        qatomic_and(&tb->jmp_dest[n], 1);
        /* No need to clear the list entry; setting the dest ptr is enough */
    }
""", """    TranslationBlock *tb;
    uint32_t next;
    int n;

    qemu_spin_lock(&dest->jmp_lock);

    for (next = dest->jmp_list_head; next; ) {
        n = next & 1;
        tb = tb_from_ref(next);
        /* As soon as jmp_dest is zero, another vCPU can put the jump in another list. */
        next = tb->jmp_list_next[n];
        tb_reset_jump(tb, n);
        qatomic_and(&tb->jmp_dest[n], 1);
    }
"""),
("""    if (!qht_remove(&tb_ctx.htable, tb, h)) {
        return;
    }
""", """    if (!qht_remove(&tb_ctx.htable, tb, h)) {
        if (tcg_region_leaving(tb)) {
            /*
             * tb_sweep_region() has taken it out, but there can still be ways
             * to it: whoever writes to code expects that there are none.
             */
            tb_jc_invalidate(tb);
            tb_jmp_unlink(tb);
        }
        return;
    }
"""),
("""#include "qemu/qtree.h"
""", """#include "qemu/qtree.h"
#include "qemu/main-loop.h"
"""),
("""/* flush all the translation blocks */
static void do_tb_flush(CPUState *cpu, run_on_cpu_data tb_flush_count)
{
    bool did_flush = false;

    mmap_lock();
""", """/* Held while a thread changes lists of blocks and is not a vCPU, see tb_sweep_region() */
static QemuMutex tb_sweep_lock;
static bool tb_sweep_started;

/* flush all the translation blocks */
static void do_tb_flush(CPUState *cpu, run_on_cpu_data tb_flush_count)
{
    bool did_flush = false, locked = qatomic_load_acquire(&tb_sweep_started);

    if (locked) {
        qemu_mutex_lock(&tb_sweep_lock);
    }
    mmap_lock();
    qemu_mutex_lock(&tb_outside_lock);
"""),
("""done:
    mmap_unlock();
    if (did_flush) {
        qemu_plugin_flush_cb();
    }
}
""", """done:
    qemu_mutex_unlock(&tb_outside_lock);
    mmap_unlock();
    if (locked) {
        qemu_mutex_unlock(&tb_sweep_lock);
    }
    if (did_flush) {
        qemu_plugin_flush_cb();
    }
}
"""),
("""    CPU_FOREACH(cpu) {
        tcg_flush_jmp_cache(cpu);
    }
    for (int i = 0; i < n; i++) {
        tb_evict_region(nr[i]);
""", """    if (locked) {
        qemu_mutex_lock(&tb_sweep_lock);
    }
    CPU_FOREACH(cpu) {
        tcg_flush_jmp_cache(cpu);
    }
    for (int i = 0; i < n; i++) {
        tb_evict_region(nr[i]);
"""),
("""    int nr[2], n = 0, max = tcg_region_count() >= 8 ? 2 : 1;
""", """    int nr[2], n = 0, max = tcg_region_count() >= 8 ? 2 : 1;
    bool locked = qatomic_load_acquire(&tb_sweep_started);
"""),
("""    for (int i = 0; i < n; i++) {
        tcg_region_free(nr[i]);
    }
    mmap_unlock();
""", """    for (int i = 0; i < n; i++) {
        tcg_region_free(nr[i]);
    }
    if (locked) {
        qemu_mutex_unlock(&tb_sweep_lock);
    }
    mmap_unlock();
"""),
("""/* The code buffer is full. */
void tb_evict(CPUState *cpu)
{
    run_on_cpu_data count =
        RUN_ON_CPU_HOST_INT(qatomic_read(&tb_ctx.tb_evict_count));

    if (cpu_in_exclusive_context(cpu)) {
""", """/*
 * The thread that makes space before it is needed.  It empties the oldest
 * region while all vCPUs go on:
 *
 *  1. The region is marked.  Blocks from the file (see store.c.inc) are not
 *     given out from it any more, and each vCPU has finished what it began.
 *  2. The blocks are marked as invalid, and taken out of the hash table and
 *     the jump caches, and all jumps from and to them are undone.  From now on
 *     there is no way to them, except for a vCPU which is still in one of them
 *     or returns to one.
 *  3. Each vCPU comes out of generated code, and forgets such returns.
 *  4. Only now they are taken off the lists of their pages: until then, writes
 *     to the code of a block that still runs were noticed.
 */
static struct {
    QemuMutex lock;
    QemuCond wake, ready, out;
    unsigned missing;           /* vCPUs which have not come out yet */
    unsigned emptied;           /* regions */
    bool asked;
    const char *start;          /* the code of the region */
    size_t size;
} tb_sweep;

static void tb_sweep_come_out(CPUState *cpu, run_on_cpu_data data)
{
    if (tb_sweep.size) {
        tb_ras_forget_area(cpu, tb_sweep.start, tb_sweep.size);
    }
    qemu_mutex_lock(&tb_sweep.lock);
    if (--tb_sweep.missing == 0) {
        qemu_cond_signal(&tb_sweep.out);
    }
    qemu_mutex_unlock(&tb_sweep.lock);
}

static void tb_sweep_wait_for_all(void)
{
    CPUState *cpu;

    WITH_RCU_READ_LOCK_GUARD() {
        tb_sweep.missing = 0;
        CPU_FOREACH(cpu) {
            tb_sweep.missing++;
        }
        CPU_FOREACH(cpu) {
            async_run_on_cpu(cpu, tb_sweep_come_out, RUN_ON_CPU_NULL);
        }
    }
    qemu_mutex_lock(&tb_sweep.lock);
    while (tb_sweep.missing) {
        qemu_cond_wait(&tb_sweep.out, &tb_sweep.lock);
    }
    qemu_mutex_unlock(&tb_sweep.lock);
}

/* Like tb_evict_jump(), while vCPUs run */
static void tb_sweep_jump(TranslationBlock *orig, int n_orig,
                          uint32_t start, uint32_t end)
{
    /* The lowest bit: no jump can be added any more. */
    uint32_t ref = qatomic_fetch_or(&orig->jmp_dest[n_orig], 1);
    TranslationBlock *dest = tb_from_ref(ref), *tb;
    uint32_t *pprev;
    int n;

    /* If it was set already, the jump is not in a list, or about to go. */
    if (!dest || (ref & 1) || (ref >= start && ref < end)) {
        return;
    }
    qemu_spin_lock(&dest->jmp_lock);
    pprev = &dest->jmp_list_head;
    TB_FOR_EACH_JMP(dest, tb, n) {
        ref = tb_to_ref(tb, 0);
        if (ref >= start && ref < end) {
            *pprev = tb->jmp_list_next[n];
            /* It can still run, and must not go there when @dest is gone. */
            tb_reset_jump(tb, n);
            /* This also tells tb_remove_from_jmp_list() that it is done. */
            qatomic_set(&tb->jmp_dest[n], 1);
        } else {
            pprev = &tb->jmp_list_next[n];
        }
    }
    qemu_spin_unlock(&dest->jmp_lock);
}

static void tb_sweep_region(int r)
{
    unsigned flushes = qatomic_read(&tb_ctx.tb_flush_count);
    uint32_t start, end;
    TranslationBlock *first = tcg_region_first(r, &start, &end), *tb;

    tb_sweep.size = 0;
    if (tcg_store_enabled) {
        tb_sweep_wait_for_all();
    }

    qemu_mutex_lock(&tb_sweep_lock);
    if (flushes != tb_ctx.tb_flush_count) {
        goto done;
    }
    rcu_read_lock();
    for (tb = first; tb; tb = tb_from_ref(tb->next_ofs)) {
        uint32_t cflags = tb_cflags(tb);

        if (tb->page_nr[0] == -1u || (cflags & CF_INVALID)) {
            continue;
        }
        qemu_spin_lock(&tb->jmp_lock);
        qatomic_set(&tb->cflags, tb->cflags | CF_INVALID);
        qemu_spin_unlock(&tb->jmp_lock);
        qht_remove(&tb_ctx.htable, tb,
                   tb_hash_func(tb_page_addr0(tb), cflags & CF_PCREL ? 0 : tb->pc,
                                tb->flags, tb->cs_base, cflags));
    }
    tb_sweep.start = tcg_splitwx_to_rx(tcg_tb_base + start);
    tb_sweep.size = end - start;
    tb_jc_forget_area(tb_sweep.start, tb_sweep.size);
    for (tb = first; tb; tb = tb_from_ref(tb->next_ofs)) {
        tb_sweep_jump(tb, 0, start, end);
        tb_sweep_jump(tb, 1, start, end);
        tb_jmp_unlink(tb);
    }
    rcu_read_unlock();
    qemu_mutex_unlock(&tb_sweep_lock);

    tb_sweep_wait_for_all();
    tb_wait_outside();

    qemu_mutex_lock(&tb_sweep_lock);
    if (flushes != tb_ctx.tb_flush_count) {
        goto done;
    }
    /* tb_evict_page() handles a page once for each region. */
    qatomic_inc(&tb_ctx.tb_evict_count);
    WITH_RCU_READ_LOCK_GUARD() {
        for (tb = first; tb; tb = tb_from_ref(tb->next_ofs)) {
            if (tb->page_nr[0] != -1u) {
                tb_evict_page(tb->page_nr[0], start, end);
            }
            if (tb->page_nr[1] != -1u) {
                tb_evict_page(tb->page_nr[1], start, end);
            }
        }
    }
    /* Whoever finds a block in the list of a page keeps the page locked. */
    tcg_region_free(r);
 done:
    qemu_mutex_unlock(&tb_sweep_lock);
}

static void *tb_sweep_thread(void *opaque)
{
    rcu_register_thread();
    for (;;) {
        int r;

        qemu_mutex_lock(&tb_sweep.lock);
        while (!tb_sweep.asked) {
            qemu_cond_wait(&tb_sweep.wake, &tb_sweep.lock);
        }
        tb_sweep.asked = false;
        qemu_mutex_unlock(&tb_sweep.lock);

        while (tcg_region_spare(NULL) < TCG_REGION_SPARE &&
               (r = tcg_region_victim()) >= 0) {
            tb_sweep_region(r);
            qemu_mutex_lock(&tb_sweep.lock);
            tb_sweep.emptied++;
            qemu_cond_broadcast(&tb_sweep.ready);
            qemu_mutex_unlock(&tb_sweep.lock);
        }
    }
    return NULL;
}

/* Called by a vCPU that has taken a region: not many are left. */
static void tb_sweep_wake(void)
{
    qemu_mutex_lock(&tb_sweep.lock);
    tb_sweep.asked = true;
    qemu_cond_signal(&tb_sweep.wake);
    qemu_mutex_unlock(&tb_sweep.lock);
}

/* Before the first block is translated */
void tb_sweep_start(void)
{
    static QemuThread thread;
    const char *e = getenv("UWP_SWEEP");

    if (tb_sweep_started || tcg_region_count() < 16 || (e && *e == '0')) {
        return;
    }
    qemu_mutex_init(&tb_sweep_lock);
    qemu_mutex_init(&tb_sweep.lock);
    qemu_cond_init(&tb_sweep.wake);
    qemu_cond_init(&tb_sweep.ready);
    qemu_cond_init(&tb_sweep.out);
    qemu_thread_create(&thread, "sweep", tb_sweep_thread, NULL, QEMU_THREAD_DETACHED);
    qatomic_store_release(&tb_sweep_started, true);
    tcg_region_low = tb_sweep_wake;
}

/*
 * The thread was not fast enough: wait for it, but only for a moment, because
 * it can be waiting for this vCPU to come out.
 */
static void tb_sweep_wait(CPUState *cpu, run_on_cpu_data emptied)
{
    bql_unlock();
    qemu_mutex_lock(&tb_sweep.lock);
    if (tb_sweep.emptied == emptied.host_int && !tcg_region_spare(NULL)) {
        qemu_cond_timedwait(&tb_sweep.ready, &tb_sweep.lock, 2);
    }
    qemu_mutex_unlock(&tb_sweep.lock);
    bql_lock();
}

/* The code buffer is full. */
void tb_evict(CPUState *cpu)
{
    run_on_cpu_data count =
        RUN_ON_CPU_HOST_INT(qatomic_read(&tb_ctx.tb_evict_count));

    if (tb_sweep_started && !cpu_in_exclusive_context(cpu)) {
        int full;

        tcg_region_spare(&full);
        if (full) {
            tb_sweep_wake();
            async_run_on_cpu(cpu, tb_sweep_wait, RUN_ON_CPU_HOST_INT(qatomic_read(&tb_sweep.emptied)));
            return;
        }
    }
    if (cpu_in_exclusive_context(cpu)) {
"""),
])
sub("accel/tcg/internal-common.h", [("""void tb_evict(CPUState *cpu);
""", """void tb_evict(CPUState *cpu);
void tb_sweep_start(void);
""")])
sub("accel/tcg/translate-all.c", [
("""        tcg_store_start(id);
    }
}
""", """        tcg_store_start(id);
        tb_sweep_start();
    }
}
"""),
# blocks from the file: none from a region that is being emptied
("""                            TB_STORE_ACTIVE) != TB_STORE_DORMANT) {
            best = NULL;
            goto again;
        }
""", """                            TB_STORE_ACTIVE) != TB_STORE_DORMANT) {
            best = NULL;
            goto again;
        }
        /* See tb_sweep_region() */
        smp_mb();
        if (unlikely(tcg_region_leaving(tb))) {
            qatomic_set(&tb->store_state, TB_STORE_NONE);
            best = NULL;
            goto again;
        }
"""),
])
