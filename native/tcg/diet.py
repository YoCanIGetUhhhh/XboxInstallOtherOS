#!/usr/bin/env python3
"""diet.py <qemu-src> (after bigtlb.py): less memory for the engine's tables, and no end when there is none left.

On the Xbox the app may use 5 GB for everything.  When the hash table of the blocks wanted to grow from 32 to 64 MB
(with 32 MB in use for the old one at the same time) and there was no memory, QEMU ended itself.

  1. The hash table grows to 32 MB at most.  The lists in it get a little longer after that; it is only asked when a
     block is not in the jump cache.  If there is no memory for a larger one, the old one stays.
  2. The second level of the jump cache has 16384 sets instead of 32768 (512 KB instead of 1 MB for each address space
     and vCPU).  Without memory for a new jump cache, blocks are found in the hash table.
  3. The table of addresses only grows if there is memory for it.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("diet.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("diet: %s OK" % path)


sub("util/qht.c", [
("""static struct qht_map *qht_map_create(size_t n_buckets)
{
    struct qht_map *map;
    size_t i;

    map = g_malloc(sizeof(*map));
    map->n_buckets = n_buckets;
""", """/* A table does not grow by itself over this size: 32 MB */
#define QHT_GROW_MAX    ((size_t)1 << 19)

static struct qht_map *qht_map_try_create(size_t n_buckets)
{
    struct qht_map *map;
    size_t i;

    map = g_malloc(sizeof(*map));
    map->n_buckets = n_buckets;
"""),
("""    map->buckets = qemu_memalign(QHT_BUCKET_ALIGN,
                                 sizeof(*map->buckets) * n_buckets);
    for (i = 0; i < n_buckets; i++) {
        qht_head_init(map, &map->buckets[i]);
    }
    return map;
}
""", """    map->buckets = qemu_try_memalign(QHT_BUCKET_ALIGN,
                                     sizeof(*map->buckets) * n_buckets);
    if (!map->buckets) {
        g_free(map);
        return NULL;
    }
    for (i = 0; i < n_buckets; i++) {
        qht_head_init(map, &map->buckets[i]);
    }
    return map;
}

static struct qht_map *qht_map_create(size_t n_buckets)
{
    struct qht_map *map = qht_map_try_create(n_buckets);

    if (!map) {
        error_report("no memory for a table of %zu bytes",
                     sizeof(struct qht_bucket) * n_buckets);
        abort();
    }
    return map;
}
"""),
("""    return qatomic_read(&map->n_added_buckets) >
           map->n_added_buckets_threshold;
""", """    return qatomic_read(&map->n_added_buckets) >
           qatomic_read(&map->n_added_buckets_threshold);
"""),
("""        struct qht_map *new = qht_map_create(map->n_buckets * 2);

        qht_do_resize(ht, new);
""", """        struct qht_map *new = map->n_buckets < QHT_GROW_MAX
                              ? qht_map_try_create(map->n_buckets * 2) : NULL;

        if (new) {
            qht_do_resize(ht, new);
        } else {
            /* It works with longer lists, too.  Do not ask again. */
            qatomic_set(&map->n_added_buckets_threshold, SIZE_MAX);
        }
"""),
("""#include "qemu/rcu.h"
""", """#include "qemu/rcu.h"
#include "qemu/error-report.h"
"""),
])

sub("accel/tcg/tb-jmp-cache.h", [
("""#define TB_JC_L2_BITS    15     /* sets with two ways */
""", """#define TB_JC_L2_BITS    14     /* sets with two ways */
"""),
])

sub("accel/tcg/tb-jmp-cache.c", [
("""        jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
        if (!jc->link_page) {
            jc->link_page = g_malloc0(size);
        }
        cpu->tb_link_page[slot] = jc->link_page;
""", """        jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
        if (!jc->link_page) {
            jc->link_page = g_try_malloc0(size);
        }
        if (!jc->link_page) {
            jc->link_page = tb_link_none;
            return;
        }
        cpu->tb_link_page[slot] = jc->link_page;
"""),
("""    CPUJumpCache *jc = qemu_memalign(sizeof(jc->l1), sizeof(*jc));

""", """    CPUJumpCache *jc = qemu_try_memalign(sizeof(jc->l1), sizeof(*jc));

"""),
("""    assert(TARGET_PAGE_BITS == TB_JC_PAGE_SHIFT);

    tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
""", """    assert(TARGET_PAGE_BITS == TB_JC_PAGE_SHIFT);
    if (!jc) {
        return NULL;
    }

    tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
"""),
("""        tb_jc_none = tb_jc_new();
""", """        tb_jc_none = tb_jc_new();
        assert(tb_jc_none);
"""),
("""        jc = tb_jc_new();
        tlb_context_set_jc(cpu, slot, jc);
""", """        jc = tb_jc_new();
        if (!jc) {
            return;
        }
        tlb_context_set_jc(cpu, slot, jc);
"""),
])

sub("accel/tcg/cputlb.c", [
("""static void tlb_mmu_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
{
    QEMU_BUILD_BUG_ON((1 << CPU_TLB_DYN_MAX_BITS) >
                      (TLB_MAX_GROUPS << TLB_GROUP_BITS));

    fast->mask = (n - 1) << CPU_TLB_ENTRY_BITS;
    fast->table = g_new(CPUTLBEntry, n);
    desc->fulltlb = g_new(CPUTLBEntryFull, n);
    memset(fast->table, -1, sizeof_tlb(fast));
    memset(desc->used, 0, sizeof(desc->used));
}
""", """static bool tlb_mmu_try_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
{
    QEMU_BUILD_BUG_ON((1 << CPU_TLB_DYN_MAX_BITS) >
                      (TLB_MAX_GROUPS << TLB_GROUP_BITS));

    fast->mask = (n - 1) << CPU_TLB_ENTRY_BITS;
    fast->table = g_try_new(CPUTLBEntry, n);
    desc->fulltlb = g_try_new(CPUTLBEntryFull, n);
    if (!fast->table || !desc->fulltlb) {
        g_free(fast->table);
        g_free(desc->fulltlb);
        return false;
    }
    memset(fast->table, -1, sizeof_tlb(fast));
    memset(desc->used, 0, sizeof(desc->used));
    return true;
}

static void tlb_mmu_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
{
    if (!tlb_mmu_try_alloc(desc, fast, n)) {
        error_report("no memory for a table with %zu addresses", n);
        abort();
    }
}
"""),
("""    tlb_mmu_alloc(&tmp, &new, n * 2);
""", """    if (!tlb_mmu_try_alloc(&tmp, &new, n * 2)) {
        desc->n_evicted = 0;
        return;
    }
"""),
])
