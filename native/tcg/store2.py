#!/usr/bin/env python3
"""store2.py <qemu-src> (after protect.py): finds more of the saved code.

The index of the saved blocks was a hash of their first 8 bytes, with up to 8 blocks for each hash.  But thousands of
functions begin with the same 8 bytes (they save the same registers), so many blocks were translated again after every
start although they were in the file.  Now an entry also has the size of the block and a part of the hash of all of its
code, which is enough to find the right one among hundreds.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("store2.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("store2: %s OK" % path)


sub("include/tcg/tcg.h", [
("""TranslationBlock *tcg_store_next(uint32_t h, uint32_t *pos);
""", """/* The longest code of the guest in a saved block */
#define TCG_STORE_MAX_SIZE  1024
/* The search for a block: tcg_store_walk(), then tcg_store_next() until it is the right one, or NULL */
typedef struct TCGStoreWalk {
    const uint8_t *code;
    unsigned avail;             /* size of @code */
    uint32_t h, pos;
    unsigned words;             /* @sum is known up to here */
    uint64_t key;               /* what the last block that was found should have */
    uint64_t sum[TCG_STORE_MAX_SIZE / 8 + 1];
} TCGStoreWalk;
void tcg_store_walk(TCGStoreWalk *w, uint32_t h, const void *code, unsigned avail);
TranslationBlock *tcg_store_next(TCGStoreWalk *w);
"""),
])

s = open(ROOT + "tcg/store.c.inc").read()


def rep(old, new):
    global s
    if s.count(old) != 1:
        sys.exit("store2.py: store.c.inc: expected 1 match, found %d for:\n%s" % (s.count(old), old))
    s = s.replace(old, new)


rep("0x3365726f74534254ull   /* TBStore3 */", "0x3465726f74534254ull   /* TBStore4 */")
rep("""    struct store_entry {
        uint32_t h;
        uint32_t ref;                       /* 0: free, or STORE_DELETED */
    } *index;
""", """    struct store_entry {
        uint32_t check;                     /* see store_check() */
        uint32_t ref;                       /* 0: free, or STORE_DELETED */
    } *index;
""")
i = s.index("uint64_t tcg_store_hash2(const void *code, unsigned size)\n{")
j = s.index("/* --- reading --- */")
new = """static inline uint64_t store_mix(uint64_t h, uint64_t w)
{
    h = (h ^ w) * 0x9e3779b97f4a7c15ull;
    return h ^ h >> 32;
}

/* The end of a hash: @h is for the complete words of @code */
static uint64_t store_hash_end(uint64_t h, const uint8_t *code, unsigned size)
{
    if (size & 7) {
        uint64_t w = 0;

        memcpy(&w, code + (size & ~7), size & 7);
        h = store_mix(h, w);
    }
    /* 0 is for blocks that cannot be used again. */
    return store_mix(h, size) | 1;
}

uint64_t tcg_store_hash2(const void *code, unsigned size)
{
    uint64_t h = 1, w;

    for (unsigned i = 0; i + 8 <= size; i += 8) {
        memcpy(&w, code + i, 8);
        h = store_mix(h, w);
    }
    return store_hash_end(h, code, size);
}

/*
 * An entry of the index has 10 bits of key1 (the others are its place), the
 * size of the guest's code (10 bits), and 12 bits of the hash of this code.
 */
static uint32_t store_check(uint32_t key1, unsigned size, uint64_t key)
{
    return (key1 & 0xffc00000) | (size - 1) << 12 | (key >> 20 & 0xfff);
}

void tcg_store_walk(TCGStoreWalk *w, uint32_t h, const void *code, unsigned avail)
{
    w->code = code;
    w->avail = avail;
    w->h = w->pos = h;
    w->words = 0;
    w->sum[0] = 1;
}

TranslationBlock *tcg_store_next(TCGStoreWalk *w)
{
    if (!qatomic_read(&store.index)) {
        return NULL;
    }
    for (;;) {
        struct store_entry *e = &store.index[w->pos++ & store.mask];
        uint32_t ref = qatomic_load_acquire(&e->ref);
        uint32_t check = qatomic_read(&e->check);
        unsigned size = (check >> 12 & 0x3ff) + 1;

        if (!ref) {
            return NULL;
        }
        if ((check ^ w->h) & 0xffc00000 || ref == STORE_DELETED || size > w->avail) {
            continue;
        }
        while (w->words < size / 8) {
            uint64_t v;

            memcpy(&v, w->code + w->words * 8, 8);
            w->sum[w->words + 1] = store_mix(w->sum[w->words], v);
            w->words++;
        }
        w->key = store_hash_end(w->sum[size / 8], w->code, size);
        if (check == store_check(w->h, size, w->key)) {
            return tb_from_ref(ref);
        }
    }
}

/*
 * The same code can be in more than one place at the same time, and each place
 * needs its own block.  But a program could generate it thousands of times.
 */
#define STORE_SAME_MAX  32

static void store_index_add(TranslationBlock *tb)
{
    uint32_t i = tb->key1, check = store_check(tb->key1, tb->size, tb->key);
    int same = 0;

    while (store.index[i & store.mask].ref > STORE_DELETED) {
        same += store.index[i & store.mask].check == check;
        i++;
    }
    if (same >= STORE_SAME_MAX) {
        tb->store_state = TB_STORE_NONE;
        return;
    }
    /* An entry that has been deleted can be read at the same time. */
    qatomic_set(&store.index[i & store.mask].check, check);
    qatomic_store_release(&store.index[i & store.mask].ref, tb_to_ref(tb, 0));
}

"""
k = s.index("static void store_index_remove(TranslationBlock *tb)")
s = s[:i] + new + s[k:]
open(ROOT + "tcg/store.c.inc", "w").write(s)
print("store2: tcg/store.c.inc OK")

sub("accel/tcg/translate-all.c", [
("""    uint32_t key1 = tb_store_key1(pc, cs_base, flags, cflags, host_pc);
    uint32_t pos = key1;
    unsigned avail = -(pc | TARGET_PAGE_MASK);
    TranslationBlock *tb, *existing_tb, *best = NULL;

 again:
    while ((tb = tcg_store_next(key1, &pos))) {
        if (qatomic_read(&tb->store_state) != TB_STORE_DORMANT ||
""", """    uint32_t key1 = tb_store_key1(pc, cs_base, flags, cflags, host_pc);
    TCGStoreWalk walk;
    TranslationBlock *tb, *existing_tb, *best = NULL;

 again:
    tcg_store_walk(&walk, key1, host_pc, -(pc | TARGET_PAGE_MASK));
    while ((tb = tcg_store_next(&walk))) {
        if (qatomic_read(&tb->store_state) != TB_STORE_DORMANT ||
"""),
("""            tb->cs_base != cs_base || tb->size > avail ||
            ((tb->pc ^ pc) & ~TARGET_PAGE_MASK) ||
            tb->key != tcg_store_hash2(host_pc, tb->size) ||
""", """            tb->cs_base != cs_base || tb->key != walk.key ||
            ((tb->pc ^ pc) & ~TARGET_PAGE_MASK) ||
"""),
("""            best = NULL;
            pos = key1;
            goto again;
""", """            best = NULL;
            goto again;
"""),
("""    uint8_t guest_code[256];
""", """    uint8_t guest_code[TCG_STORE_MAX_SIZE];
"""),
])
