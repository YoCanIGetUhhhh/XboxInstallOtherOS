#!/usr/bin/env python3
"""evict.py <qemu-src> (after tiny.py): when the code buffer is full, throw away its oldest part instead of everything.

Up to now everything had to be translated again after that, which takes seconds.  The buffer has 64 regions; now the
blocks of the oldest two are taken out of all lists at once (about 10 ms), and the rest stays.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("evict.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("evict: %s OK" % path)


def between(path, first, last, new):
    """replace from @first up to, but not including, @last"""
    s = open(ROOT + path).read()
    if s.count(first) != 1:
        sys.exit("evict.py: %s: %d matches for:\n%s" % (path, s.count(first), first))
    i = s.index(first)
    j = s.index(last, i)
    open(ROOT + path, "w").write(s[:i] + new + s[j:])
    print("evict: %s OK" % path)


sub("tcg/region.c", [
("""struct tcg_region_blocks {
    TranslationBlock *first, *last, *before_last;
    size_t nb;
""", """enum {
    REGION_FREE,            /* or partly free: see hot_end */
    REGION_OPEN,            /* a thread adds blocks */
    REGION_FULL,
    REGION_EVICT,           /* its blocks are being removed */
    REGION_LOADING,         /* see store.c.inc */
};

struct tcg_region_blocks {
    TranslationBlock *first, *last, *before_last;
    size_t nb;
    int state;              /* protected by region.lock */
    uint32_t last_use;      /* region.clock when it was last given out */
    void *hot_end;          /* the free part, or NULL if it is empty */
    void *cold_start, *cold_end;
"""),
("""    size_t current; /* current region index */
    size_t agg_size_full; /* aggregate size of full regions */
""", """    uint32_t clock;
    int hot_share; /* of the size, in 1/64 */
"""),
("""static void tcg_region_blocks_reset_all(void)
{
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;

""", """static void tcg_region_blocks_reset(size_t i)
{
    {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;

"""),
("""    s->code_gen_buffer = start;
    s->code_gen_ptr = start;
    s->code_gen_buffer_size = end - start;
    s->cold_gen_highwater = end - TCG_HIGHWATER;
    s->cold_gen_ptr = start + QEMU_ALIGN_DOWN((size_t)(end - start) / 64 *
                                              TCG_HOT_SHARE, 4096);
    s->code_gen_highwater = s->cold_gen_ptr - TCG_HIGHWATER;
}
""", """    if (!rb->hot_end) {
        rb->hot_end = start;
        rb->cold_start = start + QEMU_ALIGN_DOWN((size_t)(end - start) / 64 *
                                                 region.hot_share, 4096);
        rb->cold_end = rb->cold_start;
    }
    s->region_nr = curr_region;
    s->code_gen_buffer = start;
    s->code_gen_ptr = rb->hot_end;
    s->code_gen_buffer_size = end - start;
    s->cold_gen_highwater = end - TCG_HIGHWATER;
    s->cold_gen_ptr = rb->cold_end;
    s->code_gen_highwater = rb->cold_start - TCG_HIGHWATER;
}

/* The next tcg_tb_alloc() will ask for a region. */
static void tcg_region_none(TCGContext *s)
{
    s->region_nr = -1;
    s->code_gen_buffer = NULL;
    s->code_gen_buffer_size = 0;
    s->code_gen_highwater = NULL;
    s->code_gen_ptr = (void *)16;
    s->cold_gen_ptr = NULL;
    s->cold_gen_highwater = NULL;
}
"""),
("""static void tcg_region_assign(TCGContext *s, size_t curr_region)
{
    void *start, *end;
""", """static void tcg_region_assign(TCGContext *s, size_t curr_region)
{
    struct tcg_region_blocks *rb = region_blocks + curr_region * blocks_size;
    void *start, *end;
"""),
("""    region.after_prologue = s->code_ptr;

    /* Recompute boundaries of the first region. */
    tcg_region_assign(s, 0);
""", """    region.after_prologue = QEMU_ALIGN_PTR_UP(s->code_ptr, 64);

    /* Each thread takes a region when it needs one. */
    ((struct tcg_region_blocks *)region_blocks)->hot_end = NULL;
    tcg_region_none(s);
"""),
])

between("tcg/region.c", "static bool tcg_region_alloc__locked(TCGContext *s)\n",
        "static size_t tcg_n_regions(size_t tb_size, unsigned max_cpus)\n",
"""/* The region of @s is full. */
static void tcg_region_close(TCGContext *s)
{
    struct tcg_region_blocks *rb = region_blocks + s->region_nr * blocks_size;
    size_t hot, cold;
    void *start, *end;

    tcg_region_bounds(s->region_nr, &start, &end);
    if (rb->last) {
        rb->hot_end = tcg_splitwx_to_rw(rb->last->tc.ptr) + rb->last->tc.size;
    }
    rb->cold_end = s->cold_gen_ptr;
    /* Divide the next one so that both parts are full at the same time. */
    hot = rb->hot_end - start;
    cold = rb->cold_end - rb->cold_start;
    if (hot + cold > region.size / 2) {
        size_t share = (64 * hot + (hot + cold) / 2) / (hot + cold);

        region.hot_share = MAX(16, MIN(share, 44));
    }
    qatomic_set(&rb->state, REGION_FULL);
}

/*
 * Request a new region once the one in use has filled up.
 * Returns true on error.
 */
bool tcg_region_alloc(TCGContext *s)
{
    struct tcg_region_blocks *rb = NULL;
    size_t r;

    qemu_mutex_lock(&region.lock);
    if (s->region_nr >= 0) {
        tcg_region_close(s);
    }
    tcg_region_none(s);
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *b = region_blocks + i * blocks_size;

        if (b->state == REGION_FREE && (!rb || b->hot_end)) {
            rb = b;
            r = i;
            if (b->hot_end) {
                /* First those which are partly full */
                break;
            }
        }
    }
    if (rb) {
        rb->last_use = ++region.clock;
        qatomic_set(&rb->state, REGION_OPEN);
        tcg_region_assign(s, r);
    }
    qemu_mutex_unlock(&region.lock);
    return !rb;
}

/* The first region of a thread: see tcg_region_none() */
void tcg_region_initial_alloc(TCGContext *s)
{
    tcg_region_none(s);
}

/* Call from a safe-work context */
void tcg_region_reset_all(void)
{
    unsigned int n_ctxs = qatomic_read(&tcg_cur_ctxs);

    qemu_mutex_lock(&region.lock);
    for (unsigned int i = 0; i < n_ctxs; i++) {
        tcg_region_none(qatomic_read(&tcg_ctxs[i]));
    }
    for (size_t i = 0; i < region.n; i++) {
        tcg_region_blocks_reset(i);
    }
    qemu_mutex_unlock(&region.lock);
}

/*
 * A region to be emptied: the one that was given out first, or -1.  The caller
 * takes its blocks out of all lists, waits until nobody uses them any more,
 * and calls tcg_region_free().
 */
int tcg_region_victim(void)
{
    struct tcg_region_blocks *rb = NULL;
    int r = -1;

    qemu_mutex_lock(&region.lock);
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *b = region_blocks + i * blocks_size;

        if (b->state == REGION_FULL &&
            (!rb || (int32_t)(b->last_use - rb->last_use) < 0)) {
            rb = b;
            r = i;
        }
    }
    if (rb) {
        qatomic_set(&rb->state, REGION_EVICT);
    }
    qemu_mutex_unlock(&region.lock);
    return r;
}

/* The first block of a region, and the range of references, see tb_to_ref() */
TranslationBlock *tcg_region_first(int r, uint32_t *start, uint32_t *end)
{
    struct tcg_region_blocks *rb = region_blocks + r * blocks_size;
    void *p, *q;

    tcg_region_bounds(r, &p, &q);
    *start = p - region.start_aligned;
    *end = q - region.start_aligned;
    return rb->first;
}

void tcg_region_free(int r)
{
    qemu_mutex_lock(&region.lock);
    tcg_region_blocks_reset(r);
    qemu_mutex_unlock(&region.lock);
}

size_t tcg_region_count(void)
{
    return region.n;
}

""")
s = open(ROOT + "tcg/region.c").read()
# tcg_n_regions
i = s.index("static size_t tcg_n_regions(size_t tb_size, unsigned max_cpus)\n")
j = s.index("\n}\n", i) + 3
s = s[:i] + """static size_t tcg_n_regions(size_t tb_size, unsigned max_cpus)
{
#ifdef CONFIG_USER_ONLY
    return 1;
#else
    /*
     * Each thread fills one at a time, and when none is left, the oldest are
     * emptied: they are small enough that this takes no more than 10 ms.
     */
    size_t size = MAX(2 * MiB, MIN(tb_size / 64, 8 * MiB));

    return MAX(tb_size / size, max_cpus);
#endif
}
""" + s[j:]
# tcg_code_size
i = s.index("size_t tcg_code_size(void)\n{")
j = s.index("\n}\n", i) + 3
s = s[:i] + """size_t tcg_code_size(void)
{
    size_t total = 0;

    qemu_mutex_lock(&region.lock);
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;
        TranslationBlock *tb = qatomic_read(&rb->last);

        if (tb) {
            void *start, *end;

            tcg_region_bounds(i, &start, &end);
            total += tcg_splitwx_to_rw(tb->tc.ptr) + tb->tc.size - start;
            total += (void *)(tb + 1) - rb->cold_start;
        }
    }
    qemu_mutex_unlock(&region.lock);
    return total;
}
""" + s[j:]
a = """    tcg_region_initial_alloc__locked(&tcg_init_ctx);
"""
assert s.count(a) == 1
s = s.replace(a, """    region.hot_share = TCG_HOT_SHARE;
    tcg_region_assign(&tcg_init_ctx, 0);
""")
open(ROOT + "tcg/region.c", "w").write(s)
print("evict: tcg/region.c OK")

s = open(ROOT + "tcg/tcg-internal.h").read()
import re
s, n = re.subn(r"#define TCG_HOT_SHARE +\d+\n", "#define TCG_HOT_SHARE 27\n", s)
assert n == 1
open(ROOT + "tcg/tcg-internal.h", "w").write(s)

sub("include/tcg/tcg.h", [
("""    void *cold_gen_ptr;
""", """    int region_nr;              /* the current region, or -1 */
    void *cold_gen_ptr;
"""),
("""void tcg_region_reset_all(void);
""", """void tcg_region_reset_all(void);
int tcg_region_victim(void);
TranslationBlock *tcg_region_first(int r, uint32_t *start, uint32_t *end);
void tcg_region_free(int r);
size_t tcg_region_count(void);
"""),
])
sub("accel/tcg/tb-context.h", [("""    unsigned tb_flush_count;
""", """    unsigned tb_flush_count;
    unsigned tb_evict_count;
""")])
sub("accel/tcg/internal-common.h", [("""TranslationBlock *tb_link_page(TranslationBlock *tb);
""", """TranslationBlock *tb_link_page(TranslationBlock *tb);
void tb_evict(CPUState *cpu);
""")])
sub("accel/tcg/translate-all.c", [("""        /* flush must be done */
        tb_flush(cpu);
""", """        /* no space left */
        tb_evict(cpu);
""")])
sub("accel/tcg/tb-maint.c", [
("""    /* list of TBs intersecting this ram page */
    uint32_t first_tb;
""", """    /* list of TBs intersecting this ram page */
    uint32_t first_tb;
    uint32_t evict_count;       /* see tb_evict_page() */
"""),
("""        g_assert(ptr_locked == 1 && dest->cflags & CF_INVALID);
        return;
""", """        g_assert(ptr_locked == 1);
        return;
"""),
("""static void do_tb_phys_invalidate(TranslationBlock *tb, bool rm_from_page_list)
{
""", """/* Remove all blocks in the range from the list of a page. */
static void tb_evict_page(uint32_t nr, uint32_t start, uint32_t end)
{
    static uint32_t none;
    PageDesc *pd = page_find(nr);
    uint32_t *pprev = &none;
    TranslationBlock *tb;
    int n;

    if (!pd || pd->evict_count == tb_ctx.tb_evict_count) {
        return;
    }
    page_lock(pd);
    pd->evict_count = tb_ctx.tb_evict_count;
    pprev = &pd->first_tb;
    TB_FOR_EACH_TAGGED(pd->first_tb, tb, n, page_next) {
        uint32_t ref = tb_to_ref(tb, 0);

        if (ref >= start && ref < end) {
            *pprev = tb->page_next[n];
        } else {
            pprev = &tb->page_next[n];
        }
    }
    if (!pd->first_tb) {
        tlb_unprotect_code((tb_page_addr_t)nr << TARGET_PAGE_BITS);
    }
    page_unlock(pd);
}

/* Remove all jumps from blocks in the range that go to the target of this. */
static void tb_evict_jump(TranslationBlock *orig, int n_orig,
                          uint32_t start, uint32_t end)
{
    uint32_t ref = qatomic_read(&orig->jmp_dest[n_orig]);
    TranslationBlock *dest = tb_from_ref(ref), *tb;
    uint32_t *pprev;
    int n;

    if (!dest || (ref & 1) || (ref >= start && ref < end)) {
        return;
    }
    qemu_spin_lock(&dest->jmp_lock);
    pprev = &dest->jmp_list_head;
    TB_FOR_EACH_JMP(dest, tb, n) {
        ref = tb_to_ref(tb, 0);
        if (ref >= start && ref < end) {
            *pprev = tb->jmp_list_next[n];
            /* This also tells tb_remove_from_jmp_list() that it is done. */
            qatomic_set(&tb->jmp_dest[n], 1);
        } else {
            pprev = &tb->jmp_list_next[n];
        }
    }
    qemu_spin_unlock(&dest->jmp_lock);
}

/*
 * Forget all blocks of a region.  No vCPU runs, but the main thread can be
 * invalidating blocks: those that it has taken out of the hash table are left
 * to it.
 */
static void tb_evict_region(int r)
{
    uint32_t start, end;
    TranslationBlock *first = tcg_region_first(r, &start, &end), *tb;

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
    for (tb = first; tb; tb = tb_from_ref(tb->next_ofs)) {
        TranslationBlock *orig;
        int n;

        if (tb->page_nr[0] != -1u) {
            tb_evict_page(tb->page_nr[0], start, end);
        }
        if (tb->page_nr[1] != -1u) {
            tb_evict_page(tb->page_nr[1], start, end);
        }
        tb_evict_jump(tb, 0, start, end);
        tb_evict_jump(tb, 1, start, end);

        qemu_spin_lock(&tb->jmp_lock);
        TB_FOR_EACH_JMP(tb, orig, n) {
            uint32_t ref = tb_to_ref(orig, 0);

            if (ref < start || ref >= end) {
                tb_reset_jump(orig, n);
            }
            qatomic_and(&orig->jmp_dest[n], 1);
        }
        tb->jmp_list_head = 0;
        qemu_spin_unlock(&tb->jmp_lock);
    }
}

static void do_tb_evict(CPUState *cpu, run_on_cpu_data count)
{
    int nr[2], n = 0, max = tcg_region_count() >= 8 ? 2 : 1;

    mmap_lock();
    if (tb_ctx.tb_evict_count != count.host_int) {
        /* Another vCPU has made space already. */
        mmap_unlock();
        return;
    }
    qatomic_inc(&tb_ctx.tb_evict_count);
    while (n < max && (nr[n] = tcg_region_victim()) >= 0) {
        n++;
    }
    if (n == 0) {
        mmap_unlock();
        do_tb_flush(cpu, RUN_ON_CPU_HOST_INT(tb_ctx.tb_flush_count));
        return;
    }
    CPU_FOREACH(cpu) {
        tcg_flush_jmp_cache(cpu);
    }
    for (int i = 0; i < n; i++) {
        tb_evict_region(nr[i]);
        /* tb_evict_page() handles a page once for each region. */
        qatomic_inc(&tb_ctx.tb_evict_count);
    }
    /* Until the main thread has no pointer to these blocks any more */
    synchronize_rcu();
    for (int i = 0; i < n; i++) {
        tcg_region_free(nr[i]);
    }
    mmap_unlock();
}

/* The code buffer is full. */
void tb_evict(CPUState *cpu)
{
    run_on_cpu_data count =
        RUN_ON_CPU_HOST_INT(qatomic_read(&tb_ctx.tb_evict_count));

    if (cpu_in_exclusive_context(cpu)) {
        do_tb_evict(cpu, count);
    } else {
        async_safe_run_on_cpu(cpu, do_tb_evict, count);
    }
}

static void do_tb_phys_invalidate(TranslationBlock *tb, bool rm_from_page_list)
{
"""),
])
