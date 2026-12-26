#!/usr/bin/env python3
"""store.py <qemu-src> (after evict.py): generated code is kept in a file for the next start, see store.c.inc.

The environment variable UWP_TB_STORE has the name of the file.
"""
import os, sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("store.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("store: %s OK" % path)


here = os.path.dirname(os.path.abspath(__file__))
open(ROOT + "tcg/store.c.inc", "w").write(open(os.path.join(here, "store.c.inc")).read())

sub("include/exec/translation-block.h", [
("""    uint8_t page_exits;
""", """    uint8_t page_exits;

    /* Can this block be used after the next start?  See tcg/store.c.inc */
#define TB_STORE_NONE     0
#define TB_STORE_DORMANT  1     /* it is from the file, and not in use yet */
#define TB_STORE_ACTIVE   2
    uint8_t store_state;
    uint32_t key1;              /* a hash of the start and the flags */
    uint64_t key;               /* a hash of the code of the guest, or 0 */
    /* What else the translation depends on, see tcg_guest_ahead_same() */
#define TB_AHEAD_MAX      3
#define TB_AHEAD_NONE     UINT32_MAX
    uint32_t ahead[TB_AHEAD_MAX];
"""),
])
sub("include/tcg/tcg.h", [
("""void tcg_region_reset_all(void);
""", """void tcg_region_reset_all(void);

/* See store.c.inc */
extern bool tcg_store_enabled;
extern unsigned tcg_store_hits, tcg_store_misses;
void tcg_store_start(uint64_t id);
uint32_t tcg_store_hash1(uint64_t a, uint64_t b, const void *code, unsigned avail);
uint64_t tcg_store_hash2(const void *code, unsigned size);
TranslationBlock *tcg_store_next(uint32_t h, uint32_t *pos);
void tcg_store_used(TranslationBlock *tb);
/* The functions that generated code calls, in the order of its table */
unsigned tcg_externs(const void ***table);
void tcg_extern_add(const void *fn);
/*
 * The translation of a block can depend on the code that follows.  Each entry
 * of @ahead is something that it has found out; is it still the same?
 */
bool tcg_guest_ahead_same(CPUState *cpu, vaddr pc, const void *host_pc,
                          uint32_t flags, const uint32_t *ahead);
"""),
("""    int region_nr;              /* the current region, or -1 */
""", """    int region_nr;              /* the current region, or -1 */
    /* For TranslationBlock.ahead */
    int nb_ahead;
    uint32_t ahead[3];
"""),
])
sub("tcg/tcg.c", [("""void tcg_prologue_init(void)
{
""", """unsigned tcg_externs(const void ***table)
{
    *table = x86_extern;
    return qatomic_read(&x86_nb_extern);
}

void tcg_extern_add(const void *fn)
{
    x86_extern_index(fn);
}

void tcg_prologue_init(void)
{
""")])
sub("tcg/region.c", [
("""    void *hot_end;          /* the free part, or NULL if it is empty */
""", """    void *hot_end;          /* the free part, or NULL if it is empty */
    /* For store.c.inc: how often it has been emptied; blocks from the file */
    uint32_t gen;
    uint32_t nb_loaded, nb_used;
"""),
("""static void tcg_region_blocks_reset(size_t i)
{
    {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;
""", """static void store_forget_region(size_t r);
static void store_lock(bool lock);

static void tcg_region_blocks_reset(size_t i)
{
    {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;
        uint32_t gen = rb->gen + 1;

        store_lock(true);
        store_forget_region(i);
"""),
("""        memset(rb, 0, sizeof(*rb));
""", """        memset(rb, 0, sizeof(*rb));
        rb->gen = gen;
        store_lock(false);
"""),
("""    for (size_t i = 0; i < region.n; i++) {
        tcg_region_blocks_reset(i);
    }
""", """    for (size_t i = 0; i < region.n; i++) {
        struct tcg_region_blocks *rb = region_blocks + i * blocks_size;

        if (rb->state != REGION_LOADING) {
            tcg_region_blocks_reset(i);
        }
    }
"""),
("""    qatomic_set(&rb->state, REGION_FULL);
}

/*
 * Request a new region""", """    qatomic_store_release(&rb->state, REGION_FULL);
}

/*
 * Request a new region"""),
])
s = open(ROOT + "tcg/region.c").read()
s += """
#include "store.c.inc"

static void store_lock(bool lock)
{
    if (tcg_store_enabled) {
        if (lock) {
            qemu_mutex_lock(&store.lock);
        } else {
            qemu_mutex_unlock(&store.lock);
        }
    }
}
"""
open(ROOT + "tcg/region.c", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# finding blocks
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/translate-all.c", [
("""TranslationBlock *tb_gen_code(CPUState *cpu,
                              vaddr pc, uint64_t cs_base,
                              uint32_t flags, int cflags)
{
""", """/* Links to other blocks: none, as after the translation */
static void tb_init_links(TranslationBlock *tb)
{
    qemu_spin_init(&tb->jmp_lock);
    tb->jmp_list_head = 0;
    tb->jmp_list_next[0] = 0;
    tb->jmp_list_next[1] = 0;
    tb->jmp_dest[0] = 0;
    tb->jmp_dest[1] = 0;
    for (int n = 0; n < 2; n++) {
        if (tb->jmp_insn_offset[n] != TB_JMP_OFFSET_INVALID) {
            tb_reset_jump(tb, n);
        }
    }
}

static uint32_t tb_store_key1(vaddr pc, uint64_t cs_base, uint32_t flags,
                              uint32_t cflags, const void *code)
{
    return tcg_store_hash1((uint64_t)flags << 32 | cflags,
                           (cs_base << TARGET_PAGE_BITS) + (pc & ~TARGET_PAGE_MASK),
                           code, -(pc | TARGET_PAGE_MASK));
}

/*
 * Has a block with the same code been translated before the last start of this
 * program?  See tcg/store.c.inc.
 */
static TranslationBlock *tb_from_store(CPUState *cpu, vaddr pc, uint64_t cs_base,
                                       uint32_t flags, uint32_t cflags,
                                       tb_page_addr_t phys_pc,
                                       const void *host_pc)
{
    uint32_t key1 = tb_store_key1(pc, cs_base, flags, cflags, host_pc);
    uint32_t pos = key1;
    unsigned avail = -(pc | TARGET_PAGE_MASK);
    TranslationBlock *tb, *existing_tb;

    while ((tb = tcg_store_next(key1, &pos))) {
        if (qatomic_read(&tb->store_state) != TB_STORE_DORMANT ||
            tb->flags != flags || tb->cflags != cflags ||
            tb->cs_base != cs_base || tb->size > avail ||
            ((tb->pc ^ pc) & ~TARGET_PAGE_MASK) ||
            tb->key != tcg_store_hash2(host_pc, tb->size) ||
            !tcg_guest_ahead_same(cpu, pc, host_pc, flags, tb->ahead) ||
            qatomic_cmpxchg(&tb->store_state, TB_STORE_DORMANT,
                            TB_STORE_ACTIVE) != TB_STORE_DORMANT) {
            continue;
        }

        tb->pc = pc;
        tb->jc_cpus = 0;
        tb_set_page_addr0(tb, phys_pc);
        tb_set_page_addr1(tb, -1);
        tb_init_links(tb);
        for (int n = 0; n < 2; n++) {
            if (tb->page_exits & (1 << n)) {
                /* The page where this goes is not known yet, see tb_link_miss() */
                qatomic_set((int32_t *)(tb->tc.ptr - tcg_splitwx_diff +
                                        tb->jmp_insn_offset[n] -
                                        TB_LINK_DISP), 0);
            }
        }
        tb_lock_page0(phys_pc);
        existing_tb = tb_link_page(tb);
        if (unlikely(existing_tb != tb)) {
            /* Another vCPU was faster. */
            tb_set_page_addr0(tb, -1);
            qatomic_store_release(&tb->store_state, TB_STORE_DORMANT);
            return existing_tb;
        }
        tcg_store_used(tb);
        tcg_store_hits++;
        return tb;
    }
    return NULL;
}

/* Everything about this kind of CPU that generated code depends on */
static void tb_store_start(CPUState *cpu)
{
    static bool started;

    if (!qatomic_read(&started) && !qatomic_xchg(&started, true)) {
        CPUArchState *env = cpu_env(cpu);
        uint64_t id = cpu->tcg_cflags | (uint64_t)sizeof(CPUArchState) << 32;

        for (int i = 0; i < FEATURE_WORDS; i++) {
            id = (id ^ env->features[i]) * 0x9e3779b97f4a7c15ull;
            id ^= id >> 32;
        }
        tcg_store_start(id);
    }
}

TranslationBlock *tb_gen_code(CPUState *cpu,
                              vaddr pc, uint64_t cs_base,
                              uint32_t flags, int cflags)
{
"""),
("""    int64_t ti;
    void *host_pc;

    assert_memory_lock();
""", """    int64_t ti;
    void *host_pc;
    /* The code before the translation, or as much as can be in one block */
    uint8_t guest_code[256];
    int guest_size = 0;

    assert_memory_lock();
"""),
("""    max_insns = cflags & CF_COUNT_MASK;
    if (max_insns == 0) {
        max_insns = TCG_MAX_INSNS;
    }
""", """    tb_store_start(cpu);
    if (tcg_store_enabled && phys_pc != -1 && host_pc &&
        cflags == cpu->tcg_cflags && !cpu->singlestep_enabled) {
        tb = tb_from_store(cpu, pc, cs_base, flags, cflags, phys_pc, host_pc);
        if (tb) {
            return tb;
        }
        tcg_store_misses++;
        guest_size = MIN(sizeof(guest_code), -(pc | TARGET_PAGE_MASK));
        memcpy(guest_code, host_pc, guest_size);
    }

    max_insns = cflags & CF_COUNT_MASK;
    if (max_insns == 0) {
        max_insns = TCG_MAX_INSNS;
    }
"""),
("""    /* init jump list */
    qemu_spin_init(&tb->jmp_lock);
    tb->jmp_list_head = 0;
    tb->jmp_list_next[0] = 0;
    tb->jmp_list_next[1] = 0;
    tb->jmp_dest[0] = 0;
    tb->jmp_dest[1] = 0;

    /* init original jump addresses which have been set during tcg_gen_code() */
    if (tb->jmp_insn_offset[0] != TB_JMP_OFFSET_INVALID) {
        tb_reset_jump(tb, 0);
    }
    if (tb->jmp_insn_offset[1] != TB_JMP_OFFSET_INVALID) {
        tb_reset_jump(tb, 1);
    }
""", """    tb_init_links(tb);

    /* Not if another vCPU has changed the code during the translation */
    QEMU_BUILD_BUG_ON(ARRAY_SIZE(tcg_ctx->ahead) != TB_AHEAD_MAX);
    tb->store_state = TB_STORE_NONE;
    tb->key = 0;
    if (tb->size <= guest_size && tb_page_addr1(tb) == -1 &&
        tcg_ctx->nb_ahead <= TB_AHEAD_MAX &&
        !memcmp(guest_code, host_pc, tb->size)) {
        tb->store_state = TB_STORE_ACTIVE;
        tb->key1 = tb_store_key1(pc, cs_base, flags, cflags, guest_code);
        tb->key = tcg_store_hash2(guest_code, tb->size);
        for (int i = 0; i < TB_AHEAD_MAX; i++) {
            tb->ahead[i] = i < tcg_ctx->nb_ahead ? tcg_ctx->ahead[i]
                                                 : TB_AHEAD_NONE;
        }
    }
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# flags-ahead.c.inc: remember the questions and the answers
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/tcg/translate.c", [("""    dc->jmp_opt = !((cflags & CF_NO_GOTO_TB) ||
""", """    tcg_ctx->nb_ahead = 0;
    dc->jmp_opt = !((cflags & CF_NO_GOTO_TB) ||
""")])
sub("target/i386/tcg/flags-ahead.c.inc", [
("""/* Code at @pc in host memory, or NULL.  *@avail: the bytes up to the end of the page. */
static const uint8_t *fa_code(DisasContext *s, vaddr pc, int *avail)
{
    DisasContextBase *db = &s->base;

    *avail = -(pc | TARGET_PAGE_MASK);
    if (((pc ^ db->pc_first) & TARGET_PAGE_MASK) == 0) {
        return db->host_addr[0] ? (uint8_t *)db->host_addr[0] + (pc - db->pc_first) : NULL;
    }
    if (tcg_ctx->cpu) {
        CPUState *cs = tcg_ctx->cpu;

        return tlb_vaddr_to_host(cpu_env(cs), pc, MMU_INST_FETCH, cpu_mmu_index(cs, true));
    }
    return NULL;
}

static bool flags_dead_at(DisasContext *s, target_ulong pc)
{
    int need = FA_ALL, avail;
    const uint8_t *p;

    if (!CODE32(s) || !s->jmp_opt || !PE(s) || VM86(s)) {
        return false;
    }
    if (!CODE64(s)) {
        pc = (uint32_t)pc;
    }
    p = fa_code(s, pc, &avail);
""", """/* A block that begins at @pc_first */
typedef struct FAContext {
    CPUState *cs;
    vaddr pc_first;
    const uint8_t *host_first;
    bool code64;
} FAContext;

/* Code at @pc in host memory, or NULL.  *@avail: the bytes up to the end of the page. */
static const uint8_t *fa_code(const FAContext *c, vaddr pc, int *avail)
{
    *avail = -(pc | TARGET_PAGE_MASK);
    if (((pc ^ c->pc_first) & TARGET_PAGE_MASK) == 0) {
        return c->host_first ? c->host_first + (pc - c->pc_first) : NULL;
    }
    if (c->cs) {
        return tlb_vaddr_to_host(cpu_env(c->cs), pc, MMU_INST_FETCH, cpu_mmu_index(c->cs, true));
    }
    return NULL;
}

static bool fa_flags_dead(const FAContext *c, vaddr pc)
{
    int need = FA_ALL, avail;
    const uint8_t *p;

    if (!c->code64) {
        pc = (uint32_t)pc;
    }
    p = fa_code(c, pc, &avail);
"""),
("""        int len = fa_insn(p, avail, CODE64(s), &effect, &jump);

""", """        int len = fa_insn(p, avail, c->code64, &effect, &jump);

"""),
("""            pc += jump;
            if (!CODE64(s)) {
                pc = (uint32_t)pc;
            }
            p = fa_code(s, pc, &avail);
            continue;
""", """            pc += jump;
            if (!c->code64) {
                pc = (uint32_t)pc;
            }
            p = fa_code(c, pc, &avail);
            continue;
"""),
("""        if (avail <= 0) {
            p = fa_code(s, pc, &avail);
        }
    }
    return false;
}

#else
""", """        if (avail <= 0) {
            p = fa_code(c, pc, &avail);
        }
    }
    return false;
}

/* Is there a complete NOP at this address, in the same page? */
static bool fa_nop(const FAContext *c, vaddr pc)
{
    int avail, effect, len;
    int64_t jump;
    const uint8_t *p;

    if ((pc ^ c->pc_first) & TARGET_PAGE_MASK) {
        return false;
    }
    p = fa_code(c, pc, &avail);
    if (!p) {
        return false;
    }
    len = fa_insn(p, avail, c->code64, &effect, &jump);
    if (len <= 0 || len >= avail) {
        return false;
    }
    while (*p == 0x66) {
        p++;
    }
    return p[0] == 0x90 || (p[0] == 0x0f && p[1] == 0x1f);
}

/*
 * For TranslationBlock.ahead: the distance from the start of the block, a bit
 * for the question and one for the answer
 */
static bool fa_ask(DisasContext *s, vaddr pc, bool nop)
{
    FAContext c = {
        .cs = tcg_ctx->cpu, .pc_first = s->base.pc_first,
        .host_first = s->base.host_addr[0], .code64 = CODE64(s),
    };
    int64_t d = (int32_t)(pc - s->base.pc_first);
    bool r = nop ? fa_nop(&c, pc) : fa_flags_dead(&c, pc);

    if (tcg_ctx->nb_ahead < TB_AHEAD_MAX && d == sextract64(d, 0, 30) &&
        (!CODE64(s) || d == (int64_t)(pc - s->base.pc_first))) {
        tcg_ctx->ahead[tcg_ctx->nb_ahead++] = (uint32_t)d << 2 | nop << 1 | r;
    } else {
        tcg_ctx->nb_ahead = TB_AHEAD_MAX + 1;
    }
    return r;
}

bool tcg_guest_ahead_same(CPUState *cpu, vaddr pc, const void *host_pc,
                          uint32_t flags, const uint32_t *ahead)
{
    FAContext c = {
        .cs = cpu, .pc_first = pc, .host_first = host_pc,
        .code64 = flags & HF_CS64_MASK,
    };

    for (int i = 0; i < TB_AHEAD_MAX && ahead[i] != TB_AHEAD_NONE; i++) {
        vaddr to = pc + ((int32_t)ahead[i] >> 2);
        bool r;

        if (!c.code64) {
            to = (uint32_t)to;
        }
        r = ahead[i] & 2 ? fa_nop(&c, to) : fa_flags_dead(&c, to);
        if (r != (ahead[i] & 1)) {
            return false;
        }
    }
    return true;
}

static bool flags_dead_at(DisasContext *s, target_ulong pc)
{
    if (!CODE32(s) || !s->jmp_opt || !PE(s) || VM86(s)) {
        return false;
    }
    return fa_ask(s, pc, false);
}

#else
"""),
])
s = open(ROOT + "target/i386/tcg/flags-ahead.c.inc").read()
i = s.index("/* Is there a complete NOP at this address, in the same page? */\nstatic bool nop_at(")
s = s[:i] + """/* Is there a complete NOP at this address, in the same page? */
static bool nop_at(DisasContext *s, target_ulong pc)
{
#ifdef CONFIG_USER_ONLY
    return false;
#else
    return CODE32(s) && PE(s) && !VM86(s) &&
           translator_is_same_page(&s->base, pc) && fa_ask(s, pc, true);
#endif
}
"""
open(ROOT + "target/i386/tcg/flags-ahead.c.inc", "w").write(s)
