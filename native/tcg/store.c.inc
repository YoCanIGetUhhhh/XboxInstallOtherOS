/*
 * store.c.inc - keep the generated code in a file, for the next start of the program
 *
 * Everything that happens for the first time after a start of the guest needs blocks to be translated, which takes more
 * than a third of the time.  But mostly it is the same code as the last time.
 *
 * The file is a copy of the code buffer.  Generated code has no addresses of anything outside of the buffer (functions
 * are called by way of a table), so it can be used at once when it is in the same place in the buffer.  The blocks are
 * "dormant" then: before tb_gen_code() translates something, it looks for a dormant block that was made from the same
 * bytes, with the same flags.  Its links to other blocks are reset, and it is a normal block from now on.
 *
 * The unit is a region.  A thread loads the regions, and later writes what is new, every few seconds, because this
 * program can be closed at any time.  All data in the file has checksums.
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#include "qemu/thread.h"
#include "qemu/timer.h"
#include "qemu/rcu.h"
#include "qemu/notify.h"
#include "system/runstate.h"
#include "host/cpuinfo.h"
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/stat.h>
#endif

#define STORE_MAGIC     0x3365726f74534254ull   /* TBStore3 */
#define STORE_DATA      (128 * KiB)             /* where the code buffer begins in the file */
#define STORE_REGIONS   256
/* The file does not get larger than this, also when the buffer is: the rest of the buffer is not saved. */
#define STORE_BYTES     (512 * (size_t)MiB)
#define STORE_EXTERNS   4096
#define STORE_DELETED   1
/* If the program ended so many times within the first seconds, begin with a new file. */
#define STORE_FAILURES  3
#define STORE_PROBATION 40

/* A region in the file.  Positions are offsets from the start of the buffer. */
struct store_region {
    uint64_t hot_hash, cold_hash;
    uint64_t hot_tail;                      /* code can end anywhere: its last 0 to 7 bytes, not in hot_hash */
    uint32_t hot_end, cold_start, cold_end;
    uint32_t first, last;                   /* blocks */
    uint32_t nb;
    uint32_t used;                          /* how many of them were used, less for each start since then */
    uint32_t valid;
};

struct store_header {
    uint64_t magic;
    uint64_t id;                            /* the program and the kind of CPU */
    uint64_t size, stride;
    uint64_t prologue_hash;
    uint32_t prologue_end;
    uint32_t nb_regions;
    uint32_t nb_externs;
    uint32_t failures;                      /* starts since the last one that went well */
    uint32_t jc_private;
    uint32_t jc_flags[32];
    struct store_region regions[STORE_REGIONS];
    int64_t externs[STORE_EXTERNS];         /* relative to tcg_gen_code() */
    uint64_t hash;                          /* of everything before */
};
QEMU_BUILD_BUG_ON(sizeof(struct store_header) > STORE_DATA);

bool tcg_store_enabled;
unsigned tcg_store_hits, tcg_store_misses;

static struct {
    FILE *file;
    struct store_header *h;
    /* Protects the index, and regions which are being copied, against being emptied */
    QemuMutex lock;
    QemuCond cond;
    QemuThread thread;
    bool quit;
    bool header_changed;
    /* The dormant blocks, by a hash */
    struct store_entry {
        uint32_t h;
        uint32_t ref;                       /* 0: free, or STORE_DELETED */
    } *index;
    uint32_t mask;
    struct {
        uint32_t gen;                       /* of the data in the file */
        uint32_t last_used;                 /* what @used was in the file */
    } regions[STORE_REGIONS];
    void *copy;
    uint32_t nb_loaded;
} store;

/* In accel/tcg/tb-jmp-cache.c: they are parts of generated code */
extern uint32_t tb_jc_flags[32];
extern uint32_t tb_jc_private_slots;

static uint64_t store_hash(uint64_t h, const void *p, size_t size)
{
    const uint64_t *w = p;

    for (size_t i = 0; i < size / 8; i++) {
        h = (h ^ w[i]) * 0x9e3779b97f4a7c15ull;
        h ^= h >> 32;
    }
    return h;
}

static uint64_t store_tail(const void *p, size_t size)
{
    uint64_t w = 0;

    memcpy(&w, p + (size & ~7), size & 7);
    return w;
}

static uint64_t store_header_hash(const struct store_header *h)
{
    return store_hash(1, h, offsetof(struct store_header, hash));
}

#ifdef _WIN32
/* The start of this DLL, from the linker */
extern const IMAGE_DOS_HEADER __ImageBase;
#endif

/* Which program is this? */
static uint64_t store_program_id(uint64_t id)
{
    static const char build[] __attribute__((aligned(8))) = __DATE__ " " __TIME__ "       ";
    uint64_t w[3] = { id, cpuinfo, sizeof(TranslationBlock) };
#ifdef _WIN32
    const IMAGE_NT_HEADERS *nt = (const void *)((const char *)&__ImageBase + __ImageBase.e_lfanew);

    id = nt->FileHeader.TimeDateStamp | (uint64_t)nt->OptionalHeader.SizeOfImage << 32;
    id = (id ^ nt->OptionalHeader.CheckSum) * 0x9e3779b97f4a7c15ull;
#else
    struct stat st;

    if (stat("/proc/self/exe", &st) == 0) {
        id = st.st_size ^ (uint64_t)st.st_mtime << 32 ^ st.st_mtim.tv_nsec;
    }
#endif
    return store_hash(store_hash(id, w, sizeof(w)), build, sizeof(build) & ~7);
}

/* --- the index --- */

uint32_t tcg_store_hash1(uint64_t a, uint64_t b, const void *code, unsigned avail)
{
    uint64_t c = 0;

    memcpy(&c, code, MIN(avail, 8));
    a = (a ^ c) * 0x9e3779b97f4a7c15ull;
    a = (a ^ (a >> 32) ^ b) * 0x9e3779b97f4a7c15ull;
    return a >> 32;
}

uint64_t tcg_store_hash2(const void *code, unsigned size)
{
    uint64_t h = size, w;

    for (; size >= 8; size -= 8, code += 8) {
        memcpy(&w, code, 8);
        h = (h ^ w) * 0x9e3779b97f4a7c15ull;
        h ^= h >> 32;
    }
    if (size) {
        w = 0;
        memcpy(&w, code, size);
        h = (h ^ w) * 0x9e3779b97f4a7c15ull;
        h ^= h >> 32;
    }
    /* 0 is for blocks that cannot be used again. */
    return h | 1;
}

/* The next block with the hash @h; start with *@pos = @h */
TranslationBlock *tcg_store_next(uint32_t h, uint32_t *pos)
{
    if (!qatomic_read(&store.index)) {
        return NULL;
    }
    for (;;) {
        struct store_entry *e = &store.index[(*pos)++ & store.mask];
        uint32_t ref = qatomic_load_acquire(&e->ref);

        if (!ref) {
            return NULL;
        }
        if (e->h == h && ref != STORE_DELETED) {
            return tb_from_ref(ref);
        }
    }
}

/*
 * Code that a program has generated can be nearly the same many times.  It is
 * not worth to look at more than a few of them, see tcg_store_next().
 */
#define STORE_SAME_MAX  8

static void store_index_add(TranslationBlock *tb)
{
    uint32_t i = tb->key1;
    int same = 0;

    while (store.index[i & store.mask].ref > STORE_DELETED) {
        same += store.index[i & store.mask].h == tb->key1;
        i++;
    }
    if (same >= STORE_SAME_MAX) {
        tb->store_state = TB_STORE_NONE;
        return;
    }
    /* An entry that has been deleted can be read at the same time. */
    qatomic_set(&store.index[i & store.mask].h, tb->key1);
    qatomic_store_release(&store.index[i & store.mask].ref, tb_to_ref(tb, 0));
}

static void store_index_remove(TranslationBlock *tb)
{
    uint32_t ref = tb_to_ref(tb, 0);

    for (uint32_t i = tb->key1;; i++) {
        struct store_entry *e = &store.index[i & store.mask];

        if (!e->ref) {
            return;
        }
        if (e->ref == ref) {
            qatomic_set(&e->ref, STORE_DELETED);
            return;
        }
    }
}

/* All blocks of a region go, with store.lock held. */
static void store_forget_region(size_t r)
{
    struct tcg_region_blocks *rb = region_blocks + r * blocks_size;

    if (rb->nb_loaded && store.index) {
        TranslationBlock *tb = rb->first;

        for (size_t i = 0; i < rb->nb_loaded; i++) {
            if (tb->key) {
                store_index_remove(tb);
            }
            tb = tb_from_ref(tb->next_ofs);
        }
    }
}

/* A block has been used for the first time. */
void tcg_store_used(TranslationBlock *tb)
{
    struct tcg_region_blocks *rb = tc_ptr_to_region_blocks(tb);

    qatomic_set(&rb->last_use, qatomic_read(&region.clock));
    qatomic_inc(&rb->nb_used);
}

/* --- reading --- */

static bool store_read(void *p, size_t ofs, size_t size)
{
    return fseek(store.file, ofs, SEEK_SET) == 0 && fread(p, 1, size, store.file) == size;
}

static bool store_write(const void *p, size_t ofs, size_t size)
{
    return fseek(store.file, ofs, SEEK_SET) == 0 && fwrite(p, 1, size, store.file) == size;
}

static bool store_load_region(size_t r, uint32_t rank)
{
    struct tcg_region_blocks *rb = region_blocks + r * blocks_size;
    struct store_region *f = &store.h->regions[r];
    char *base = region.start_aligned;
    void *p, *q;
    uint32_t start, end, ref;
    TranslationBlock *tb = NULL;

    tcg_region_bounds(r, &p, &q);
    start = QEMU_ALIGN_DOWN((char *)p - base, 8);
    end = (char *)q - base;
    if (f->hot_end < start || f->hot_end > f->cold_start || f->cold_start > f->cold_end || f->cold_end > end ||
        (f->cold_start | f->cold_end) & 7 || !f->nb ||
        !store_read(base + start, STORE_DATA + start, f->hot_end - start) ||
        !store_read(base + f->cold_start, STORE_DATA + f->cold_start, f->cold_end - f->cold_start) ||
        store_hash(1, base + start, f->hot_end - start) != f->hot_hash ||
        store_tail(base + start, f->hot_end - start) != f->hot_tail ||
        store_hash(1, base + f->cold_start, f->cold_end - f->cold_start) != f->cold_hash) {
        return false;
    }

    /* Now it is certain that these are our data. */
    ref = f->first;
    for (uint32_t i = 0; i < f->nb; i++) {
        char *code;

        if (ref < f->cold_start || ref >= f->cold_end || (ref & 7)) {
            return false;
        }
        tb = (void *)(base + ref);
        code = base + (uintptr_t)tb->tc.ptr;
        if (code < base + start || code + tb->tc.size > base + f->hot_end) {
            return false;
        }
        tb->tc.ptr = code;
        tb->cflags &= ~CF_INVALID;
        tb->jc_cpus = 0;
        tb->page_nr[0] = tb->page_nr[1] = -1;
        tb->page_next[0] = tb->page_next[1] = 0;
        tb->jmp_list_head = 0;
        tb->jmp_list_next[0] = tb->jmp_list_next[1] = 0;
        tb->jmp_dest[0] = tb->jmp_dest[1] = 0;
        qemu_spin_init(&tb->jmp_lock);
        tb->store_state = tb->key ? TB_STORE_DORMANT : TB_STORE_NONE;
        for (size_t k = (code - base) >> TB_INDEX_BITS; k <= (code + tb->tc.size - 1 - base) >> TB_INDEX_BITS; k++) {
            if (!tb_index[k]) {
                qatomic_set(&tb_index[k], ref);
            }
        }
        ref = tb->next_ofs;
    }
    if (tb_to_ref(tb, 0) != f->last) {
        return false;
    }
    tb->next_ofs = 0;

    rb->first = tb_from_ref(f->first);
    rb->last = tb;
    rb->before_last = NULL;
    rb->nb = rb->nb_loaded = f->nb;
    rb->hot_end = base + f->hot_end;
    rb->cold_start = base + f->cold_start;
    rb->cold_end = base + f->cold_end;
    rb->last_use = rank;

    qemu_mutex_lock(&store.lock);
    tb = rb->first;
    for (uint32_t i = 0; i < f->nb; i++) {
        if (tb->key) {
            store_index_add(tb);
        }
        tb = tb_from_ref(tb->next_ofs);
    }
    store.nb_loaded += f->nb;
    qemu_mutex_unlock(&store.lock);

    qemu_mutex_lock(&region.lock);
    /* If there is space left, a thread can go on there. */
    if (f->cold_start - f->hot_end > 64 * KiB && end - f->cold_end > 64 * KiB) {
        qatomic_set(&rb->state, REGION_FREE);
    } else {
        qatomic_set(&rb->state, REGION_FULL);
    }
    qemu_mutex_unlock(&region.lock);
    return true;
}

static void store_load(void)
{
    int64_t t = get_clock();
    size_t bytes = 0;
    int n = 0, bad = 0;

    for (size_t r = 0; r < region.n; r++) {
        struct tcg_region_blocks *rb = region_blocks + r * blocks_size;
        struct store_region *f = &store.h->regions[r];
        uint32_t rank = 0;

        if (qatomic_read(&rb->state) != REGION_LOADING) {
            continue;
        }
        /* Those with the fewest useful blocks are emptied first. */
        for (size_t i = 0; i < region.n; i++) {
            rank -= store.h->regions[i].valid && store.h->regions[i].used >= f->used;
        }
        if (store_load_region(r, rank)) {
            store.regions[r].gen = rb->gen;
            bytes += f->hot_end + f->cold_end - f->cold_start - r * region.stride;
            n++;
        } else {
            size_t i = r * region.stride >> TB_INDEX_BITS;

            bad++;
            memset(&tb_index[i], 0, (((r + 1) * region.stride >> TB_INDEX_BITS) - i) * sizeof(tb_index[0]));
            qemu_mutex_lock(&region.lock);
            tcg_region_blocks_reset(r);
            qemu_mutex_unlock(&region.lock);
            f->valid = 0;
            store.header_changed = true;
        }
    }
    if (n || bad) {
        fprintf(stderr, "translations: %u blocks (%zu MB) loaded in %d ms%s\n", store.nb_loaded, bytes >> 20,
                (int)((get_clock() - t) / 1000000), bad ? ", some were damaged" : "");
    }
}

/* --- writing --- */

static void store_write_header(void)
{
    struct store_header *h = store.h;
    const void **externs;
    unsigned n = tcg_externs(&externs);

    for (size_t r = 0; r < region.n; r++) {
        struct tcg_region_blocks *rb = region_blocks + r * blocks_size;

        if (h->regions[r].valid) {
            /* The new blocks, and those from the file which were useful */
            uint32_t used = qatomic_read(&rb->nb) - rb->nb_loaded + qatomic_read(&rb->nb_used);

            h->regions[r].used = MAX(used, store.regions[r].last_used / 4 * 3);
        }
    }
    for (unsigned i = h->nb_externs; i < n; i++) {
        h->externs[i] = (uintptr_t)externs[i] - (uintptr_t)tcg_gen_code;
    }
    h->nb_externs = n;
    memcpy(h->jc_flags, tb_jc_flags, sizeof(h->jc_flags));
    h->jc_private = qatomic_read(&tb_jc_private_slots);
    h->hash = store_header_hash(h);
    if (!store_write(h, 0, sizeof(*h)) || fflush(store.file)) {
        /* No space left, for example */
        fprintf(stderr, "translations: cannot write the file\n");
        store.quit = true;
    }
    store.header_changed = false;
}

/* The next block in the same region that is complete */
static TranslationBlock *store_next(TranslationBlock *tb)
{
    return tb ? tb_from_ref(qatomic_load_acquire(&tb->next_ofs)) : NULL;
}

/* Write the new blocks of a region.  Returns true if there were any. */
static bool store_save_region(size_t r)
{
    struct tcg_region_blocks *rb = region_blocks + r * blocks_size;
    struct store_region *f = &store.h->regions[r];
    char *base = region.start_aligned;
    TranslationBlock *tb, *next, *first;
    uint32_t hot, cold, hot_end, cold_end;
    size_t hot_size, cold_size;
    int state;
    void *p, *q, *cold_copy;

    if ((r + 1) * region.stride > STORE_BYTES) {
        return false;
    }
    qemu_mutex_lock(&store.lock);
    state = qatomic_load_acquire(&rb->state);
    if (state == REGION_EVICT || state == REGION_LOADING) {
        goto none;
    }
    if (f->valid && store.regions[r].gen != rb->gen) {
        /*
         * It has been emptied: what is in the file must not be used any more.
         * The new blocks follow the next time.
         */
        f->valid = 0;
        store.regions[r].last_used = 0;
        qemu_mutex_unlock(&store.lock);
        return true;
    }
    if (!f->valid) {
        struct store_region empty = { .hot_hash = 1, .cold_hash = 1 };

        if (!rb->first) {
            goto none;
        }
        tcg_region_bounds(r, &p, &q);
        *f = empty;
        store.regions[r].gen = rb->gen;
        f->hot_end = QEMU_ALIGN_DOWN((char *)p - base, 8);
        f->cold_start = f->cold_end = (char *)rb->cold_start - base;
        f->first = tb_to_ref(rb->first, 0);
        tb = NULL;
        next = rb->first;
    } else {
        tb = tb_from_ref(f->last);
        next = store_next(tb);
    }
    first = next;

    /*
     * Everything before the start of a block that is complete does not change
     * any more, but for the links.  In a region that is full, also the last
     * block is saved.
     */
    while (next) {
        TranslationBlock *n2 = store_next(next);

        if (!n2 && state == REGION_OPEN) {
            break;
        }
        tb = next;
        f->nb++;
        next = n2;
    }
    if (!tb || tb_to_ref(tb, 0) == f->last) {
        goto none;
    }
    f->last = tb_to_ref(tb, 0);
    if (next) {
        hot_end = (char *)tcg_splitwx_to_rw(next->tc.ptr) - base;
        cold_end = (char *)next - base;
    } else {
        hot_end = (char *)rb->hot_end - base;
        cold_end = QEMU_ALIGN_UP((char *)rb->cold_end - base, 8);
    }
    /* The checksum is made of words: begin with the one that was not complete. */
    hot = QEMU_ALIGN_DOWN(f->hot_end, 8);
    cold = f->cold_end;
    hot_size = hot_end - hot;
    cold_size = cold_end - cold;
    cold_copy = store.copy + QEMU_ALIGN_UP(hot_size, 16);
    memcpy(store.copy, base + hot, hot_size);
    memcpy(cold_copy, base + cold, cold_size);
    for (; first != next; first = store_next(first)) {
        /* The only pointer: the buffer can be elsewhere the next time. */
        TranslationBlock *c = cold_copy + ((char *)first - (base + cold));

        c->tc.ptr = (void *)((char *)first->tc.ptr - base);
    }
    f->hot_end = hot_end;
    f->cold_end = cold_end;
    f->valid = 1;
    qemu_mutex_unlock(&store.lock);

    f->hot_hash = store_hash(f->hot_hash, store.copy, hot_size);
    f->hot_tail = store_tail(store.copy, hot_size);
    f->cold_hash = store_hash(f->cold_hash, cold_copy, cold_size);
    if (!store_write(store.copy, STORE_DATA + hot, hot_size) ||
        !store_write(cold_copy, STORE_DATA + cold, cold_size)) {
        f->valid = 0;
        fprintf(stderr, "translations: cannot write the file\n");
        store.quit = true;
    }
    return true;

 none:
    qemu_mutex_unlock(&store.lock);
    return false;
}

static void *store_thread(void *arg)
{
    int64_t start = get_clock();
    bool quit = false;

    rcu_register_thread();
    store_load();
    while (!quit) {
        bool changed = false;

        qemu_mutex_lock(&store.lock);
        if (!store.quit) {
            qemu_cond_timedwait(&store.cond, &store.lock, 3000);
        }
        quit = store.quit;
        qemu_mutex_unlock(&store.lock);

        for (size_t r = 0; r < region.n; r++) {
            changed |= store_save_region(r);
        }
        if (store.h->failures && get_clock() - start > STORE_PROBATION * NANOSECONDS_PER_SECOND) {
            store.h->failures = 0;
            store.header_changed = true;
        }
        if (changed || store.header_changed || quit) {
            /* After the data have been written */
            fflush(store.file);
            store_write_header();
        }
    }
    fprintf(stderr, "translations: %u used from the file, %u new\n", qatomic_read(&tcg_store_hits),
            qatomic_read(&tcg_store_misses));
    fclose(store.file);
    rcu_unregister_thread();
    return NULL;
}

/* The virtual machine is about to be shut down: write the rest. */
static void store_exit(Notifier *n, void *data)
{
    if (tcg_store_enabled) {
        qemu_mutex_lock(&store.lock);
        store.h->failures = 0;
        store.quit = true;
        qemu_cond_signal(&store.cond);
        qemu_mutex_unlock(&store.lock);
        qemu_thread_join(&store.thread);
        tcg_store_enabled = false;
    }
}

static FILE *store_open(void)
{
    FILE *f;
#ifdef _WIN32
    /* getenv() does not see what the program has set after its start. */
    wchar_t path[600];
    DWORD n = GetEnvironmentVariableW(L"UWP_TB_STORE", path, ARRAY_SIZE(path));

    if (n == 0 || n >= ARRAY_SIZE(path)) {
        return NULL;
    }
    f = _wfopen(path, L"r+b");
    if (!f) {
        f = _wfopen(path, L"w+b");
    }
#else
    const char *path = getenv("UWP_TB_STORE");

    if (!path || !path[0]) {
        return NULL;
    }
    f = fopen(path, "r+b");
    if (!f) {
        f = fopen(path, "w+b");
    }
#endif
    if (!f) {
        fprintf(stderr, "translations: cannot open the file\n");
    }
    return f;
}

/*
 * Before the first block is translated: what is in the file?  @id depends on
 * the kind of the guest's CPU.
 */
void tcg_store_start(uint64_t id)
{
    static Notifier notifier = { .notify = store_exit };
    struct store_header *h;
    const void **externs;
    char *base = region.start_aligned, *prologue;
    unsigned n;
    uint64_t prologue_hash;
    size_t nb = 0, nb_regions = 0;
    bool good;

    if (region.n > STORE_REGIONS || tcg_splitwx_diff) {
        return;
    }
    store.file = store_open();
    if (!store.file) {
        return;
    }
    n = tcg_externs(&externs);
    prologue = (char *)&externs[STORE_EXTERNS];
    prologue_hash = store_hash(1, prologue, (char *)region.after_prologue - prologue);
    id = store_program_id(id);

    h = store.h = qemu_memalign(64, sizeof(*h));
    good = store_read(h, 0, sizeof(*h)) && h->magic == STORE_MAGIC && h->hash == store_header_hash(h) &&
           h->id == id && h->size == region.total_size && h->stride == region.stride && h->nb_regions == region.n &&
           h->prologue_hash == prologue_hash && h->prologue_end == (char *)region.after_prologue - base &&
           h->nb_externs >= n && h->nb_externs <= STORE_EXTERNS;
    for (unsigned i = 0; good && i < n; i++) {
        good = h->externs[i] == (uintptr_t)externs[i] - (uintptr_t)tcg_gen_code;
    }
    for (int i = 0; good && i < ARRAY_SIZE(h->jc_flags); i++) {
        good = tb_jc_flags[i] == -1u || tb_jc_flags[i] == h->jc_flags[i];
    }
    if (good && h->failures >= STORE_FAILURES) {
        fprintf(stderr, "translations: not used, because of the last starts\n");
        good = false;
    }
    if (good) {
        for (unsigned i = n; i < h->nb_externs; i++) {
            tcg_extern_add((void *)((uintptr_t)tcg_gen_code + h->externs[i]));
        }
        memcpy(tb_jc_flags, h->jc_flags, sizeof(h->jc_flags));
        tb_jc_private_slots = h->jc_private;
        for (size_t r = 0; r < region.n; r++) {
            nb_regions += h->regions[r].valid != 0;
        }
        /* Keep a quarter of the buffer for new blocks. */
        while (nb_regions > region.n / 4 * 3) {
            size_t worst = 0;

            for (size_t r = 1; r < region.n; r++) {
                if (h->regions[r].valid && (!h->regions[worst].valid ||
                                            h->regions[r].used < h->regions[worst].used)) {
                    worst = r;
                }
            }
            h->regions[worst].valid = 0;
            store.header_changed = true;
            nb_regions--;
        }
        for (size_t r = 0; r < region.n; r++) {
            struct tcg_region_blocks *rb = region_blocks + r * blocks_size;

            if (h->regions[r].valid) {
                nb += h->regions[r].nb;
                store.regions[r].last_used = h->regions[r].used;
                rb->state = REGION_LOADING;
            }
        }
        store.mask = MAX(pow2ceil(nb + nb / 2), 1024) - 1;
        store.index = g_new0(struct store_entry, store.mask + 1);
    } else {
        memset(h, 0, sizeof(*h));
        h->magic = STORE_MAGIC;
        h->id = id;
        h->size = region.total_size;
        h->stride = region.stride;
        h->nb_regions = region.n;
        h->prologue_hash = prologue_hash;
        h->prologue_end = (char *)region.after_prologue - base;
        store.header_changed = true;
    }
    h->failures++;
    store_write_header();
    store.copy = g_malloc(region.stride + region.stride / 2);
    qemu_mutex_init(&store.lock);
    qemu_cond_init(&store.cond);
    tcg_store_enabled = true;
    qemu_thread_create(&store.thread, "tb-store", store_thread, NULL, QEMU_THREAD_JOINABLE);
    qemu_register_shutdown_notifier(&notifier);
}
