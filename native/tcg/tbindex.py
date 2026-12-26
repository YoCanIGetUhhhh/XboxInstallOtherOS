#!/usr/bin/env python3
"""tbindex.py <qemu-src> (after loop.py): find the block for an address in the generated code without a search tree.

QEMU keeps all blocks in balanced trees, sorted by the address of their code: with several 100,000 blocks, each new
block and each page fault costs about 20 cache misses.  The blocks of a region are created in order, so a table with
one entry for each 256 bytes of code and a link to the next block are enough.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("tbindex.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("tbindex: %s OK" % path)


sub("include/exec/translation-block.h", [("""    uint32_t page2_skip;
""", """    uint32_t page2_skip;

    /* The block with the next code in this region, see tcg_tb_insert() */
    uint32_t next_ofs;
""")])

s = open(ROOT + "tcg/region.c").read()


def cut(a, b, new):
    """replace from the start of a up to the start of b"""
    global s
    if s.count(a) != 1:
        sys.exit("tbindex.py: found %d times: %s" % (s.count(a), a))
    i = s.index(a)
    j = s.index(b, i)
    s = s[:i] + new + s[j:]


cut("struct tcg_region_tree {\n", "/*\n * We divide code_gen_buffer into", """/* The blocks of a region, in the order of their code */
struct tcg_region_blocks {
    TranslationBlock *first, *last, *before_last;
    size_t nb;
    /* padding to avoid false sharing is computed at run-time */
};

""")
cut("/*\n * This is an array of struct tcg_region_tree's, with padding.", "bool in_code_gen_buffer(const void *p)\n", """/*
 * This is an array of struct tcg_region_blocks, with padding.
 * We use void * to simplify the computation of region_blocks[i]; each
 * struct is found every blocks_size bytes.
 */
static void *region_blocks;
static size_t blocks_size;

/*
 * For each piece of the buffer, the first block with code in it: the position
 * of its struct in the buffer, or 0.
 */
#define TB_INDEX_BITS   8
static uint32_t *tb_index;

""")
cut("/* compare a pointer @ptr and a tb_tc @s */\n", "static void tcg_region_bounds(size_t curr_region, void **pstart, void **pend)\n", """static void tcg_region_blocks_init(void)
{
    blocks_size = ROUND_UP(sizeof(struct tcg_region_blocks),
                           qemu_dcache_linesize);
    region_blocks = qemu_memalign(qemu_dcache_linesize,
                                  region.n * blocks_size);
    memset(region_blocks, 0, region.n * blocks_size);
    tb_index = g_new0(uint32_t, (region.total_size >> TB_INDEX_BITS) + 1);
}

static inline uint32_t tb_to_ofs(TranslationBlock *tb)
{
    return (char *)tb - (char *)region.start_aligned;
}

static inline TranslationBlock *tb_from_ofs(uint32_t ofs)
{
    return ofs ? (void *)((char *)region.start_aligned + ofs) : NULL;
}

static struct tcg_region_blocks *tc_ptr_to_region_blocks(const void *p)
{
    size_t region_idx;

    if (p < region.start_aligned) {
        region_idx = 0;
    } else {
        ptrdiff_t offset = p - region.start_aligned;

        if (offset > region.stride * (region.n - 1)) {
            region_idx = region.n - 1;
        } else {
            region_idx = offset / region.stride;
        }
    }
    return region_blocks + region_idx * blocks_size;
}

/* Called by the thread that owns the region, right after the block is done. */
void tcg_tb_insert(TranslationBlock *tb)
{
    const char *code = tcg_splitwx_to_rw(tb->tc.ptr);
    struct tcg_region_blocks *rb = tc_ptr_to_region_blocks(code);
    size_t from = (code - (char *)region.start_aligned) >> TB_INDEX_BITS;
    size_t to = (code + tb->tc.size - 1 - (char *)region.start_aligned)
                >> TB_INDEX_BITS;

    tb->next_ofs = 0;
    tcg_debug_assert(!rb->last || rb->last->tc.ptr < tb->tc.ptr);
    smp_wmb();
    for (size_t i = from; i <= to; i++) {
        if (!tb_index[i]) {
            qatomic_set(&tb_index[i], tb_to_ofs(tb));
        }
    }
    if (rb->last) {
        qatomic_store_release(&rb->last->next_ofs, tb_to_ofs(tb));
    } else {
        rb->first = tb;
    }
    rb->before_last = rb->last;
    rb->last = tb;
    qatomic_set(&rb->nb, rb->nb + 1);
}

/* Only possible for the block that has just been inserted. */
void tcg_tb_remove(TranslationBlock *tb)
{
    const char *code = tcg_splitwx_to_rw(tb->tc.ptr);
    struct tcg_region_blocks *rb = tc_ptr_to_region_blocks(code);
    size_t from = (code - (char *)region.start_aligned) >> TB_INDEX_BITS;
    size_t to = (code + tb->tc.size - 1 - (char *)region.start_aligned)
                >> TB_INDEX_BITS;

    g_assert(rb->last == tb);
    for (size_t i = from; i <= to; i++) {
        if (tb_index[i] == tb_to_ofs(tb)) {
            qatomic_set(&tb_index[i], 0);
        }
    }
    rb->last = rb->before_last;
    rb->before_last = NULL;
    if (rb->last) {
        qatomic_set(&rb->last->next_ofs, 0);
    } else {
        rb->first = NULL;
    }
    qatomic_set(&rb->nb, rb->nb - 1);
}

/*
 * Find the TB 'tb' such that
 * tb->tc.ptr <= tc_ptr < tb->tc.ptr + tb->tc.size
 * Return NULL if not found.
 */
TranslationBlock *tcg_tb_lookup(uintptr_t tc_ptr)
{
    const char *p = (const char *)tc_ptr;
    TranslationBlock *tb;

    /*
     * Much like tcg_splitwx_to_rw, with no assert.  The pc may come from
     * a signal handler over which the caller has no control.
     */
    if (!in_code_gen_buffer(p)) {
        p -= tcg_splitwx_diff;
        if (!in_code_gen_buffer(p)) {
            return NULL;
        }
    }

    tb = tb_from_ofs(qatomic_load_acquire(
        &tb_index[(p - (char *)region.start_aligned) >> TB_INDEX_BITS]));
    while (tb) {
        size_t d = (const char *)tc_ptr - (const char *)tb->tc.ptr;

        if (d < tb->tc.size) {
            return tb;
        }
        if ((const char *)tc_ptr < (const char *)tb->tc.ptr) {
            return NULL;
        }
        tb = tb_from_ofs(qatomic_load_acquire(&tb->next_ofs));
    }
    return NULL;
}

void tcg_tb_foreach(GTraverseFunc func, gpointer user_data)
{
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;
        TranslationBlock *tb = qatomic_read(&rb->first);

        while (tb) {
            if (func(&tb->tc, tb, user_data)) {
                break;
            }
            tb = tb_from_ofs(qatomic_load_acquire(&tb->next_ofs));
        }
    }
}

size_t tcg_nb_tbs(void)
{
    size_t nb_tbs = 0;

    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;

        nb_tbs += qatomic_read(&rb->nb);
    }
    return nb_tbs;
}

/* Called while no other vCPU is running. */
static void tcg_region_blocks_reset_all(void)
{
    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;

        if (rb->first) {
            const char *start = tcg_splitwx_to_rw(rb->first->tc.ptr);
            const char *end = tcg_splitwx_to_rw(rb->last->tc.ptr);
            size_t from = (start - (char *)region.start_aligned)
                          >> TB_INDEX_BITS;
            size_t to = (end + rb->last->tc.size - (char *)region.start_aligned)
                        >> TB_INDEX_BITS;

            memset(&tb_index[from], 0, (to - from + 1) * sizeof(tb_index[0]));
        }
        memset(rb, 0, sizeof(*rb));
    }
}

""")
for a, b in (("    tcg_region_tree_reset_all();\n", "    tcg_region_blocks_reset_all();\n"),
             ("    tcg_region_trees_init();\n", "    tcg_region_blocks_init();\n"),
             ('#include "qemu/qtree.h"\n', "")):
    if s.count(a) != 1:
        sys.exit("tbindex.py: found %d times: %s" % (s.count(a), a))
    s = s.replace(a, b)
open(ROOT + "tcg/region.c", "w").write(s)
print("tbindex: tcg/region.c OK")
