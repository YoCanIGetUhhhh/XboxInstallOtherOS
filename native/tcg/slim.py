#!/usr/bin/env python3
"""slim.py <qemu-src> (after keep.py): less memory for the engine's tables.

With sixteen address spaces for each virtual CPU, the tables of the engine took 250 MB on a desktop with Firefox, and most of
it was not in use:

  1. Three quarters of the parts of the flat tables (see flat.py) had no entry any more.  Now the parts without entries
     are given back when there are many, and after that those of the programs that have not been running for the longest time.
     Before, the program that was about to run lost its entries in this case.
  2. The table of addresses of a program starts small again if another program takes its place.
  3. The second level of a jump cache starts with 32 KB and grows to 512 KB if it has to.
  4. Windows counts all memory that a program asks for, also what it never uses: the lists for jumps to other pages
     get theirs bit by bit.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, *want in pairs:
        n = s.count(old)
        if n != (want[0] if want else 1):
            sys.exit("slim.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("slim: %s OK" % path)


# ---------------------------------------------------------------------------------------------- 1. the flat tables
sub("accel/tcg/flat.c.inc", [
    ("""/*
 * After another program had an address space, its table does not keep more parts
 * than this if the tables of the virtual CPU have more than FLAT_BUDGET.
 */
#define FLAT_KEEP           32
#define FLAT_BUDGET         1024
/* With so many parts, a table starts again. */
#define FLAT_LIMIT          2048
""", """/* If the tables of a virtual CPU have more parts than this, some are given back: see tlb_flat_limit(). */
#define FLAT_BUDGET         1024
"""),
    ("""/* A table has reached FLAT_LIMIT. */
static bool flat_full;
""", """/* The number of parts of all tables of a virtual CPU */
static uint32_t flat_totals[256];

static inline uint32_t *flat_total(CPUState *cpu)
{
    return &flat_totals[cpu->cpu_index % ARRAY_SIZE(flat_totals)];
}
"""),
    ("    t->max_chunks = 2 * FLAT_LIMIT;\n", "    t->max_chunks = 2 * FLAT_BUDGET;\n"),
    ("""        if (t->nb_chunks > FLAT_LIMIT) {
            flat_full = true;
        }
""", ""),
    ("""    static uint32_t totals[256];
    uint32_t *total = &totals[cpu->cpu_index % ARRAY_SIZE(totals)];
""", """    uint32_t *total = flat_total(cpu);
""")])
s = open(ROOT + "accel/tcg/flat.c.inc").read()
i = s.index("/* All entries are flat_none().  Another address space comes")
j = s.index("\n}\n", i) + 3
s = s[:i] + """/* No entry of this part is in use. */
static bool flat_part_empty(const int64_t *e, int64_t k)
{
    int64_t first = flat_none(k), differ = 0;

    for (int i = 0; i < FLAT_CHUNK_PAGES; i += 128) {
        for (int j = i; j < i + 128; j++) {
            differ |= e[k + j] ^ (first - j * TARGET_PAGE_SIZE);
        }
        if (differ) {
            return false;
        }
    }
    return true;
}

/* Give back the parts without entries.  With the lock of the TLB: nobody else changes entries which are not in use. */
static void flat_sweep_locked(FlatTable *t)
{
    unsigned kept = 0;

    for (unsigned i = 0; i < t->nb_chunks; i++) {
        int64_t k = (int64_t)t->chunks[i] * FLAT_CHUNK_PAGES;

        if (flat_part_empty(t->e, k)) {
            flat_decommit(t->e + k);
        } else {
            t->chunks[kept++] = t->chunks[i];
        }
    }
    *t->total -= t->nb_chunks - kept;
    t->nb_chunks = kept;
}
""" + s[j:]
a = """static FlatTable *flat_table(const int64_t *e)
{
    for (unsigned i = 0; i < flat_nb_tables; i++) {
        if (flat_tables[i].e == e) {
            return &flat_tables[i];
        }
    }
    return NULL;
}

"""
if s.count(a) != 1:
    sys.exit("slim.py: flat_table() not found")
s = s.replace(a, "")
i = s.index("/* Too many parts have memory: forget all pages")
j = s.index("\n}\n", i) + 3
s = s[:i] + """/* The tables of this virtual CPU have many parts. */
static void tlb_flat_limit(CPUState *cpu);
""" + s[j:]
open(ROOT + "accel/tcg/flat.c.inc", "w").write(s)
print("slim: accel/tcg/flat.c.inc, parts OK")

sub("accel/tcg/cputlb.c", [
    ("""    if (unlikely(flat_full)) {
        tlb_flat_limit(cpu);
    }
""", """    if (unlikely(*flat_total(cpu) > FLAT_BUDGET)) {
        tlb_flat_limit(cpu);
    }
"""),
    ("""        if (tcg_flat && (idxmap & (1 << 2))) {
            flat_trim(cpu->neg.flat[1][0]);
            flat_trim(cpu->neg.flat[1][1]);
        }
        tlb_clear_jmp_cache(cpu, true);
""", """        if (fresh) {
            /* Another program: its table of addresses may be a small one. */
            for (work = idxmap; work != 0; work &= work - 1) {
                int i = ctz32(work);

                tlb_mmu_shrink(cpu, cpu->neg.tlb.d[i], &cpu->neg.tlb.f[TLB_F(i)]);
            }
        }
        tlb_clear_jmp_cache(cpu, true);
        for (uint32_t m = fresh ? tb_jc_private_slots : 0; m; m &= m - 1) {
            if (cpu->tb_jmp_cache[ctz32(m)] != tb_jc_none) {
                tb_jc_shrink(cpu->tb_jmp_cache[ctz32(m)]);
            }
        }
"""),
    ("""    next = tlb_find_context(cpu, tag, root, &keep, &empty);
""", """    next = tlb_find_context(cpu, tag, root, &keep, &empty);
    fresh = empty;
"""),
    ("""    bool empty = false;
    uint16_t work;

    assert_cpu_is_self(cpu);
    tcg_debug_assert(!cs->idxmap || cs->idxmap == idxmap);
""", """    bool empty = false, fresh;
    uint16_t work;

    assert_cpu_is_self(cpu);
    tcg_debug_assert(!cs->idxmap || cs->idxmap == idxmap);
"""),
    ("""/* The remembered pages of the stack are copies of entries of the TLB. */
""", """/* A small table in place of this one, which has no entries. */
static void tlb_mmu_shrink(CPUState *cpu, CPUTLBDesc *desc, CPUTLBDescFast *fast)
{
    CPUTLBDescFast old = *fast, new;
    CPUTLBDesc tmp;
    void *full = desc->fulltlb, *check = desc->check;

    if (tlb_n_entries(fast) <= 1 << CPU_TLB_DYN_DEFAULT_BITS ||
        !tlb_mmu_try_alloc(&tmp, &new, 1 << CPU_TLB_DYN_DEFAULT_BITS)) {
        return;
    }
    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    desc->fulltlb = tmp.fulltlb;
    desc->check = tmp.check;
    desc->n_evicted = 0;
    *fast = new;
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
    g_free(old.table);
    g_free(full);
    g_free(check);
}

/* The remembered pages of the stack are copies of entries of the TLB. */
"""),
    ("""static bool tlb_keep_on(CPUState *cpu)
{
""", """/* Too many parts of the flat tables have memory. */
static void tlb_flat_limit(CPUState *cpu)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBCommon *c = &cpu->neg.tlb.c;
    const uint32_t *total = flat_total(cpu);

    qemu_spin_lock(&c->lock);
    for (unsigned i = 0; i < flat_nb_tables; i++) {
        if (flat_tables[i].total == total) {
            flat_sweep_locked(&flat_tables[i]);
        }
    }
    qemu_spin_unlock(&c->lock);

    while (*total > FLAT_BUDGET * 3 / 4) {
        CPUTLBContext *old = NULL;

        for (int i = 0; i < tlb_nb_ctx; i++) {
            CPUTLBContext *ctx = &cs->ctx[i];

            if (ctx->used && ctx != cs->cur && ctx->dirty && (!old || ctx->last_used < old->last_used)) {
                old = ctx;
            }
        }
        if (!old) {
            /* Only the current one is left. */
            tlb_flush_by_mmuidx(cpu, 1 << 0 | 1 << 2 | 1 << 3);
        }
        qemu_spin_lock(&c->lock);
        for (uint16_t work = old ? old->dirty : 0; work != 0; work &= work - 1) {
            tlb_mmu_flush_locked(&old->d[ctz32(work)], &old->f[ctz32(work)]);
        }
        if (old) {
            old->dirty = 0;
        }
        for (unsigned i = 0; i < flat_nb_tables; i++) {
            FlatTable *t = &flat_tables[i];

            if (t->total == total && (!old || t->e == old->d[2].flat[0] || t->e == old->d[2].flat[1])) {
                flat_sweep_locked(t);
            }
        }
        qemu_spin_unlock(&c->lock);
        if (!old) {
            break;
        }
        for (uint16_t work = cs->idxmap; work != 0; work &= work - 1) {
            tlb_mmu_shrink(cpu, &old->d[ctz32(work)], &old->f[ctz32(work)]);
        }
    }
}

static bool tlb_keep_on(CPUState *cpu)
{
""")])

# ---------------------------------------------------------------------------------------------- 3. and 4. the jump caches
sub("accel/tcg/tb-jmp-cache.h", [
    ("""#define TB_JC_L2_BITS    14     /* sets with two ways */
""", """#define TB_JC_L2_BITS    14     /* sets with two ways, at most */
"""),
    ("""#define TB_JC_GROUPS     (1 << (TB_JC_L2_BITS - TB_JC_PAGE_BITS))
""", """#define TB_JC_GROUPS     (1 << (TB_JC_L2_BITS - TB_JC_PAGE_BITS))
#define TB_JC_GROUPS_MIN 8
"""),
    ("""typedef struct CPUJumpCache {
    TBJumpEntry l1[1 << TB_JC_L1_BITS];
    TBJumpEntry l2[1 << TB_JC_L2_BITS][2];
""", """/* The second level: 8, 32 or 128 groups of sets */
typedef struct TBJumpTable {
    struct rcu_head rcu;
    uint32_t mask;              /* number of groups - 1 */
    uint32_t replaced;          /* entries that others took the place of */
    /* groups with entries, one bit for each */
    uint64_t used[DIV_ROUND_UP(TB_JC_GROUPS, 64)];
    TBJumpEntry e[][2] QEMU_ALIGNED(64);
} TBJumpTable;

typedef struct CPUJumpCache {
    TBJumpEntry l1[1 << TB_JC_L1_BITS];
    /* Only the vCPU changes it.  Others look at it with the RCU lock. */
    TBJumpTable *l2;
"""),
    ("""    /* groups of l2 with entries, one bit for each */
    uint64_t used[DIV_ROUND_UP(TB_JC_GROUPS, 64)];
""", ""),
    ("""void tb_jc_clear(CPUJumpCache *jc);
""", """void tb_jc_clear(CPUJumpCache *jc);
/* The same as a new one: after tb_jc_clear() */
void tb_jc_shrink(CPUJumpCache *jc);
/* The first use of a part of link_page: from the handler for exceptions */
bool tb_link_first_use(uintptr_t addr);
"""),
    ("""#include "tcg/tcg.h"
""", """#include "tcg/tcg.h"
#include "qemu/rcu.h"
""")])

sub("accel/tcg/tb-jmp-cache.c", [
    ("""static inline uint32_t tb_jc_l2_hash(vaddr pc)
{
    uint32_t page = ((uint32_t)(pc >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
                    >> (32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS);

    return (page << TB_JC_PAGE_BITS) |
""", """/* The same as in tcg_out_goto_pc_miss() */
static inline uint32_t tb_jc_l2_hash(const TBJumpTable *t, vaddr pc)
{
    uint32_t page = ((uint32_t)(pc >> TARGET_PAGE_BITS) * TB_JC_HASH_MUL)
                    >> (32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS) & t->mask;

    return (page << TB_JC_PAGE_BITS) |
"""),
    ("""static uint64_t tb_link_none[TB_LINK_PAGES];
""", """static size_t tb_jc_table_size(uint32_t groups)
{
    return offsetof(TBJumpTable, e) + groups * (sizeof(TBJumpEntry[2]) << TB_JC_PAGE_BITS);
}

static TBJumpTable *tb_jc_table_new(uint32_t groups)
{
    TBJumpTable *t = qemu_try_memalign(64, tb_jc_table_size(groups));

    if (t) {
        memset(t, 0, offsetof(TBJumpTable, e));
        t->mask = groups - 1;
        tb_jc_fill_empty(t->e[0], groups * 2 << TB_JC_PAGE_BITS);
    }
    return t;
}

static void tb_jc_table_free(TBJumpTable *t)
{
    qemu_vfree(t);
}

/* A table with another size.  Called by the vCPU. */
static void tb_jc_resize(CPUJumpCache *jc, uint32_t groups)
{
    TBJumpTable *old = jc->l2, *new = tb_jc_table_new(groups);

    old->replaced = 0;
    if (!new) {
        return;
    }
    /* With more groups, the entries of a set are still in one set, or in two. */
    for (int i = 0; groups > old->mask + 1 && i <= old->mask; i++) {
        if (!((old->used[i / 64] >> (i % 64)) & 1)) {
            continue;
        }
        for (int j = 0; j < 1 << TB_JC_PAGE_BITS; j++) {
            for (int way = 0; way < 2; way++) {
                TBJumpEntry *o = &old->e[i << TB_JC_PAGE_BITS | j][way], *n;
                const void *code = qatomic_read(&o->code);
                uint32_t set;

                if (o->pc == -1 || code == tcg_code_gen_epilogue) {
                    continue;
                }
                set = tb_jc_l2_hash(new, o->pc);
                n = new->e[set];
                n += n->pc != -1;
                n->pc = o->pc;
                n->code = code;
                new->used[set >> (TB_JC_PAGE_BITS + 6)] |= 1ull << ((set >> TB_JC_PAGE_BITS) % 64);
            }
        }
    }
    qatomic_rcu_set(&jc->l2, new);
    /* Pairs with tb_jc_drop(): what has been removed from the old table meanwhile? */
    smp_mb();
    for (int i = 0; groups > old->mask + 1 && i <= old->mask; i++) {
        if (!((old->used[i / 64] >> (i % 64)) & 1)) {
            continue;
        }
        for (int j = 0; j < 1 << TB_JC_PAGE_BITS; j++) {
            for (int way = 0; way < 2; way++) {
                TBJumpEntry *o = &old->e[i << TB_JC_PAGE_BITS | j][way], *n;

                if (o->pc == -1 || qatomic_read(&o->code) != tcg_code_gen_epilogue) {
                    continue;
                }
                n = new->e[tb_jc_l2_hash(new, o->pc)];
                n += n->pc != o->pc;
                if (n->pc == o->pc) {
                    qatomic_set(&n->code, tcg_code_gen_epilogue);
                }
            }
        }
    }
    call_rcu(old, tb_jc_table_free, rcu);
}

void tb_jc_shrink(CPUJumpCache *jc)
{
    if (jc->l2->mask >= TB_JC_GROUPS_MIN) {
        tb_jc_resize(jc, TB_JC_GROUPS_MIN);
    }
}

static uint64_t tb_link_none[TB_LINK_PAGES];
"""),
    ("""void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc, tb_page_addr_t phys)
{
""", """/*
 * Windows counts all memory of a program, used or not.  So only addresses are
 * reserved, and the handler for exceptions gives memory to a part when it is
 * used for the first time.
 */
#ifdef _WIN32
#define TB_LINK_AREA    (256 * TB_LINK_PAGES * sizeof(uint64_t))
#define TB_LINK_PART    16384
static uintptr_t tb_link_area;

bool tb_link_first_use(uintptr_t addr)
{
    return addr - qatomic_read(&tb_link_area) < TB_LINK_AREA && tb_link_area &&
           VirtualAlloc((void *)(addr & -(uintptr_t)TB_LINK_PART), TB_LINK_PART, MEM_COMMIT, PAGE_READWRITE);
}

static void *tb_link_alloc(size_t size)
{
    static gsize once;
    static uint32_t n;
    uint32_t i;

    if (tcg_flat && g_once_init_enter(&once)) {
        qatomic_set(&tb_link_area, (uintptr_t)VirtualAlloc(NULL, TB_LINK_AREA, MEM_RESERVE, PAGE_READWRITE));
        g_once_init_leave(&once, 1);
    }
    if (!tcg_flat || !tb_link_area) {
        return NULL;
    }
    i = qatomic_fetch_inc(&n);
    return i < TB_LINK_AREA / size ? (void *)(tb_link_area + i * size) : NULL;
}
#else
bool tb_link_first_use(uintptr_t addr)
{
    return false;
}

static void *tb_link_alloc(size_t size)
{
    return NULL;
}
#endif

void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc, tb_page_addr_t phys)
{
"""),
    ("""        jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
        if (!jc->link_page) {
""", """        jc->link_page = tb_link_alloc(size);
        if (!jc->link_page) {
            jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
        }
        if (!jc->link_page) {
"""),
    ("""    if (!jc) {
        return NULL;
    }
""", """    if (!jc) {
        return NULL;
    }
    jc->l2 = tb_jc_table_new(tb_jc_none ? TB_JC_GROUPS_MIN : 1);
    if (!jc->l2) {
        qemu_vfree(jc);
        return NULL;
    }
"""),
    ("""    tb_jc_fill_empty(jc->l2[0], ARRAY_SIZE(jc->l2) * 2);
    memset(jc->pages, 0, sizeof(jc->pages));
    memset(jc->used, 0, sizeof(jc->used));
    jc->next_way = 0;
""", """    memset(jc->pages, 0, sizeof(jc->pages));
    jc->next_way = 0;
"""),
    ("""    TBJumpEntry *e1, *e2 = jc->l2[tb_jc_l2_hash(pc)];
""", """    TBJumpEntry *e1, *e2 = jc->l2->e[tb_jc_l2_hash(jc->l2, pc)];
"""),
    ("""    set = tb_jc_l2_hash(pc);
    jc->used[set >> (TB_JC_PAGE_BITS + 6)] |=
        1ull << ((set >> TB_JC_PAGE_BITS) % 64);
""", """    if (unlikely(jc->l2->replaced > jc->l2->mask << (TB_JC_PAGE_BITS - 3)) && jc->l2->mask < TB_JC_GROUPS - 1) {
        /* One entry for eight sets had to go: it is too small. */
        tb_jc_resize(jc, (jc->l2->mask + 1) * 4);
    }
    set = tb_jc_l2_hash(jc->l2, pc);
    jc->l2->used[set >> (TB_JC_PAGE_BITS + 6)] |=
        1ull << ((set >> TB_JC_PAGE_BITS) % 64);
"""),
    ("""    e2 = jc->l2[set];
""", """    e2 = jc->l2->e[set];
"""),
    ("""            e2 += jc->next_way++ & 1;
""", """            e2 += jc->next_way++ & 1;
            jc->l2->replaced++;
"""),
    ("""    int n = 0;

    tb_jc_clear_links(jc);
    for (int i = 0; i < ARRAY_SIZE(jc->used); i++) {
        n += ctpop64(jc->used[i]);
    }
""", """    TBJumpTable *t = jc->l2;
    int n = 0;

    tb_jc_clear_links(jc);
    for (int i = 0; i < ARRAY_SIZE(t->used); i++) {
        n += ctpop64(t->used[i]);
    }
"""),
    ("""    if (n > TB_JC_GROUPS / 2) {
        tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
        tb_jc_fill_empty(jc->l2[0], ARRAY_SIZE(jc->l2) * 2);
    } else {
        for (int i = 0; i < ARRAY_SIZE(jc->used); i++) {
            for (uint64_t used = jc->used[i]; used; used &= used - 1) {
                TBJumpEntry *e =
                    jc->l2[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS];
""", """    if (n > t->mask / 2) {
        tb_jc_fill_empty(jc->l1, ARRAY_SIZE(jc->l1));
        tb_jc_fill_empty(t->e[0], (t->mask + 1) * 2 << TB_JC_PAGE_BITS);
    } else {
        for (int i = 0; i < ARRAY_SIZE(t->used); i++) {
            for (uint64_t used = t->used[i]; used; used &= used - 1) {
                TBJumpEntry *e =
                    t->e[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS];
"""),
    ("""    memset(jc->pages, 0, sizeof(jc->pages));
    memset(jc->used, 0, sizeof(jc->used));
}
""", """    memset(jc->pages, 0, sizeof(jc->pages));
    memset(t->used, 0, sizeof(t->used));
    t->replaced = 0;
}
"""),
    ("""        TBJumpEntry *e = jc->l2[tb_jc_l2_hash(p) & -(1 << TB_JC_PAGE_BITS)];
""", """        TBJumpEntry *e = jc->l2->e[tb_jc_l2_hash(jc->l2, p) & -(1 << TB_JC_PAGE_BITS)];
"""),
    ("""    const uint32_t low = tb_jc_l2_hash(tb->pc) & ((1 << TB_JC_PAGE_BITS) - 1);

    if (jc == tb_jc_none) {
        return;
    }
    for (int i = 0; i < ARRAY_SIZE(jc->used); i++) {
        for (uint64_t used = qatomic_read(&jc->used[i]); used; used &= used - 1) {
            TBJumpEntry *e = jc->l2[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS | low];

            for (int j = 0; j < 2; j++) {
                if (qatomic_read(&e[j].code) == tb->tc.ptr) {
                    qatomic_set(&e[j].code, tcg_code_gen_epilogue);
                    smp_mb();
                    tb_jc_remove_l1(jc, qatomic_read(&e[j].pc));
                }
            }
        }
    }
}
""", """    const uint32_t low = tb_jc_l2_hash(tb_jc_none->l2, tb->pc);
    TBJumpTable *t, *now;

    if (jc == tb_jc_none) {
        return;
    }
    RCU_READ_LOCK_GUARD();
    for (now = qatomic_rcu_read(&jc->l2); ;) {
        t = now;
        for (int i = 0; i < ARRAY_SIZE(t->used); i++) {
            for (uint64_t used = qatomic_read(&t->used[i]); used; used &= used - 1) {
                TBJumpEntry *e = t->e[(i * 64 + ctz64(used)) << TB_JC_PAGE_BITS | low];

                for (int j = 0; j < 2; j++) {
                    if (qatomic_read(&e[j].code) == tb->tc.ptr) {
                        qatomic_set(&e[j].code, tcg_code_gen_epilogue);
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

/* Remove the entry with this address: also for another vCPU that is running. */
static void tb_jc_drop(CPUJumpCache *jc, vaddr pc, vaddr key)
{
    TBJumpTable *t, *now;

    RCU_READ_LOCK_GUARD();
    for (now = qatomic_rcu_read(&jc->l2); ;) {
        TBJumpEntry *e;

        t = now;
        e = t->e[tb_jc_l2_hash(t, pc)];
        for (int j = 0; j < 2; j++) {
            if (qatomic_read(&e[j].pc) == key) {
                qatomic_set(&e[j].code, tcg_code_gen_epilogue);
            }
        }
        /* Pairs with tb_jc_resize(), and with tb_jc_lookup_l2() */
        smp_mb();
        now = qatomic_rcu_read(&jc->l2);
        if (now == t) {
            break;
        }
    }
    tb_jc_remove_l1(jc, key);
}
"""),
    ("""            if (jc) {
                TBJumpEntry *e = jc->l2[tb_jc_l2_hash(tb->pc)];
                vaddr key = tb_jc_key(tb, tb->pc);

                for (int j = 0; j < 2; j++) {
                    if (qatomic_read(&e[j].pc) == key) {
                        qatomic_set(&e[j].code, tcg_code_gen_epilogue);
                    }
                }
                smp_mb();
                tb_jc_remove_l1(jc, key);
            }
""", """            if (jc) {
                tb_jc_drop(jc, tb->pc, tb_jc_key(tb, tb->pc));
            }
""")])

sub("tcg/i386/tcg-target.c.inc", [("""    tcg_out_shifti(s, SHIFT_SHR, e2, 32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS);
    tcg_out_shifti(s, SHIFT_SHL, e2, TB_JC_PAGE_BITS);
""", """    tcg_out_shifti(s, SHIFT_SHR, e2, 32 - TB_JC_L2_BITS + TB_JC_PAGE_BITS);
    /* t2 = jc->l2 */
    tcg_out_mov(s, TCG_TYPE_I64, t2, e1);
    tgen_arithi(s, ARITH_AND + P_REXW, t2,
                -(1 << (TB_JC_L1_BITS + TB_JC_ENTRY_BITS)), 0);
    tcg_out_ld(s, TCG_TYPE_PTR, t2, t2, offsetof(CPUJumpCache, l2));
    tcg_out_modrm_offset(s, OPC_ARITH_GvEv + (ARITH_AND << 3), e2, t2, offsetof(TBJumpTable, mask));
    tcg_out_shifti(s, SHIFT_SHL, e2, TB_JC_PAGE_BITS);
"""), ("""    /* + jc->l2 */
    tcg_out_mov(s, TCG_TYPE_I64, t, e1);
    tgen_arithi(s, ARITH_AND + P_REXW, t,
                -(1 << (TB_JC_L1_BITS + TB_JC_ENTRY_BITS)), 0);
    tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, e2, t, e2, 0,
                             offsetof(CPUJumpCache, l2));
""", """    /* + jc->l2->e */
    tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, e2, t2, e2, 0,
                             offsetof(TBJumpTable, e));
""")])

sub("accel/tcg/flat.c.inc", [("""    if (flat_first_use(addr)) {
        return true;
    }
""", """    if (flat_first_use(addr) || tb_link_first_use(addr)) {
        return true;
    }
""")])
