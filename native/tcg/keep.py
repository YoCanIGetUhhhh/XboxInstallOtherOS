#!/usr/bin/env python3
"""keep.py <qemu-src> (after nong.py): what is known about the memory of a program is checked in place of being forgotten.

Linux can use the numbers of six address spaces for each CPU.  A desktop with a browser has more programs, so Linux gives a
number to another program all the time, and says that everything known about it has to be forgotten; it says the same when a
program has changed its memory.  After that, each page is looked up again when it is used, and each block of generated code.
More than 80 % of them turn out to be the same as before.

An address space is now found by its page tables, not only by its number.  When Linux says that it has changed, all known
pages are compared with the page tables at once, which takes some nanoseconds for each, and only those that are different are
forgotten.  A real CPU may do the same: it can read all of them again the moment after it has forgotten them.  The same is
done for the pages with code, so that generated code is found without looking for it again.
Linux also says from time to time that everything has to be forgotten, the kernel's pages too (it changes a bit of CR4 for
that).  Then all address spaces are compared when they are used next.
One of 16 parts is forgotten each time anyway: pages that nobody uses any more should not be compared forever.

UWP_KEEP=0 switches it off, UWP_SPACES=<1 to 16> sets the number of address spaces that each virtual CPU knows.
"""
import re
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, *want in pairs:
        n = s.count(old)
        if n != (want[0] if want else 1):
            sys.exit("keep.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("keep: %s OK" % path)


# ---------------------------------------------------------------------------------------------- the page tables of x86
p = "target/i386/tcg/system/excp_helper.c"
s = open(ROOT + p).read()
i = s.index("/*\n * The usual case of x86_cpu_tlb_fill(): long mode, everything is in RAM, and\n")
j = s.index("    paddr = (pte & PG_ADDRESS_MASK & ~MAKE_64BIT_MASK(0, shift)) |\n", i)
old = s[i:j]
for must in ("static bool x86_fast_tlb_fill(CPUState *cs, CPUX86State *env, vaddr addr,", "e->prot = perm;", "prot |= PAGE_EXEC;"):
    if old.count(must) != 1:
        sys.exit("keep.py: x86_fast_tlb_fill() is not as expected")
s = s[:i] + r'''/*
 * The usual case: long mode, everything is in RAM, and nothing has to be
 * written to the page tables.
 */
static bool x86_fast_walk_ok(CPUX86State *env)
{
    return (env->cr[0] & CR0_PG_MASK) && (env->hflags & HF_LMA_MASK) &&
           !(env->hflags & HF_SMM_MASK) && !(env->hflags2 & HF2_NPT_MASK) &&
           !(env->cr[4] & (CR4_LA57_MASK | CR4_PKE_MASK | CR4_PKS_MASK)) &&
           x86_get_a20_mask(env) == -1;
}

/*
 * The last level of the page tables for @addr: @table and the rights @perm of
 * the levels above (the bit for NX is inverted), with @shift 12.  Or for a
 * large page: its entry @pte, and the rights of all levels.
 */
static inline bool x86_fast_table(CPUState *cs, CPUX86State *env, vaddr addr, const uint64_t **ptable,
                                  uint64_t *pperm, uint64_t *ppte, int *pshift)
{
    CPUWalkCache *w = cs->neg.tlb.c.walk;
    uint64_t rsvd, cr3, ctx, tag, pte, perm, *table;
    ram_addr_t ram_addr;
    CPUWalkEntry *e;

    cr3 = env->cr[3] & PG_ADDRESS_MASK;
    ctx = cr3 | w->epoch;
    tag = addr >> 21;
    e = &w->e[(tag ^ (tag >> 18)) % CPU_WALK_ENTRIES];
    *pshift = 12;
    if (likely(e->tag == tag && e->ctx == ctx)) {
        *ptable = e->table;
        *pperm = e->prot;
        return true;
    }

    rsvd = ~MAKE_64BIT_MASK(0, env_archcpu(env)->phys_bits) & PG_ADDRESS_MASK;
    if (!(env->efer & MSR_EFER_NXE)) {
        rsvd |= PG_NX_MASK;
    }
    table = tlb_plain_ram(cs, cr3, &ram_addr);
    perm = PG_NX_MASK | PG_USER_MASK | PG_RW_MASK;
    for (int shift = 39; shift > 12; shift -= 9) {
        if (!table) {
            return false;
        }
        pte = qatomic_read(&table[(addr >> shift) & 0x1ff]);
        if (!(pte & PG_PRESENT_MASK) || (pte & rsvd)) {
            return false;
        }
        perm &= pte ^ PG_NX_MASK;
        if (pte & PG_PSE_MASK) {
            if (shift == 39 ||
                (pte & (MAKE_64BIT_MASK(0, shift) & PG_ADDRESS_MASK &
                        ~PG_PSE_PAT_MASK))) {
                return false;
            }
            *ppte = pte;
            *pperm = perm;
            *pshift = shift;
            return true;
        }
        if (!(pte & PG_ACCESSED_MASK)) {
            return false;
        }
        table = tlb_plain_ram(cs, pte & PG_ADDRESS_MASK, &ram_addr);
    }
    if (!table) {
        return false;
    }
    e->tag = tag;
    e->ctx = ctx;
    e->table = table;
    e->prot = perm;
    *ptable = table;
    *pperm = perm;
    return true;
}

/* The last entry of the page tables for @addr, and the rights of all levels */
static inline bool x86_fast_walk(CPUState *cs, CPUX86State *env, vaddr addr,
                                 uint64_t *ppte, uint64_t *pperm, int *pshift)
{
    const uint64_t *table;
    uint64_t pte, rsvd;

    if (!x86_fast_table(cs, env, addr, &table, pperm, ppte, pshift)) {
        return false;
    }
    if (*pshift == 12) {
        rsvd = ~MAKE_64BIT_MASK(0, env_archcpu(env)->phys_bits) & PG_ADDRESS_MASK;
        if (!(env->efer & MSR_EFER_NXE)) {
            rsvd |= PG_NX_MASK;
        }
        pte = qatomic_read(&table[(addr >> 12) & 0x1ff]);
        if (!(pte & PG_PRESENT_MASK) || (pte & rsvd)) {
            return false;
        }
        *ppte = pte;
        *pperm &= pte ^ PG_NX_MASK;
    }
    return true;
}

/* As mmu_translate() */
static inline int x86_fast_prot(CPUX86State *env, int mmu_idx, uint64_t pte, uint64_t perm)
{
    const bool is_user = is_mmu_index_user(mmu_idx);
    int prot = 0;

    if (is_user && !(perm & PG_USER_MASK)) {
        return 0;
    }
    if (!is_mmu_index_smap(mmu_idx) || !(perm & PG_USER_MASK)) {
        prot |= PAGE_READ;
        if (((perm & PG_RW_MASK) ||
             !(is_user || (env->cr[0] & CR0_WP_MASK))) &&
            (pte & PG_DIRTY_MASK)) {
            prot |= PAGE_WRITE;
        }
    }
    if ((perm & PG_NX_MASK) &&
        (is_user || !((env->cr[4] & CR4_SMEP_MASK) && (perm & PG_USER_MASK)))) {
        prot |= PAGE_EXEC;
    }
    return prot;
}

bool x86_recheck_ok(CPUState *cs)
{
    return x86_fast_walk_ok(cpu_env(cs));
}

/* See CPUTLBCheck: the rights of all levels, and the size of the page */
static inline uint32_t x86_check_bits(uint64_t perm, int shift)
{
    return TLB_CHECK_USED | (perm >> 63) << 3 | (perm & (PG_USER_MASK | PG_RW_MASK)) | (shift - 12) / 9 << 4;
}

/*
 * Which of these 64 entries differ from the page tables?  @used: those that
 * are in use.
 */
uint64_t x86_recheck_64(CPUState *cs, const CPUTLBCheck *k, uint64_t *used)
{
    CPUX86State *env = cpu_env(cs);
    uint64_t differ = 0, any = 0, region = -1, perm = 0, pte = 0;
    const uint64_t *table = NULL;
    int shift = 12;
    bool ok = false;

    for (int j = 0; j < 64; j++) {
        uint64_t page = k[j].page, now;

        if (!page) {
            continue;
        }
        any |= 1ull << j;
        if (page >> 21 != region) {
            region = page >> 21;
            ok = x86_fast_table(cs, env, page, &table, &perm, &pte, &shift);
        }
        if (!ok) {
            differ |= 1ull << j;
            continue;
        }
        now = shift == 12 ? qatomic_read(&table[(page >> 12) & 0x1ff]) : pte;
        if (now != k[j].pte ||
            ((x86_check_bits(shift == 12 ? perm & (now ^ PG_NX_MASK) : perm, shift) ^ page) & ~TARGET_PAGE_MASK)) {
            differ |= 1ull << j;
        }
    }
    *used = any;
    return differ;
}

/* Is the code at @page still the one from @ram_addr?  Remember what the page tables say. */
bool x86_recheck_code(CPUState *cs, vaddr page, uint64_t ram_addr, CPUTLBCheck *k)
{
    CPUX86State *env = cpu_env(cs);
    uint64_t pte, perm;
    ram_addr_t now;
    int shift;

    if (x86_fast_walk(cs, env, page, &pte, &perm, &shift) && (pte & PG_ACCESSED_MASK) &&
        (perm & PG_NX_MASK) && ((perm & PG_USER_MASK) || (int64_t)page < 0) &&
        tlb_plain_ram(cs, (pte & PG_ADDRESS_MASK & ~MAKE_64BIT_MASK(0, shift)) |
                          (page & MAKE_64BIT_MASK(0, shift) & TARGET_PAGE_MASK), &now) &&
        now == ram_addr) {
        k->page = page | x86_check_bits(perm, shift);
        k->pte = pte;
        return true;
    }
    return false;
}

/* The usual case of x86_cpu_tlb_fill().  Otherwise return false and let mmu_translate() do it. */
static bool x86_fast_tlb_fill(CPUState *cs, CPUX86State *env, vaddr addr,
                              MMUAccessType access_type, int mmu_idx)
{
    const bool is_user = is_mmu_index_user(mmu_idx);
    uint64_t pte, perm;
    uint32_t need;
    ram_addr_t ram_addr;
    CPUTLBEntryFull full;
    int prot, shift;
    void *host;
    hwaddr paddr;

    if (mmu_idx == MMU_PHYS_IDX || mmu_idx == MMU_NESTED_IDX || !x86_fast_walk_ok(env)) {
        return false;
    }
    if (is_mmu_index_32(mmu_idx)) {
        addr = (uint32_t)addr;
    } else if ((int64_t)addr >> 47 != 0 && (int64_t)addr >> 47 != -1) {
        return false;
    }
    if (!x86_fast_walk(cs, env, addr, &pte, &perm, &shift)) {
        return false;
    }
    need = access_type == MMU_DATA_STORE ? PG_ACCESSED_MASK | PG_DIRTY_MASK
                                         : PG_ACCESSED_MASK;
    if ((pte & need) != need) {
        return false;
    }
    prot = x86_fast_prot(env, mmu_idx, pte, perm);
    if (!(prot & (1 << access_type))) {
        return false;
    }

''' + s[j:]
open(ROOT + p, "w").write(s)
print("keep: %s OK" % p)
sub(p, [("""                 : is_user ? TLB_SCOPE_USER : TLB_SCOPE_CONTEXT,
    };
    tlb_set_page_ram(""", """                 : is_user ? TLB_SCOPE_USER : TLB_SCOPE_CONTEXT,
        .extra.x86 = { .pte = pte, .bits = x86_check_bits(perm, shift) },
    };
    tlb_set_page_ram("""), ("""        tlb_set_page_full(cs, mmu_idx, addr & TARGET_PAGE_MASK, &full);
        return true;
""", """        uint64_t pte, perm;
        int shift;

        if (mmu_idx != MMU_PHYS_IDX && mmu_idx != MMU_NESTED_IDX && x86_fast_walk_ok(env) &&
            x86_fast_walk(cs, env, is_mmu_index_32(mmu_idx) ? (uint32_t)addr : addr, &pte, &perm, &shift) &&
            1 << shift == out.page_size &&
            (pte & PG_ADDRESS_MASK & ~MAKE_64BIT_MASK(0, shift)) == (out.paddr & ~MAKE_64BIT_MASK(0, shift))) {
            full.extra.x86.pte = pte;
            full.extra.x86.bits = x86_check_bits(perm, shift);
        }
        tlb_set_page_full(cs, mmu_idx, addr & TARGET_PAGE_MASK, &full);
        return true;
""")])

sub("target/i386/tcg/system/misc_helper.c", [
    ("""        if ((env->cr[0] & CR0_PG_MASK) && !(env->hflags & HF_GUEST_MASK)) {
            env->cr[3] = t0;
            tlb_switch_context(env_cpu(env), tag, keep, X86_CR3_MMUIDX_BITS);
""", """        if ((env->cr[0] & CR0_PG_MASK) && !(env->hflags & HF_GUEST_MASK)) {
            uint64_t from = env->cr[3] & ~0xfffull;

            env->cr[3] = t0;
            tlb_switch_context(env_cpu(env), tag, keep, from, t0 & ~0xfffull, X86_CR3_MMUIDX_BITS);
""")])

sub("target/i386/helper.c", [("""         CR4_SMEP_MASK | CR4_SMAP_MASK | CR4_LA57_MASK | CR4_PCIDE_MASK)) {
        tlb_flush(env_cpu(env));
    }
""", """         CR4_SMEP_MASK | CR4_SMAP_MASK | CR4_LA57_MASK | CR4_PCIDE_MASK)) {
        if ((new_cr4 ^ (uint32_t)env->cr[4]) == CR4_PGE_MASK && tcg_enabled()) {
            /* Linux does it twice, so that everything is forgotten. */
            tlb_flush_changed(env_cpu(env));
        } else {
            tlb_flush(env_cpu(env));
        }
    }
""")])
s = open(ROOT + "target/i386/helper.c").read()
if '#include "exec/cputlb.h"\n' not in s:
    s = s.replace('#include "cpu.h"\n', '#include "cpu.h"\n#include "exec/cputlb.h"\n', 1)
    open(ROOT + "target/i386/helper.c", "w").write(s)

# ---------------------------------------------------------------------------------------------- the TLB
sub("include/exec/cputlb.h", [
    (""" * @keep: the translations cached for @tag before are still valid
""", """ * @keep: the translations cached for @tag before are still valid
 * @from: the page tables until now
 * @root: the page tables from now on
"""),
    ("""void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep,
                        uint16_t idxmap);
""", """void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep, uint64_t from,
                        uint64_t root, uint16_t idxmap);

/* The jump cache @slot of this address space has code from @page, which is at @phys (a ram_addr_t). */
void tlb_code_page(CPUState *cpu, int slot, vaddr page, uint64_t phys);

/**
 * tlb_flush_changed:
 * @cpu: CPU context, must be the current one
 *
 * As tlb_flush() if the guest asks for it, and not because the memory map has
 * changed: forget everything that is not in the page tables any more.
 */
void tlb_flush_changed(CPUState *cpu);

/* target/i386/tcg/system/excp_helper.c: compare with the page tables */
bool x86_recheck_ok(CPUState *cs);
uint64_t x86_recheck_64(CPUState *cs, const CPUTLBCheck *k, uint64_t *used);
bool x86_recheck_code(CPUState *cs, vaddr page, uint64_t ram_addr, CPUTLBCheck *k);
""")])

sub("include/hw/core/cpu.h", [
    ("""            bool guarded;
        } arm;
""", """            bool guarded;
        } arm;
        /* See CPUTLBCheck; @bits is 0 if it is not known. */
        struct {
            uint64_t pte;
            uint32_t bits;
        } x86;
"""),
    ("""/*
 * Data elements that are per MMU mode, minus the bits accessed by
 * the TCG fast path.
 */
""", """/*
 * What the page tables of the guest said when an entry was made: the page
 * with some bits (the rights of all levels, the size), and the last entry of
 * the page tables.  0 if there is none.
 */
typedef struct CPUTLBCheck {
    uint64_t page;
    uint64_t pte;
} CPUTLBCheck;
#define TLB_CHECK_USED  1

/*
 * Data elements that are per MMU mode, minus the bits accessed by
 * the TCG fast path.
 */
"""),
    ("""    CPUTLBEntryFull *fulltlb;
} CPUTLBDesc;
""", """    CPUTLBEntryFull *fulltlb;
    CPUTLBCheck *check;
} CPUTLBDesc;
""")])

p = "accel/tcg/cputlb.c"
sub(p, [
    ("""typedef struct CPUTLBContext {
    uint32_t tag;
    bool used;
""", """/* The pages with code in the jump caches of an address space, and where they were */
#define TLB_CODE_PAGES_MIN  256
#define TLB_CODE_PAGES_MAX  16384
typedef struct CPUTLBCodePage {
    vaddr page;
    uint64_t phys;
} CPUTLBCodePage;

typedef struct CPUTLBCode {
    unsigned n, size;           /* @size is a power of two, or 0 before the first one */
    bool more;                  /* than there is place for */
    vaddr last;
    uint16_t *hash;             /* 1 + index in e[], or 0: twice @size */
    CPUTLBCodePage *e;
    CPUTLBCheck *check;         /* 0: the jump caches have nothing from there any more */
} CPUTLBCode;

typedef struct CPUTLBContext {
    uint32_t tag;
    bool used;
    bool tagged;                /* @tag still means this one for the guest */
    bool check;                 /* compare the TLB and the jump cache before use */
    uint8_t round;              /* see tlb_recheck_locked() */
    CPUTLBCode code;
"""),
    ("""    uint64_t clock;
    CPUTLBContext ctx[TLB_NB_CTX];
""", """    uint64_t clock;
    uint64_t root[TLB_NB_CTX];  /* the page tables of each one */
    CPUTLBCode kernel_code;     /* for the jump caches that are not private */
    CPUTLBContext ctx[TLB_NB_CTX];
"""),
    ("""#define TLB_NB_CTX TB_JC_CONTEXTS
""", """#define TLB_NB_CTX TB_JC_CONTEXTS
static int tlb_nb_ctx = TLB_NB_CTX;     /* how many of them are used */
"""),
    ("""    cs->cur = &cs->ctx[0];
    cs->cur->used = true;
""", """    cs->cur = &cs->ctx[0];
    cs->cur->used = true;
    cs->cur->tagged = true;
    cs->root[0] = -1;
"""),
    ("""    /* For all address spaces: flat_new() is not for several threads at once. */
    for (i = 0; i < TLB_NB_CTX; i++) {
""", """    /* For all address spaces: flat_new() is not for several threads at once. */
    for (i = 0; i < tlb_nb_ctx; i++) {
"""),
    ("""    desc->used[group / 64] |= 1ull << (group % 64);
""", """    if (unlikely(!((desc->used[group / 64] >> (group % 64)) & 1))) {
        memset(&desc->check[group << TLB_GROUP_BITS], 0, sizeof(CPUTLBCheck) << TLB_GROUP_BITS);
        desc->used[group / 64] |= 1ull << (group % 64);
    }
"""),
    ("""    desc->fulltlb = g_try_new(CPUTLBEntryFull, n);
    if (!fast->table || !desc->fulltlb) {
        g_free(fast->table);
        g_free(desc->fulltlb);
        return false;
    }
""", """    desc->fulltlb = g_try_new(CPUTLBEntryFull, n);
    desc->check = g_try_new(CPUTLBCheck, n);
    if (!fast->table || !desc->fulltlb || !desc->check) {
        g_free(fast->table);
        g_free(desc->fulltlb);
        g_free(desc->check);
        return false;
    }
"""),
    ("""    CPUTLBEntryFull *old_full = desc->fulltlb;
""", """    CPUTLBEntryFull *old_full = desc->fulltlb;
    CPUTLBCheck *old_check = desc->check;
"""),
    ("""        tmp.fulltlb[index] = old_full[i];
        tlb_mark_used(&tmp, index);
""", """        tmp.fulltlb[index] = old_full[i];
        tlb_mark_used(&tmp, index);
        tmp.check[index] = old_check[i];
"""),
    ("""    desc->fulltlb = tmp.fulltlb;
""", """    desc->fulltlb = tmp.fulltlb;
    desc->check = tmp.check;
"""),
    ("""    g_free(old.table);
    g_free(old_full);
""", """    g_free(old.table);
    g_free(old_full);
    g_free(old_check);
"""),
    ("""        g_free(cpu->neg.tlb.d[i]->fulltlb);
""", """        g_free(cpu->neg.tlb.d[i]->fulltlb);
        g_free(cpu->neg.tlb.d[i]->check);
"""),
    ("""                g_free(ctx->d[i].fulltlb);
""", """                g_free(ctx->d[i].fulltlb);
                g_free(ctx->d[i].check);
"""),
    ("""    desc->fulltlb[index] = *full;
    full = &desc->fulltlb[index];
""", """    desc->fulltlb[index] = *full;
    full = &desc->fulltlb[index];
    tlb_set_check(desc, index, addr_page, full);
"""),
    ("""            tmpf = *f1; *f1 = *f2; *f2 = tmpf;
""", """            tmpf = *f1; *f1 = *f2; *f2 = tmpf;
            tlb_set_check(cpu->neg.tlb.d[mmu_idx], index, tlb_untag(page) & TARGET_PAGE_MASK, f1);
"""),
    ("""static bool tlb_mmu_try_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
""", """/* For tlb_recheck_locked() */
static inline void tlb_set_check(CPUTLBDesc *desc, size_t index, vaddr page, const CPUTLBEntryFull *full)
{
    /* If it is not known, @pte is 0: always different */
    desc->check[index].page = page | full->extra.x86.bits | TLB_CHECK_USED;
    desc->check[index].pte = full->extra.x86.pte;
}

static bool tlb_mmu_try_alloc(CPUTLBDesc *desc, CPUTLBDescFast *fast, size_t n)
"""),
])
s = open(ROOT + p).read()
i = s.index("static CPUTLBContext *tlb_find_context(CPUState *cpu, uint32_t tag, bool *keep)\n")
j = s.index("void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep, uint16_t idxmap)\n", i)
k = s.index("\n}\n", j) + 3
new = r'''/*
 * The address space with these page tables, or an empty one.  @keep: the guest
 * says that everything known about number @tag is still right.
 */
static CPUTLBContext *tlb_find_context(CPUState *cpu, uint32_t tag, uint64_t root,
                                       bool *keep, bool *empty)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBContext *ctx, *best = NULL, *old = NULL, *same = NULL;

    /* The usual case: back to one that Linux has a number for */
    for (int i = 0; *keep && i < tlb_nb_ctx; i++) {
        if (cs->root[i] == root && cs->ctx[i].used && cs->ctx[i].tagged && cs->ctx[i].tag == tag) {
            return &cs->ctx[i];
        }
    }
    *keep = false;
    for (int i = 0; i < tlb_nb_ctx; i++) {
        ctx = &cs->ctx[i];
        if (ctx->used && ctx->tagged && ctx->tag == tag) {
            old = ctx;
        }
        if (ctx->used && cs->root[i] == root && (!same || ctx == old)) {
            same = ctx;
        }
        if (ctx != cs->cur &&
            (!best || (best->used && (!ctx->used ||
                                      ctx->last_used < best->last_used)))) {
            best = ctx;
        }
    }
    if (!best) {
        best = cs->cur;         /* there is only one */
    }
    if (old && old != same) {
        /* The number belongs to another one now. */
        old->tagged = false;
    }
    if (!same) {
        /* Take a new one, or the one that was not used for the longest time. */
        same = best;
        *empty = true;
        if (!same->used) {
            for (int i = 0; i < NB_MMU_MODES; i++) {
                if ((cs->idxmap >> i) & 1) {
                    tlb_mmu_init(&same->d[i], &same->f[i]);
                }
            }
            same->used = true;
        }
        cs->root[same - cs->ctx] = root;
    }
    same->tag = tag;
    same->tagged = true;
    return same;
}

static bool tlb_keep_on(CPUState *cpu)
{
    static int on = -1;

    if (unlikely(on < 0)) {
        const char *e = getenv("UWP_KEEP");

        /* The switch "Fast memory access" of the app is for both. */
        on = !(e && *e == '0') && tcg_wants_gapped_ram();
    }
    return on && x86_recheck_ok(cpu);
}

static void tlb_code_reset(CPUTLBCode *k)
{
    if (k->size > TLB_CODE_PAGES_MIN * 4) {
        /* The next program may be a small one. */
        g_free(k->check);
        k->size = k->n = 0;
    }
    if (k->n) {
        memset(k->hash, 0, 2 * k->size * sizeof(k->hash[0]));
        memset(k->check, 0, ROUND_UP(k->n, 64) * sizeof(k->check[0]));
        k->n = 0;
    }
    k->more = false;
    k->last = -1;
}

/* The place of @page in the hash table, or the one where it would be */
static inline unsigned tlb_code_hash(const CPUTLBCode *k, vaddr page)
{
    unsigned h = (uint32_t)(page >> TARGET_PAGE_BITS) * 0x9E3779B1u >> clz32(k->size);

    while (k->hash[h] && k->e[k->hash[h] - 1].page != page) {
        h = (h + 1) % (2 * k->size);
    }
    return h;
}

/* All places are in use: leave out those which are not needed any more, or make a larger table. */
static bool tlb_code_grow(CPUTLBCode *k)
{
    CPUTLBCode old = *k;
    unsigned live = 0;
    char *mem;

    for (unsigned i = 0; i < old.n; i++) {
        live += old.check[i].page != 0;
    }
    if (!k->size) {
        k->size = TLB_CODE_PAGES_MIN;
    } else if (live > k->size / 2 && k->size < TLB_CODE_PAGES_MAX) {
        k->size *= 2;
    } else if (live == k->size) {
        return false;
    }
    mem = g_try_malloc((size_t)k->size * (sizeof(k->check[0]) + sizeof(k->e[0]) + 2 * sizeof(k->hash[0])));
    if (!mem) {
        k->size = old.size;
        return false;
    }
    k->check = (CPUTLBCheck *)mem;
    k->e = (CPUTLBCodePage *)(k->check + k->size);
    k->hash = (uint16_t *)(k->e + k->size);
    memset(k->check, 0, k->size * sizeof(k->check[0]));
    memset(k->hash, 0, 2 * k->size * sizeof(k->hash[0]));
    k->n = 0;
    for (unsigned i = 0; i < old.n; i++) {
        if (old.check[i].page) {
            k->e[k->n] = old.e[i];
            k->check[k->n] = old.check[i];
            k->n++;
            k->hash[tlb_code_hash(k, old.e[i].page)] = k->n;
        }
    }
    if (old.size) {
        g_free(old.check);
    }
    return true;
}

void tlb_code_page(CPUState *cpu, int slot, vaddr page, uint64_t phys)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBCode *k = (tb_jc_private_slots >> slot) & 1 ? &cs->cur->code : &cs->kernel_code;
    unsigned h, i;

    page &= TARGET_PAGE_MASK;
    phys &= TARGET_PAGE_MASK;
    if (page == k->last && k->n) {
        return;
    }
    h = k->size ? tlb_code_hash(k, page) : 0;
    if (k->size && k->hash[h]) {
        i = k->hash[h] - 1;
        if (k->e[i].phys != phys || !k->check[i].page) {
            k->e[i].phys = phys;
            k->check[i].page = page | TLB_CHECK_USED;
            k->check[i].pte = 0;
        }
        k->last = page;
        return;
    }
    if (k->n == k->size) {
        if (k->more || !tlb_code_grow(k)) {
            k->more = true;
            return;
        }
        h = tlb_code_hash(k, page);
    }
    i = k->n++;
    k->hash[h] = k->n;
    k->e[i].page = page;
    k->e[i].phys = phys;
    /* See x86_recheck_code(): the first time it looks at everything. */
    k->check[i].page = page | TLB_CHECK_USED;
    k->check[i].pte = 0;
    k->last = page;
}

/* Compare all entries of the current address space with the page tables. */
static void tlb_recheck_locked(CPUState *cpu, uint16_t idxmap)
{
    uint64_t turn = 0xfull << 4 * (cpu->neg.tlb.c.ctxs->cur->round++ % 16);

    tlb_forget_stack(cpu);
    for (uint16_t work = idxmap & cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int m = ctz32(work);
        CPUTLBDesc *desc = cpu->neg.tlb.d[m];
        CPUTLBDescFast *fast = &cpu->neg.tlb.f[TLB_F(m)];

        desc->n_evicted /= 2;
        desc->vindex = 0;
        for (int i = 0; i < CPU_VTLB_SIZE; i++) {
            flat_drop_both_locked(desc, &desc->vtable[i]);
        }
        memset(desc->vtable, -1, sizeof(desc->vtable));

        QEMU_BUILD_BUG_ON(TLB_GROUP_BITS != 6);
        for (int i = 0; i < ARRAY_SIZE(desc->used); i++) {
            for (uint64_t used = desc->used[i]; used; used &= used - 1) {
                unsigned b = ctz64(used);
                size_t first = (size_t)(i * 64 + b) << TLB_GROUP_BITS;
                uint64_t any, differ;

                __builtin_prefetch(&desc->check[first + 128]);
                __builtin_prefetch(&desc->check[first + 132]);
                differ = x86_recheck_64(cpu, &desc->check[first], &any);
                differ |= any & turn;
                if (differ == any) {
                    desc->used[i] &= ~(1ull << b);
                }
                for (; differ; differ &= differ - 1) {
                    size_t n = first + ctz64(differ);

                    flat_drop_both_locked(desc, &fast->table[n]);
                    memset(&fast->table[n], -1, sizeof(CPUTLBEntry));
                    desc->check[n].page = 0;
                }
            }
        }
    }
}

/* The same for the pages with code. */
static void tlb_recheck_code(CPUState *cpu, bool private)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;
    CPUTLBCode *k = private ? &cs->cur->code : &cs->kernel_code;
    unsigned changed = 0;

    tb_ras_clear(cpu);
    if (k->more) {
        tlb_clear_jmp_cache(cpu, private);
        return;
    }
    for (unsigned first = 0; first < k->n; first += 64) {
        uint64_t any, differ = x86_recheck_64(cpu, &k->check[first], &any);

        for (; differ; differ &= differ - 1) {
            unsigned i = first + ctz64(differ);

            if (x86_recheck_code(cpu, k->e[i].page, k->e[i].phys, &k->check[i])) {
                continue;
            }
            if (++changed > 64) {
                tlb_clear_jmp_cache(cpu, private);
                return;
            }
            k->check[i].page = 0;
            k->last = -1;
            for (uint32_t m = private ? tb_jc_private_slots : ~tb_jc_private_slots; m; m &= m - 1) {
                CPUJumpCache *jc = cpu->tb_jmp_cache[ctz32(m)];

                if (jc != tb_jc_none) {
                    tb_jc_clear_page(jc, k->e[i].page);
                }
            }
        }
    }
}

void tlb_switch_context(CPUState *cpu, uint32_t tag, bool keep, uint64_t from,
                        uint64_t root, uint16_t idxmap)
{
    CPUTLBCommon *c = &cpu->neg.tlb.c;
    CPUTLBContexts *cs = c->ctxs;
    CPUTLBContext *cur = cs->cur, *next;
    bool empty = false;
    uint16_t work;

    assert_cpu_is_self(cpu);
    tcg_debug_assert(!cs->idxmap || cs->idxmap == idxmap);
    cs->idxmap = idxmap;

    cs->root[cur - cs->ctx] = from;
    if (!tlb_keep_on(cpu)) {
        /* Without the page tables only the number counts. */
        root = -1 - (uint64_t)tag;
        cs->root[cur - cs->ctx] = -1 - (uint64_t)cur->tag;
    }
    next = tlb_find_context(cpu, tag, root, &keep, &empty);
    if (next != cur) {
        tb_ras_clear(cpu);
        qemu_spin_lock(&c->lock);
        tlb_forget_stack(cpu);
        for (work = idxmap; work != 0; work &= work - 1) {
            int i = ctz32(work);

            cur->f[i] = cpu->neg.tlb.f[TLB_F(i)];
            cpu->neg.tlb.f[TLB_F(i)] = next->f[i];
            cpu->neg.tlb.d[i] = &next->d[i];
            if (i == 2 && tcg_flat) {
                bool user = cpu->neg.flat_cur ==
                            (uintptr_t)cpu->neg.flat[1][0] + FLAT_BASE_BIAS;

                cpu->neg.flat[1][0] = next->d[i].flat[0];
                cpu->neg.flat[1][1] = next->d[i].flat[1];
                cpu_flat_mode(cpu, user);
            }
        }
        cur->dirty = c->dirty & idxmap;
        c->dirty = (c->dirty & ~idxmap) | next->dirty;
        cs->cur = next;
        qemu_spin_unlock(&c->lock);

        cur->last_used = ++cs->clock;
        for (uint32_t m = tb_jc_private_slots; m; m &= m - 1) {
            int i = ctz32(m);

            cpu->tb_jmp_cache[i] = next->jc[i] ? next->jc[i] : tb_jc_none;
            cpu->tb_link_page[i] = cpu->tb_jmp_cache[i]->link_page;
        }
        empty |= next->stale;
        if (next->jc_stale && !empty) {
            tlb_clear_jmp_cache(cpu, true);
        }
        keep &= !next->check;
        next->stale = next->jc_stale = next->check = false;
    }
    if (!keep) {
        /* The upper parts of the page tables can be different, too. */
        tlb_walk_flush(cpu, false);
        empty |= !tlb_keep_on(cpu);
    }

    work = (empty ? idxmap : 0) | cs->nonglobal;
    work &= c->dirty;
    if (cs->nb_ng) {
        qemu_spin_lock(&c->lock);
        tlb_forget_stack(cpu);
        for (int k = 0; k < cs->nb_ng; k++) {
            int i = cs->ng[k] & ~TARGET_PAGE_MASK;
            vaddr page = cs->ng[k] & TARGET_PAGE_MASK;

            if (!((work >> i) & 1)) {
                tlb_flush_entry_locked(cpu->neg.tlb.d[i], tlb_entry(cpu, i, page), page);
                tlb_flush_vtlb_page_mask_locked(cpu->neg.tlb.d[i], page, -1);
            }
        }
        cs->nb_ng = 0;
        qemu_spin_unlock(&c->lock);
    }
    if (work) {
        qemu_spin_lock(&c->lock);
        c->dirty &= ~work;
        cs->nonglobal = 0;
        for (; work != 0; work &= work - 1) {
            tlb_flush_one_mmuidx_locked(cpu, ctz32(work));
        }
        qemu_spin_unlock(&c->lock);
    }
    if (empty) {
        if (tcg_flat && (idxmap & (1 << 2))) {
            flat_trim(cpu->neg.flat[1][0]);
            flat_trim(cpu->neg.flat[1][1]);
        }
        tlb_clear_jmp_cache(cpu, true);
    } else if (!keep) {
        qemu_spin_lock(&c->lock);
        tlb_recheck_locked(cpu, idxmap);
        qemu_spin_unlock(&c->lock);
        tlb_recheck_code(cpu, true);
    }
    if (unlikely(cs->nonglobal_code)) {
        tlb_clear_jmp_cache(cpu, false);
    }
}

void tlb_flush_changed(CPUState *cpu)
{
    CPUTLBCommon *c = &cpu->neg.tlb.c;
    CPUTLBContexts *cs = c->ctxs;

    assert_cpu_is_self(cpu);
    if (!cs->idxmap || !tlb_keep_on(cpu)) {
        tlb_flush(cpu);
        return;
    }
    tlb_walk_flush(cpu, false);
    qemu_spin_lock(&c->lock);
    if (cs->nonglobal_code || cs->nonglobal) {
        /* From the time before Linux has switched on global pages: those of the kernel have to be marked as such. */
        for (uint16_t work = c->dirty & ~cs->idxmap; work != 0; work &= work - 1) {
            tlb_flush_one_mmuidx_locked(cpu, ctz32(work));
        }
        c->dirty &= cs->idxmap;
        cs->nonglobal = 0;
        cs->nb_ng = 0;
    }
    tlb_recheck_locked(cpu, ALL_MMUIDX_BITS);
    qemu_spin_unlock(&c->lock);
    tlb_recheck_code(cpu, true);
    if (cs->nonglobal_code) {
        cs->nonglobal_code = false;
        tlb_clear_jmp_cache(cpu, false);
    } else {
        tlb_recheck_code(cpu, false);
    }
    for (int i = 0; i < tlb_nb_ctx; i++) {
        cs->ctx[i].check = &cs->ctx[i] != cs->cur;
    }
}
'''
s = s[:i] + new + s[k:]
# the pages with code are forgotten together with the jump caches
a = """    for (; m; m &= m - 1) {
        tb_jc_clear(cpu->tb_jmp_cache[ctz32(m)]);
    }
    tb_ras_clear(cpu);
}
"""
if s.count(a) != 1:
    sys.exit("keep.py: tlb_clear_jmp_cache() not found")
s = s.replace(a, """    for (; m; m &= m - 1) {
        tb_jc_clear(cpu->tb_jmp_cache[ctz32(m)]);
    }
    tlb_code_reset(private ? &cpu->neg.tlb.c.ctxs->cur->code : &cpu->neg.tlb.c.ctxs->kernel_code);
    tb_ras_clear(cpu);
}
""")
a = "static void tlb_clear_jmp_cache(CPUState *cpu, bool private)\n"
if s.count(a) != 1:
    sys.exit("keep.py: tlb_clear_jmp_cache() not found")
s = s.replace(a, "static void tlb_code_reset(CPUTLBCode *k);\n\n" + a)
open(ROOT + p, "w").write(s)
print("keep: %s OK" % p)

sub("accel/tcg/flat.c.inc", [("""    /* For each virtual CPU: the kernel, and the programs; and one for flat_try() */
    flat_area_size = tcg_max_ctxs * 2 * (2 * user + TLB_NB_CTX * user) + MiB;
    flat_area = flat_reserve(flat_area_size);
    if (!flat_area) {
""", """    /* For each virtual CPU: the kernel, and the programs; and one for flat_try() */
    for (;; tlb_nb_ctx /= 2) {
        flat_area_size = tcg_max_ctxs * 2 * (2 * user + tlb_nb_ctx * user) + MiB;
        flat_area = flat_reserve(flat_area_size);
        if (flat_area || tlb_nb_ctx <= 4) {
            break;
        }
    }
    if (!flat_area) {
"""), ("""    if (done) {
        return;
    }
    done = true;
    if (!tcg_wants_gapped_ram()) {
""", """    if (done) {
        return;
    }
    done = true;
    if (getenv("UWP_SPACES")) {
        tlb_nb_ctx = MIN(MAX(atoi(getenv("UWP_SPACES")), 1), TLB_NB_CTX);
    }
    if (!tcg_wants_gapped_ram()) {
""")])

# ---------------------------------------------------------------------------------------------- the jump caches
sub("accel/tcg/tb-jmp-cache.h", [("""#define TB_JC_CONTEXTS   8
""", """#define TB_JC_CONTEXTS   16
"""), ("""void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc);
""", """void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc, tb_page_addr_t phys);
""")])
sub("accel/tcg/tb-jmp-cache.c", [("""void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc)
{
""", """void tb_link_set_valid(CPUState *cpu, int slot, uint32_t id, vaddr pc, tb_page_addr_t phys)
{
"""), ("""    jc->link_page[id] = pc | TB_LINK_LOW;
}
""", """    jc->link_page[id] = pc | TB_LINK_LOW;
    tlb_code_page(cpu, slot, pc, phys);
}
"""), ("""    tb_jc_filter_add(jc, pc);
    if (tb_page_addr1(tb) != -1) {
        tb_jc_filter_add(jc, pc + TARGET_PAGE_SIZE);
    }
""", """    tb_jc_filter_add(jc, pc);
    if (tb_page_addr1(tb) != -1) {
        tb_jc_filter_add(jc, pc + TARGET_PAGE_SIZE);
    }
    tlb_code_page(cpu, slot, pc, tb_page_addr0(tb));
    if (tb_page_addr1(tb) != -1) {
        tlb_code_page(cpu, slot, pc + TARGET_PAGE_SIZE, tb_page_addr1(tb));
    }
"""), ('''#include "exec/exec-all.h"
''', '''#include "exec/exec-all.h"
#include "exec/cputlb.h"
''')])
sub("accel/tcg/cpu-exec.c", [("""                tb_link_set_valid(cpu, slot, id,
                                  (pc & TARGET_PAGE_MASK) + TARGET_PAGE_SIZE);
""", """                tb_link_set_valid(cpu, slot, id,
                                  (pc & TARGET_PAGE_MASK) + TARGET_PAGE_SIZE, tb_page_addr1(tb));
"""), ("""                tb_link_set_valid(cpu, slot, id, pc);
""", """                tb_link_set_valid(cpu, slot, id, pc, tb_page_addr0(tb));
""")])
