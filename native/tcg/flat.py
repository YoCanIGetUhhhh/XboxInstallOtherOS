#!/usr/bin/env python3
"""flat.py <qemu-src> (after bail.py, gap.py): the address check of generated code needs 6 instructions in place of 9, and 2 reads in place of 4.

Now there is a table with one entry of 8 bytes for each page a program can have: the distance from the address in the
guest to the one in the host.  It has 256 GB for each address space, but only the parts that are used take up memory: the
first access to another part causes an exception, and then this part gets its memory.  So nothing has to be compared, and
the table and its size do not have to be read first.

A page that cannot be accessed directly has a distance that makes the sum negative and sets bit 12 of it.  Bit 12 is also
set if an access goes over the end of a page: it is the gap between two pages in the memory of the host, see gap.py.  For
one access of up to 8 bytes this is not checked, it causes an exception.  Then the block is translated again with a check.

The old TLB is still there for everything else.  An entry of the table is only valid while the TLB has the page.
"""
import re, sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("flat.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("flat: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Data
# ---------------------------------------------------------------------------------------------------------------------
sub("include/hw/core/cpu.h", [
("""    uint8_t pad[63 - (CPU_NEG_FIRST + sizeof(CPUTLB) + 63) % 64];
""", """    uint8_t pad[63 - (CPU_NEG_FIRST + sizeof(CPUTLB) + 32 + 63) % 64];
"""),
("""    IcountDecr icount_decr;
    bool can_do_io;
    /* MXCSR""", """    /*
     * The distance from the guest to the host for each page, see
     * tlb_flat_init().  [0] is for the kernel, [1] for user programs; for
     * reads and for writes.  Entry 0 is the page at address 0.
     */
    int64_t *flat[2][2];
    IcountDecr icount_decr;
    bool can_do_io;
    /* MXCSR"""),
("""QEMU_BUILD_BUG_ON(sizeof(CPUNegativeOffsetState) -
                  offsetof(CPUNegativeOffsetState, stack_page) != 64);
""", """QEMU_BUILD_BUG_ON(sizeof(CPUNegativeOffsetState) -
                  offsetof(CPUNegativeOffsetState, stack_page) != 96);
"""),
])
s = open(ROOT + "include/hw/core/cpu.h").read()
a = "typedef struct CPUTLBDesc {\n"
if s.count(a) != 1:
    sys.exit("flat.py: CPUTLBDesc")
s = s.replace(a, a + """    /* See CPUNegativeOffsetState.flat; NULL if there is none for this mode */
    int64_t *flat[2];
""")
open(ROOT + "include/hw/core/cpu.h", "w").write(s)

sub("include/tcg/tcg.h", [("""void tcg_x86_slow_access(""", """/* Is there a table with the distance to the host for each page, see flat.c.inc? */
extern bool tcg_flat;
/* Generated code with an access that has caused an exception, or 0 */
extern uintptr_t tcg_flat_crossing;
/* The checks that a block needs in addition, see tb_note_crossing() */
#define TB_CHECK_RANGE  1       /* accesses can go over the end of a page */
#define TB_CHECK_NONE   2       /* ... of a page which is not in the table */
/* An exception in generated code or in the table: true to go on at *@pc */
bool tcg_flat_exception(uintptr_t addr, uintptr_t *pc);
/*
 * Generated code which reads from @addr with the stack pointer @stack.  Returns
 * TCG_FLAT_SLOW if an exception has led to the slow path.
 */
extern uint64_t (*tcg_flat_test)(const void *addr, void *stack);
#define TCG_FLAT_SLOW  0x51

void tcg_x86_slow_access(""")])
s = open(ROOT + "include/tcg/tcg.h").read()
a = "    TCGLabel *exitreq_label;"
if s.count(a) != 1:
    sys.exit("flat.py: exitreq_label")
s = s.replace(a, "    uint8_t range_checks;       /* TB_CHECK_RANGE | TB_CHECK_NONE */\n" + a)
open(ROOT + "include/tcg/tcg.h", "w").write(s)

sub("include/exec/translation-block.h", [("""#define TB_STORE_NONE     0
""", """    /* TB_CHECK_RANGE | TB_CHECK_NONE, see tb_note_crossing() */
    uint8_t range_checks;
    /* There is or will be a better one, with more checks. */
    bool superseded;
#define TB_STORE_NONE     0
""")])

# ---------------------------------------------------------------------------------------------------------------------
# 2. The table
# ---------------------------------------------------------------------------------------------------------------------
FLAT_C = r'''/*
 * flat.c.inc - for each page of an address space, the distance from the guest to the host
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#include "qemu/units.h"
#include "qemu/timer.h"
#ifndef _WIN32
#include <sys/mman.h>
#include <signal.h>
#include <ucontext.h>
#endif

bool tcg_flat;
uint64_t (*tcg_flat_test)(const void *addr, void *stack);
uintptr_t tcg_flat_crossing;
extern unsigned int tcg_max_ctxs;
static int tcg_flat_crossing_check;

/* The parts that get their memory at once: 16 KB of the table are 8 MB of the guest. */
#define FLAT_CHUNK          (16 * KiB)
#define FLAT_CHUNK_PAGES    (FLAT_CHUNK / 8)
/* The upper half is for the kernel */
#define FLAT_HALF           (INT64_C(1) << (47 - TARGET_PAGE_BITS))
/*
 * After another program had an address space, its table does not keep more parts
 * than this if the tables of the virtual CPU have more than FLAT_BUDGET.
 */
#define FLAT_KEEP           32
#define FLAT_BUDGET         1024
/* With so many parts, a table starts again. */
#define FLAT_LIMIT          2048
#define FLAT_MAX_TABLES     (2 * 2 * 256)

typedef struct FlatTable {
    uintptr_t start, end;       /* what belongs to it, also in front and behind */
    int64_t *e;                 /* entry 0 */
    int64_t lo, hi;             /* the first entry, and the one after the last */
    uint32_t nb_chunks, max_chunks;
    int32_t *chunks;            /* those which have memory, by the number of their first entry / FLAT_CHUNK_PAGES */
    uint32_t *total;            /* for all tables of the virtual CPU */
} FlatTable;

static FlatTable flat_tables[FLAT_MAX_TABLES];
static unsigned flat_nb_tables;
/* A table has reached FLAT_LIMIT. */
static bool flat_full;

/*
 * What an entry has if generated code cannot use the page @n: the sum with an
 * address in it is negative (without an overflow, the flags tell it to JL),
 * bit 12 is set in it, and no host has memory there.
 */
static inline int64_t flat_none(int64_t n)
{
    return -(INT64_C(1) << 48) + TARGET_PAGE_SIZE - n * TARGET_PAGE_SIZE;
}

static void *flat_reserve(size_t size)
{
#ifdef _WIN32
    return VirtualAlloc(NULL, size, MEM_RESERVE, PAGE_READWRITE);
#else
    void *p = mmap(NULL, size, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);

    return p == MAP_FAILED ? NULL : p;
#endif
}

static bool flat_commit(void *p)
{
#ifdef _WIN32
    return VirtualAlloc(p, FLAT_CHUNK, MEM_COMMIT, PAGE_READWRITE);
#else
    if (mprotect(p, FLAT_CHUNK, PROT_READ | PROT_WRITE)) {
        return false;
    }
#ifdef MADV_POPULATE_WRITE
    /* In place of a page fault for each page: all are written soon. */
    madvise(p, FLAT_CHUNK, MADV_POPULATE_WRITE);
#endif
    return true;
#endif
}

static void flat_decommit(void *p)
{
#ifdef _WIN32
    VirtualFree(p, FLAT_CHUNK, MEM_DECOMMIT);
#else
    if (mmap(p, FLAT_CHUNK, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED, -1, 0) != p) {
        abort();
    }
#endif
}

/* The addresses for all tables */
#define FLAT_GUARD          (64 * KiB)
static char *flat_area;
static size_t flat_area_size;

/* A table for the pages from @lo to @hi.  Only for the main thread. */
static int64_t *flat_new(int64_t lo, int64_t hi, uint32_t *total)
{
    const size_t guard = FLAT_GUARD;
    size_t size = (hi - lo) * 8 + 2 * guard;
    unsigned i = qatomic_read(&flat_nb_tables);
    FlatTable *t = &flat_tables[i];
    void *p = flat_area;

    if (i == FLAT_MAX_TABLES || size > flat_area_size) {
        return NULL;
    }
    flat_area += size;
    flat_area_size -= size;
    t->start = (uintptr_t)p;
    t->end = t->start + size;
    t->lo = lo;
    t->hi = hi;
    t->e = (int64_t *)(t->start + guard) - lo;
    t->max_chunks = 2 * FLAT_LIMIT;
    t->total = total;
    t->chunks = g_new(int32_t, t->max_chunks);
    qatomic_store_release(&flat_nb_tables, i + 1);
    return t->e;
}

static FlatTable *flat_table(const int64_t *e)
{
    for (unsigned i = 0; i < flat_nb_tables; i++) {
        if (flat_tables[i].e == e) {
            return &flat_tables[i];
        }
    }
    return NULL;
}

/* All entries are flat_none().  Another address space comes: give back the memory if there is much of it. */
static void flat_trim(const int64_t *e)
{
    FlatTable *t = e ? flat_table(e) : NULL;

    if (t && t->nb_chunks > FLAT_KEEP && (*t->total > FLAT_BUDGET || t->nb_chunks > FLAT_LIMIT)) {
        *t->total -= t->nb_chunks;
        for (unsigned i = 0; i < t->nb_chunks; i++) {
            flat_decommit(t->e + (int64_t)t->chunks[i] * FLAT_CHUNK_PAGES);
        }
        t->nb_chunks = 0;
    }
}

/* The first use of a part */
static bool flat_first_use(uintptr_t addr)
{
    unsigned n = qatomic_load_acquire(&flat_nb_tables);

    for (unsigned i = 0; i < n; i++) {
        FlatTable *t = &flat_tables[i];
        int64_t k, *e;

        if (addr < t->start || addr >= t->end) {
            continue;
        }
        k = ((int64_t)(addr - (uintptr_t)t->e) >> 3) & -(int64_t)FLAT_CHUNK_PAGES;
        if (k < t->lo || k >= t->hi || t->nb_chunks == t->max_chunks) {
            return false;
        }
        e = t->e + k;
        if (!flat_commit(e)) {
            return false;
        }
        for (int j = 0; j < FLAT_CHUNK_PAGES; j++) {
            e[j] = flat_none(k + j);
        }
        t->chunks[t->nb_chunks++] = k / FLAT_CHUNK_PAGES;
        ++*t->total;
        if (t->nb_chunks > FLAT_LIMIT) {
            flat_full = true;
        }
        return true;
    }
    return false;
}

/* The conditional jump after the instruction which has read the table: see tcg_out_flat_check() */
static const uint8_t *flat_find_jump(const uint8_t *p)
{
    p += 3;                                 /* add */
    for (int i = 0; i < 3; i++) {
        if (p[0] == 0x0f && (p[1] & 0xf0) == 0x80) {
            return p;
        }
        p += (p[0] & 0xf0) == 0x40;         /* REX */
        switch (p[0]) {
        case 0x8d:                          /* lea */
            p += 2 + ((p[1] & 7) == 4) + (p[1] >> 6 == 1 ? 1 : p[1] >> 6 == 2 ? 4 : 0);
            break;
        case 0xf6:                          /* test r8, imm8 */
            p += 3;
            break;
        case 0xf7:                          /* test r32, imm32 */
            p += 6;
            break;
        case 0xa9:                          /* test eax, imm32 */
            p += 5;
            break;
        case 0x0f:                          /* bt r32, imm8 */
            if (p[1] != 0xba) {
                return NULL;
            }
            p += 4;
            break;
        default:
            return NULL;
        }
    }
    return p[0] == 0x0f && (p[1] & 0xf0) == 0x80 ? p : NULL;
}

/*
 * An access was not possible: @addr in the host, by the instruction at *@pc.
 * Called from the handler for exceptions.
 */
bool tcg_flat_exception(uintptr_t addr, uintptr_t *pc)
{
    const uint8_t *p = (const uint8_t *)*pc, *jump;
    bool crossing = false;

    if (!tcg_flat) {
        return false;
    }
    if (flat_first_use(addr)) {
        return true;
    }
    if (!in_code_gen_buffer(p - tcg_splitwx_diff)) {
        return false;
    }
    if ((p[0] & 0xf8) == 0x48 && p[1] == 0x8b && (p[2] & 0xc7) == 4 && p[3] >> 6 == 3) {
        /* The table has no place for this address. */
        jump = flat_find_jump(p + 4);
    } else {
        /* The access itself: the jump is in front of it. */
        jump = p - 6;
        crossing = true;
    }
    if (!jump || jump[0] != 0x0f || (jump[1] != 0x8c && jump[1] != 0x85 && jump[1] != 0x82)) {
        return false;
    }
    /* Go on as if the check had failed. */
    p = jump + 6 + (int32_t)ldl_le_p(jump + 2);
    if (!in_code_gen_buffer(p - tcg_splitwx_diff)) {
        return false;
    }
    if (crossing) {
        tcg_flat_crossing_check = addr - ram_gapped_start < ram_gapped_size ? TB_CHECK_RANGE : TB_CHECK_NONE;
        qatomic_set(&tcg_flat_crossing, *pc);
    }
    *pc = (uintptr_t)p;
    return true;
}

#ifdef _WIN32
static LONG CALLBACK flat_handler(PEXCEPTION_POINTERS info)
{
    EXCEPTION_RECORD *r = info->ExceptionRecord;
    uintptr_t pc = info->ContextRecord->Rip;

    if (r->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && r->NumberParameters >= 2 &&
        tcg_flat_exception(r->ExceptionInformation[1], &pc)) {
        info->ContextRecord->Rip = pc;
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

static bool flat_handler_init(void)
{
    return AddVectoredExceptionHandler(1, flat_handler);
}
#else
static struct sigaction flat_old[2];

static void flat_handler(int sig, siginfo_t *info, void *context)
{
    ucontext_t *uc = context;
    uintptr_t pc = uc->uc_mcontext.gregs[REG_RIP];

    if (tcg_flat_exception(info->si_code == SI_KERNEL ? 0 : (uintptr_t)info->si_addr, &pc)) {
        uc->uc_mcontext.gregs[REG_RIP] = pc;
        return;
    }
    /* Not from here: it happens again. */
    sigaction(sig, &flat_old[sig == SIGBUS], NULL);
}

static bool flat_handler_init(void)
{
    struct sigaction sa = { .sa_sigaction = flat_handler, .sa_flags = SA_SIGINFO | SA_NODEFER };

    sigemptyset(&sa.sa_mask);
    return sigaction(SIGSEGV, &sa, &flat_old[0]) == 0 && sigaction(SIGBUS, &sa, &flat_old[1]) == 0;
}
#endif

/*
 * The file with the number of starts in a row which have ended within the first
 * seconds, from the environment variable UWP_FLAT_MARK.  After two of them the
 * tables are not used any more: maybe this system does not like the exceptions.
 */
static FILE *flat_mark_open(bool wr)
{
#ifdef _WIN32
    /* getenv() does not see what the program has set after its start. */
    wchar_t path[600];
    DWORD n = GetEnvironmentVariableW(L"UWP_FLAT_MARK", path, ARRAY_SIZE(path));

    return n == 0 || n >= ARRAY_SIZE(path) ? NULL : _wfopen(path, wr ? L"wb" : L"rb");
#else
    const char *path = getenv("UWP_FLAT_MARK");

    return path && path[0] ? fopen(path, wr ? "wb" : "rb") : NULL;
#endif
}

static int flat_mark_read(void)
{
    FILE *f = flat_mark_open(false);
    int c = f ? fgetc(f) : '0';

    if (f) {
        fclose(f);
    }
    return c >= '0' && c <= '9' ? c - '0' : 0;
}

static void flat_mark_write(int n)
{
    FILE *f = flat_mark_open(true);

    if (f) {
        fputc('0' + n, f);
        fclose(f);
    }
}

static void flat_works(void *opaque)
{
    flat_mark_write(0);
}

/* Do exceptions in generated code go on where they should? */
static bool flat_try(void)
{
    /* As in tb_ras_init(): the exception needs some of it. */
    const size_t size = 64 * KiB;
    char *stack = qemu_memalign(size, size);
    uint32_t total = 0;
    int64_t *e = flat_new(0, FLAT_CHUNK_PAGES, &total);
    bool ok = e != NULL;

    /* An entry that does not exist yet */
    ok = ok && tcg_flat_test(e + 5, stack + size - 256) == (uint64_t)flat_none(5) && total == 1;
    /* The gap behind the first page of the guest */
    ok = ok && tcg_flat_test((void *)(ram_gapped_start + TARGET_PAGE_SIZE), stack + size - 256) == TCG_FLAT_SLOW;
    /* No address */
    ok = ok && tcg_flat_test((void *)(uintptr_t)flat_none(0), stack + size - 256) == TCG_FLAT_SLOW;
    ok = ok && tcg_flat_test((void *)ram_gapped_start, stack + size - 256) == ldq_he_p((void *)ram_gapped_start);
    qatomic_set(&tcg_flat_crossing, 0);
    qemu_vfree(stack);
    return ok;
}

/* Before the first vCPU is made: can this be used here? */
static void tlb_flat_init(void)
{
    static bool done;
    const size_t user = FLAT_HALF * 8 + 2 * FLAT_GUARD;
    const char *msg = NULL;
    int starts;

    if (done) {
        return;
    }
    done = true;
    if (!tcg_wants_gapped_ram()) {
        msg = "off";
    } else if (!ram_gapped_size || qemu_real_host_page_size() != TARGET_PAGE_SIZE) {
        msg = "not used, the memory has no gaps";
    } else if (flat_mark_read() >= 2) {
        msg = "not used, because of the last starts";
    }
    if (msg) {
        fprintf(stderr, "memory table: %s\n", msg);
        return;
    }

    /* For each virtual CPU: the kernel, and the programs; and one for flat_try() */
    flat_area_size = tcg_max_ctxs * 2 * (2 * user + TLB_NB_CTX * user) + MiB;
    flat_area = flat_reserve(flat_area_size);
    if (!flat_area) {
        fprintf(stderr, "memory table: not used, no addresses\n");
        return;
    }
    starts = flat_mark_read();
    flat_mark_write(starts + 1);
    tcg_flat = flat_handler_init();
    if (tcg_flat) {
        tcg_flat = flat_try();
    }
    if (!tcg_flat) {
        fprintf(stderr, "memory table: not used, the test has failed\n");
        return;
    }
    fprintf(stderr, "memory table: on\n");
    timer_mod(timer_new_ms(QEMU_CLOCK_REALTIME, flat_works, NULL),
              qemu_clock_get_ms(QEMU_CLOCK_REALTIME) + 30000);
}

static bool flat_mode(int mmu_idx)
{
    /* See tcg_flat_table() */
    return mmu_idx == 0 || mmu_idx == 2 || mmu_idx == 3;
}

/* The tables of an address space */
static void tlb_flat_alloc(CPUState *cpu, CPUTLBDesc *d, bool kernel)
{
    static uint32_t totals[256];
    uint32_t *total = &totals[cpu->cpu_index % ARRAY_SIZE(totals)];

    if (!tcg_flat) {
        return;
    }
    for (int wr = 0; wr < 2; wr++) {
        if (kernel) {
            d[0].flat[wr] = flat_new(-FLAT_HALF, FLAT_HALF, total);
        }
        d[2].flat[wr] = d[3].flat[wr] = flat_new(0, FLAT_HALF, total);
        if ((kernel && !d[0].flat[wr]) || !d[2].flat[wr]) {
            error_report("no addresses left for the tables of the memory");
            exit(1);
        }
    }
}

/*
 * The table has a page only if an entry of the TLB allows to use it directly:
 * without flags, see tlb_tag(), and in the memory with gaps.
 */
static inline bool flat_entry_ok(const CPUTLBEntry *te, uint64_t tag)
{
    return tag >> (64 - TARGET_PAGE_BITS) == 0 &&
           te->addend + (tag << TARGET_PAGE_BITS) - ram_gapped_start < ram_gapped_size;
}

static inline int64_t flat_page(uint64_t tag)
{
    return (int64_t)(tag << TARGET_PAGE_BITS) >> TARGET_PAGE_BITS;
}

static inline void flat_set_locked(CPUTLBDesc *desc, const CPUTLBEntry *te, bool wr)
{
    uint64_t tag = wr ? te->addr_write : te->addr_read;

    if (desc->flat[wr] && flat_entry_ok(te, tag)) {
        qatomic_set(&desc->flat[wr][flat_page(tag)], te->addend);
    }
}

/* This entry is about to change, or to be used for something else. */
static inline void flat_drop_locked(CPUTLBDesc *desc, const CPUTLBEntry *te, bool wr)
{
    uint64_t tag = wr ? te->addr_write : te->addr_read;

    if (desc->flat[wr] && flat_entry_ok(te, tag)) {
        qatomic_set(&desc->flat[wr][flat_page(tag)], flat_none(flat_page(tag)));
    }
}

static inline void flat_drop_both_locked(CPUTLBDesc *desc, const CPUTLBEntry *te)
{
    flat_drop_locked(desc, te, false);
    flat_drop_locked(desc, te, true);
}

/* Too many parts have memory: forget all pages of the modes with this table. */
static void tlb_flat_limit(CPUState *cpu)
{
    flat_full = false;
    for (int k = 0; k < 2; k++) {
        for (int wr = 0; wr < 2; wr++) {
            FlatTable *t = flat_table(cpu->neg.flat[k][wr]);

            if (t && t->nb_chunks > FLAT_LIMIT) {
                tlb_flush_by_mmuidx(cpu, k ? 1 << 2 | 1 << 3 : 1 << 0);
                flat_trim(t->e);
            }
        }
    }
}

/*
 * After an access that generated code could not do: does the table have the
 * page now?  Modes with the same address space share a table, so the TLB can
 * have it while the table has not.
 */
static bool tlb_flat_refresh(CPUState *cpu, int mmu_idx, vaddr addr, bool wr);

void tb_note_exception(void)
{
    int check = tcg_flat_crossing_check;
    uintptr_t pc = qatomic_xchg(&tcg_flat_crossing, 0);

    if (pc) {
        tb_note_crossing(pc, check);
    }
}

static bool tlb_flat_refresh(CPUState *cpu, int mmu_idx, vaddr addr, bool wr)
{
    CPUTLBDesc *desc = cpu->neg.tlb.d[mmu_idx];
    int64_t n = (int64_t)addr >> TARGET_PAGE_BITS;
    CPUTLBEntry *te;
    bool ok;

    if (!desc->flat[wr] || n >= FLAT_HALF || n < (mmu_idx == 0 ? -FLAT_HALF : 0)) {
        return false;
    }
    if (desc->flat[wr][n] != flat_none(n)) {
        return true;
    }
    te = tlb_entry(cpu, mmu_idx, addr);
    if ((wr ? te->addr_write : te->addr_read) != (uint64_t)n << TARGET_PAGE_BITS >> TARGET_PAGE_BITS) {
        return false;
    }
    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    flat_set_locked(desc, te, wr);
    ok = desc->flat[wr][n] != flat_none(n);
    qemu_spin_unlock(&cpu->neg.tlb.c.lock);
    return ok;
}
'''
open(ROOT + "accel/tcg/flat.c.inc", "w").write(FLAT_C)
print("flat: accel/tcg/flat.c.inc OK")

s = open(ROOT + "accel/tcg/cputlb.c").read()


def rep(old, new, cnt=1):
    global s
    if s.count(old) != cnt:
        sys.exit("flat.py: cputlb.c: expected %d matches, found %d for:\n%s" % (cnt, s.count(old), old))
    s = s.replace(old, new)


rep("""CPUJumpCache *tlb_context_jc(CPUState *cpu, int ctx, int slot)
""", """#include "flat.c.inc"

CPUJumpCache *tlb_context_jc(CPUState *cpu, int ctx, int slot)
""")
# --- entries go away
rep("""        for (uint64_t used = desc->used[i]; used; used &= used - 1) {
            size_t group = i * 64 + ctz64(used);

            memset(&fast->table[group << TLB_GROUP_BITS], -1,
""", """        for (uint64_t used = desc->used[i]; used; used &= used - 1) {
            size_t group = i * 64 + ctz64(used);

            if (desc->flat[0]) {
                CPUTLBEntry *te = &fast->table[group << TLB_GROUP_BITS];

                for (int j = 0; j < 1 << TLB_GROUP_BITS; j++) {
                    flat_drop_both_locked(desc, te + j);
                }
            }
            memset(&fast->table[group << TLB_GROUP_BITS], -1,
""")
rep("""    memset(desc->vtable, -1, sizeof(desc->vtable));
}
""", """    if (desc->flat[0]) {
        for (int i = 0; i < CPU_VTLB_SIZE; i++) {
            flat_drop_both_locked(desc, &desc->vtable[i]);
        }
    }
    memset(desc->vtable, -1, sizeof(desc->vtable));
}
""")
rep("""static bool tlb_flush_entry_mask_locked(CPUTLBEntry *tlb_entry,
                                        vaddr page,
                                        vaddr mask)
{
    if (tlb_hit_page_mask_anyprot(tlb_entry, page, mask)) {
""", """static bool tlb_flush_entry_mask_locked(CPUTLBDesc *desc,
                                        CPUTLBEntry *tlb_entry,
                                        vaddr page,
                                        vaddr mask)
{
    if (tlb_hit_page_mask_anyprot(tlb_entry, page, mask)) {
        flat_drop_both_locked(desc, tlb_entry);
""")
rep("""static inline bool tlb_flush_entry_locked(CPUTLBEntry *tlb_entry, vaddr page)
{
    return tlb_flush_entry_mask_locked(tlb_entry, page, -1);
}
""", """static inline bool tlb_flush_entry_locked(CPUTLBDesc *desc,
                                          CPUTLBEntry *tlb_entry, vaddr page)
{
    return tlb_flush_entry_mask_locked(desc, tlb_entry, page, -1);
}
""")
rep("""        tlb_flush_entry_mask_locked(&d->vtable[k], page, mask);
""", """        tlb_flush_entry_mask_locked(d, &d->vtable[k], page, mask);
""")
rep("""            tlb_flush_entry_mask_locked(&fast->table[i + j], page, mask);
""", """            tlb_flush_entry_mask_locked(desc, &fast->table[i + j], page, mask);
""")
s, n = re.subn(r"tlb_flush_entry_locked\(&fast->table\[index\], page\)", "tlb_flush_entry_locked(desc, &fast->table[index], page)", s)
if n != 1:
    sys.exit("flat.py: tlb_flush_entry_locked: %d" % n)
# other callers (ranges)
i = s.index("static void tlb_flush_range_locked(") if "static void tlb_flush_range_locked(" in s else -1
if i > 0:
    j = s.index("\n}\n", i)
    f = s[i:j]
    f = f.replace("tlb_flush_entry_mask_locked(entry,", "tlb_flush_entry_mask_locked(d, entry,")
    s = s[:i] + f + s[j:]
# --- a page gets code: no direct writes any more
i = s.index("static void tlb_reset_dirty_range_locked(")
j = s.index("\n}\n", i)
f = s[i:j]
a = "static void tlb_reset_dirty_range_locked(CPUTLBEntry *tlb_entry,"
if f.count(a) != 1:
    sys.exit("flat.py: tlb_reset_dirty_range_locked")
f = f.replace(a, "static void tlb_reset_dirty_range_locked(CPUTLBDesc *desc, CPUTLBEntry *tlb_entry,")
m = re.search(r"\n( +)(qatomic_set\(&tlb_entry->addr_write,|qatomic_set\(ptr|tlb_entry->addr_write (\||=))", f)
if not m:
    sys.exit("flat.py: tlb_reset_dirty_range_locked: no write\n" + f)
f = f[:m.start()] + "\n" + m[1] + "flat_drop_locked(desc, tlb_entry, true);" + f[m.start():]
s = s[:i] + f + s[j:]
s = s.replace("tlb_reset_dirty_range_locked(&desc->vtable[i],", "tlb_reset_dirty_range_locked(desc, &desc->vtable[i],")
s, n = re.subn(r"tlb_reset_dirty_range_locked\((&fast->table\[|&te\[j\])", r"tlb_reset_dirty_range_locked(desc, \1", s)
if n != 2:
    sys.exit("flat.py: callers of tlb_reset_dirty_range_locked: %d" % n)
rep("""static inline void tlb_set_dirty1_locked(CPUTLBEntry *tlb_entry,
""", """static inline void tlb_set_dirty1_locked(CPUTLBDesc *desc,
                                         CPUTLBEntry *tlb_entry,
""")
rep("""        full->xlat_section + addr == ram_addr) {
        tlb_entry->addr_write = tlb_tag(addr);
""", """        full->xlat_section + addr == ram_addr) {
        tlb_entry->addr_write = tlb_tag(addr);
        flat_set_locked(desc, tlb_entry, true);
""")
rep("""        tlb_set_dirty1_locked(&cpu->neg.tlb.f[TLB_F(i)].table[index],
""", """        tlb_set_dirty1_locked(desc, &cpu->neg.tlb.f[TLB_F(i)].table[index],
""")
rep("""            tlb_set_dirty1_locked(&desc->vtable[k], &desc->vfulltlb[k],
""", """            tlb_set_dirty1_locked(desc, &desc->vtable[k], &desc->vfulltlb[k],
""")
# --- a new entry
rep("""    wp_flags = cpu_watchpoint_address_matches(cpu, addr_page,
                                              TARGET_PAGE_SIZE);
""", """    if (unlikely(flat_full)) {
        tlb_flat_limit(cpu);
    }

    wp_flags = cpu_watchpoint_address_matches(cpu, addr_page,
                                              TARGET_PAGE_SIZE);
""")
rep("""        /* Evict the old entry into the victim tlb.  */
        copy_tlb_helper_locked(tv, te);
""", """        /* Evict the old entry into the victim tlb.  */
        flat_drop_both_locked(desc, tv);
        copy_tlb_helper_locked(tv, te);
""")
rep("""    /* refill the tlb */
    /*
""", """    if (tlb_hit_page_anyprot(te, addr_page)) {
        flat_drop_both_locked(desc, te);
    }

    /* refill the tlb */
    /*
""")
rep("""    copy_tlb_helper_locked(te, &tn);
    qemu_spin_unlock(&tlb->c.lock);
""", """    copy_tlb_helper_locked(te, &tn);
    flat_set_locked(desc, te, false);
    flat_set_locked(desc, te, true);
    qemu_spin_unlock(&tlb->c.lock);
""")
# --- address spaces
rep("""    /* All tlbs are initialized flushed. */
""", """    /* Everything about the memory of the guest is known now. */
    tlb_flat_init();
    /* For all address spaces: flat_new() is not for several threads at once. */
    for (i = 0; i < TLB_NB_CTX; i++) {
        tlb_flat_alloc(cpu, cs->ctx[i].d, i == 0);
    }
    for (i = 0; i < 2; i++) {
        cpu->neg.flat[0][i] = cs->ctx[0].d[0].flat[i];
        cpu->neg.flat[1][i] = cs->ctx[0].d[2].flat[i];
    }

    /* All tlbs are initialized flushed. */
""")
rep("""            cpu->neg.tlb.d[i] = &next->d[i];
        }
""", """            cpu->neg.tlb.d[i] = &next->d[i];
            if (i == 2 && tcg_flat) {
                cpu->neg.flat[1][0] = next->d[i].flat[0];
                cpu->neg.flat[1][1] = next->d[i].flat[1];
            }
        }
""")
rep("""    if (!keep) {
        tlb_walk_flush(cpu, false);
        tlb_clear_jmp_cache(cpu, true);
    }
""", """    if (!keep) {
        if (tcg_flat && (idxmap & (1 << 2))) {
            flat_trim(cpu->neg.flat[1][0]);
            flat_trim(cpu->neg.flat[1][1]);
        }
        tlb_walk_flush(cpu, false);
        tlb_clear_jmp_cache(cpu, true);
    }
""")
# --- the slow way
rep("""    probe_access(env, addr, first, type, mmu_idx, ra);
    if (first < size) {
        probe_access(env, addr + first, size - first, type, mmu_idx, ra);
        return false;
    }
""", """    probe_access(env, addr, first, type, mmu_idx, ra);
    if (first < size) {
        probe_access(env, addr + first, size - first, type, mmu_idx, ra);
        return false;
    }
    if (tcg_flat && flat_mode(mmu_idx)) {
        return tlb_flat_refresh(cpu, mmu_idx, addr, is_st);
    }
""")
i = s.index("void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,\n")
s = s[:i] + """static void x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                            uint8_t (*vregs)[32], uint64_t *where, MemOpIdx *which);

void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                         uint8_t (*vregs)[32])
{
    CPUState *cpu = env_cpu(env);
    uint64_t addr;
    MemOpIdx oi;

    if (!tcg_flat || !flat_mode(get_mmuidx(lduw_he_p(rec + 5)))) {
        x86_slow_access(env, rec, regs, vregs, &addr, &oi);
        return;
    }
    x86_slow_access(env, rec, regs, vregs, &addr, &oi);
    if ((addr & ~TARGET_PAGE_MASK) + memop_size(get_memop(oi)) > TARGET_PAGE_SIZE) {
        if (rec[8] & 128) {
            return;     /* X86_SLOW_RANGE */
        }
        /* Do not wait for an exception the next time. */
        tb_note_crossing((uintptr_t)rec + 5 + (int32_t)ldl_he_p(rec + 1), TB_CHECK_RANGE);
    } else if (!(rec[8] & 64)) {
        tlb_flat_refresh(cpu, get_mmuidx(oi), addr, rec[8] & 16);
    }
}

""" + s[i:].replace("void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,\n                         uint8_t (*vregs)[32])\n{\n",
"static void x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,\n                            uint8_t (*vregs)[32], uint64_t *where, MemOpIdx *which)\n{\n", 1)
rep("""    if (fl & 64) {
        bail = rec + (int32_t)ldl_he_p(rec);
        rec += 4;
    }
""", """    if (fl & 64) {
        bail = rec + (int32_t)ldl_he_p(rec);
        rec += 4;
    }
    *where = addr;
    *which = oi;
""")
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("flat: accel/tcg/cputlb.c OK")

# ---------------------------------------------------------------------------------------------------------------------
# 3. Blocks with accesses over the end of a page
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/tb-internal.h", [("""bool tb_invalidate_phys_page_unwind(tb_page_addr_t addr, uintptr_t pc);
""", """bool tb_invalidate_phys_page_unwind(tb_page_addr_t addr, uintptr_t pc);
/* The block with the generated code at @ra needs one more check, TB_CHECK_x. */
void tb_note_crossing(uintptr_t ra, int check);
/* From tcg_flat_exception() */
void tb_note_exception(void);
void tb_supersede(TranslationBlock *tb);
""")])
sub("accel/tcg/cpu-exec.c", [("""            next_tb = cpu_tb_exec(cpu, tb, tb_exit);
""", """            next_tb = cpu_tb_exec(cpu, tb, tb_exit);
""") if False else ("""static inline bool cpu_handle_interrupt(CPUState *cpu,
                                        TranslationBlock **last_tb)
{
""", """static inline bool cpu_handle_interrupt(CPUState *cpu,
                                        TranslationBlock **last_tb)
{
    if (unlikely(qatomic_read(&tcg_flat_crossing))) {
        tb_note_exception();
    }

""")])
sub("accel/tcg/translate-all.c", [
("""static TranslationBlock *tb_from_store(CPUState *cpu, vaddr pc, uint64_t cs_base,
""", """/* Which blocks need more checks (2 bits, TB_CHECK_x), by a hash of their place */
static unsigned long tb_crossing[BITS_TO_LONGS(2 << 20)];

static inline unsigned tb_crossing_hash(tb_page_addr_t phys_pc)
{
    return phys_pc * 0x9e3779b97f4a7c15ull >> 44;
}

static inline uint8_t tb_crossing_checks(tb_page_addr_t phys_pc)
{
    unsigned h;

    if (phys_pc == -1) {
        return 0;
    }
    h = tb_crossing_hash(phys_pc) * 2;
    return (qatomic_read(&tb_crossing[BIT_WORD(h)]) >> (h % BITS_PER_LONG)) & 3;
}

void tb_note_crossing(uintptr_t ra, int check)
{
    TranslationBlock *tb = tcg_tb_lookup(ra);
    tb_page_addr_t phys_pc;

    if (!tb || (tb->range_checks & check)) {
        return;
    }
    phys_pc = tb_page_addr0(tb);
    if (phys_pc != -1) {
        set_bit_atomic(tb_crossing_hash(phys_pc) * 2 + (check >> 1), tb_crossing);
        tb_supersede(tb);
    }
}

static TranslationBlock *tb_from_store(CPUState *cpu, vaddr pc, uint64_t cs_base,
"""),
("""        if (qatomic_read(&tb->store_state) != TB_STORE_DORMANT ||
            tb->flags != flags || tb->cflags != cflags ||
""", """        if (qatomic_read(&tb->store_state) != TB_STORE_DORMANT ||
            tb->flags != flags || tb->cflags != cflags ||
            (tb_crossing_checks(phys_pc) & ~tb->range_checks) ||
"""),
("""    TranslationBlock *tb, *existing_tb;

    while ((tb = tcg_store_next(key1, &pos))) {
""", """    TranslationBlock *tb, *existing_tb, *best = NULL;

 again:
    while ((tb = tcg_store_next(key1, &pos))) {
"""),
("""            !tcg_guest_ahead_same(cpu, pc, host_pc, flags, tb->ahead) ||
            qatomic_cmpxchg(&tb->store_state, TB_STORE_DORMANT,
                            TB_STORE_ACTIVE) != TB_STORE_DORMANT) {
            continue;
        }

        tb->pc = pc;
""", """            !tcg_guest_ahead_same(cpu, pc, host_pc, flags, tb->ahead)) {
            continue;
        }
        /* One with more checks was made because it needs them. */
        if (!best || tb->range_checks > best->range_checks) {
            best = tb;
        }
    }
    if ((tb = best)) {
        if (qatomic_cmpxchg(&tb->store_state, TB_STORE_DORMANT,
                            TB_STORE_ACTIVE) != TB_STORE_DORMANT) {
            best = NULL;
            pos = key1;
            goto again;
        }

        tb->pc = pc;
"""),
("""    tcg_ctx->gen_tb = tb;
    tcg_ctx->bail_slot = -1;
""", """    tcg_ctx->gen_tb = tb;
    tcg_ctx->bail_slot = -1;
    tb->range_checks = tb_crossing_checks(phys_pc);
    tb->superseded = false;
    tcg_ctx->range_checks = tb->range_checks;
"""),
])
s = open(ROOT + "accel/tcg/cputlb.c").read()
if '#include "tb-internal.h"' not in s:
    s = s.replace('#include "tb-jmp-cache.h"\n', '#include "tb-jmp-cache.h"\n#include "tb-internal.h"\n', 1)
if '#include "tb-internal.h"' not in s:
    sys.exit("flat.py: tb-internal.h")
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)

sub("accel/tcg/cpu-exec.c", [("""        tb->flags == desc->flags &&
        tb_cflags(tb) == desc->cflags) {
        /* check next page if needed */
""", """        tb->flags == desc->flags &&
        tb_cflags(tb) == desc->cflags && !qatomic_read(&tb->superseded)) {
        /* check next page if needed */
""")])
sub("accel/tcg/tb-maint.c", [
("""            tb_page_addr0(a) == tb_page_addr0(b) &&
            tb_page_addr1(a) == tb_page_addr1(b));
}
""", """            tb_page_addr0(a) == tb_page_addr0(b) &&
            tb_page_addr1(a) == tb_page_addr1(b) &&
            a->range_checks == b->range_checks);
}
"""),
("""/*
 * In user-mode, call with mmap_lock held.
 * In !user-mode, if @rm_from_page_list is set, call with the TB's pages'
 * locks held.
 */
""", """/*
 * Do not look for this block any more: there will be a better one for the same
 * code.  It is still right, so it does not matter if it runs once more: other
 * address spaces can have it in their jump caches.  And if the guest changes
 * the code, both are removed.
 */
void tb_supersede(TranslationBlock *tb)
{
    int slot = tb_jc_find(tb->flags);
    CPUState *cpu;

    qatomic_set(&tb->superseded, true);
    smp_mb();
    tb_jmp_unlink(tb);
    CPU_FOREACH(cpu) {
        if (slot >= 0) {
            tb_jc_forget(qatomic_read(&cpu->tb_jmp_cache[slot]), tb);
        }
    }
}

/*
 * In user-mode, call with mmap_lock held.
 * In !user-mode, if @rm_from_page_list is set, call with the TB's pages'
 * locks held.
 */
"""),
])
sub("accel/tcg/tb-jmp-cache.h", [("""void tb_jc_clear(CPUJumpCache *jc);
""", """void tb_jc_clear(CPUJumpCache *jc);
/* Remove the entries for this block, whatever its address is. */
void tb_jc_forget(CPUJumpCache *jc, const TranslationBlock *tb);
""")])
sub("accel/tcg/tb-jmp-cache.c", [("""static void tb_jc_drop_work(CPUState *cpu, run_on_cpu_data data)
{
""", """/* Also for the jump cache of another vCPU that is running */
void tb_jc_forget(CPUJumpCache *jc, const TranslationBlock *tb)
{
    /* The lower bits of the set only depend on the offset in the page. */
    const uint32_t low = tb_jc_l2_hash(tb->pc) & ((1 << TB_JC_PAGE_BITS) - 1);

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

static void tb_jc_drop_work(CPUState *cpu, run_on_cpu_data data)
{
""")])

# the store: other code
s = open(ROOT + "tcg/store.c.inc").read()
a = "        tb->cflags &= ~CF_INVALID;\n"
if s.count(a) != 1:
    sys.exit("flat.py: store: superseded")
s = s.replace(a, a + """        if (tb->superseded) {
            tb->key = 0;
        }
""")
a = "    uint64_t w[3] = { id, cpuinfo, sizeof(TranslationBlock) };\n"
if s.count(a) != 1:
    sys.exit("flat.py: store_program_id")
s = s.replace(a, "    uint64_t w[3] = { id, cpuinfo, sizeof(TranslationBlock) | (uint64_t)tcg_flat << 32 };\n")
open(ROOT + "tcg/store.c.inc", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# 4. Generated code
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target-opc.h.inc", [
("DEF(x86_ld_next, 1, 2, 1, TCG_OPF_SIDE_EFFECTS)", "DEF(x86_ld_next, 1, 2, 2, TCG_OPF_SIDE_EFFECTS)"),
("DEF(x86_st_next, 0, 3, 1, TCG_OPF_SIDE_EFFECTS)", "DEF(x86_st_next, 0, 3, 2, TCG_OPF_SIDE_EFFECTS)"),
("DEF(x86_ldv_next, 1, 2, 1, TCG_OPF_SIDE_EFFECTS)", "DEF(x86_ldv_next, 1, 2, 2, TCG_OPF_SIDE_EFFECTS)"),
("DEF(x86_stv_next, 0, 3, 1, TCG_OPF_SIDE_EFFECTS)", "DEF(x86_stv_next, 0, 3, 2, TCG_OPF_SIDE_EFFECTS)"),
("DEF(x86_fpm_next, 0, 2, 2, TCG_OPF_SIDE_EFFECTS)", "DEF(x86_fpm_next, 0, 2, 3, TCG_OPF_SIDE_EFFECTS)"),
])
sub("tcg/tcg.c", [
("""                        n = tcg_op_insert_before(s, op, next_opc, 4);
                        TCGOP_TYPE(n) = TCGOP_TYPE(op);
                        if (fpu) {
                            n->args[0] = base;
                            n->args[1] = temp_arg(g->dist);
                            n->args[2] = oi;
                            n->args[3] = op->args[2];
                            goto converted;
                        }
                        n->args[0] = data;
                        n->args[1] = base;
                        n->args[2] = temp_arg(g->dist);
                        n->args[3] = oi;
                        goto converted;
""", """                        /*
                         * The first one gives the place of its address without
                         * the offset in the memory of the host.  From there
                         * it is @d plus this offset.  The guest's address is
                         * only needed if it has to be aligned.
                         */
                        i = x86_align_mask(s, get_memop(oi));
                        if (i && !(d & i) && x86_align_mask(s, get_memop(f->args[nr - 1])) >= i) {
                            /* It is aligned if the first one is. */
                            MemOp mop = get_memop(oi) & ~(MO_AMASK | MO_ATOM_MASK);

                            oi = (oi & ~(TCGArg)UINT32_MAX) |
                                 make_memop_idx(mop | MO_UNALN | MO_ATOM_NONE, mmu_idx);
                            i = 0;
                        }
                        if (!i) {
                            base = temp_arg(g->dist);
                        }
                        d += (int32_t)(f->args[nr - 1] >> 32);
                        n = tcg_op_insert_before(s, op, next_opc, 5);
                        TCGOP_TYPE(n) = TCGOP_TYPE(op);
                        if (fpu) {
                            n->args[0] = base;
                            n->args[1] = temp_arg(g->dist);
                            n->args[2] = oi;
                            n->args[3] = op->args[2];
                            n->args[4] = (int32_t)d;
                            goto converted;
                        }
                        n->args[0] = data;
                        n->args[1] = base;
                        n->args[2] = temp_arg(g->dist);
                        n->args[3] = oi;
                        n->args[4] = (int32_t)d;
                        goto converted;
"""),
])
sub("tcg/i386/tcg-target.c.inc", [
("""    tcg_out_ldst_thunks(s);
}

static void tcg_out_tb_start(TCGContext *s)
""", """    tcg_out_ldst_thunks(s);

    /* For flat_try(): an access as in tcg_out_flat_check() */
    {
        const TCGReg addr = tcg_target_call_iarg_regs[0], stack = tcg_target_call_iarg_regs[1];
        tcg_insn_unit *slow;

        tcg_flat_test = (void *)tcg_splitwx_to_rx(s->code_ptr);
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_RAX, TCG_REG_ESP);
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_ESP, stack);
        tgen_arithr(s, ARITH_XOR, TCG_REG_R8, TCG_REG_R8);
        tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
        slow = s->code_ptr;
        s->code_ptr += 4;
        tcg_out_ld(s, TCG_TYPE_I64, TCG_REG_R8, addr, 0);
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_ESP, TCG_REG_RAX);
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_RAX, TCG_REG_R8);
        tcg_out_opc(s, OPC_RET, 0, 0, 0);
        tcg_patch32(slow, s->code_ptr - slow - 4);
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_ESP, TCG_REG_RAX);
        tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_RAX, TCG_FLAT_SLOW);
        tcg_out_opc(s, OPC_RET, 0, 0, 0);
    }
}

static void tcg_out_tb_start(TCGContext *s)
"""),
("""#define X86_SLOW_FILL    64     /* only the TLB, see tcg_out_x86_group_slow() */
""", """#define X86_SLOW_FILL    64     /* only the TLB, see tcg_out_x86_group_slow() */
#define X86_SLOW_RANGE   128    /* the block has checks for the end of a page */
"""),
("""    fl |= l->nb_lazy ? X86_SLOW_LAZY : 0;
""", """    fl |= l->nb_lazy ? X86_SLOW_LAZY : 0;
    fl |= s->range_checks & TB_CHECK_RANGE ? X86_SLOW_RANGE : 0;
"""),
("""/* The access itself: @g is the distance from the guest to the host address. */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, TCGReg addr, int disp, TCGReg g,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOp opc = get_memop(oi);

    if (fpu_insn) {
        tcg_out_x86_fpm(s, fpu_insn, addr, g, disp);
""", """/*
 * The access itself, at @g + @disp in the memory of the host.  With @aligned
 * it has to cause an exception if it is not aligned.
 */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, int disp, TCGReg g, bool aligned,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOp opc = get_memop(oi);

    if (fpu_insn) {
        tcg_out_x86_fpm(s, fpu_insn, g, -1, disp);
"""),
("""        tcg_out_vex_modrm_sib_offset(s, is_ld ? ld_insn[size] : st_insn[size],
                                     data, 0, addr, g, 0, disp);
    } else {
        HostAddress h = { .base = addr, .index = g, .ofs = disp };
""", """        int insn = is_ld ? ld_insn[size] : st_insn[size];

        if (aligned && size >= 2 && x86_align_mask(s, opc) == memop_size(opc) - 1) {
            /* movdqa in place of movdqu */
            insn = (is_ld ? OPC_MOVDQA_VxWx : OPC_MOVDQA_WxVx) | (size == 3 ? P_VEXL : 0);
        }
        tcg_out_vex_modrm_offset(s, insn, data, 0, g, disp);
    } else {
        HostAddress h = { .base = g, .index = -1, .ofs = disp };
"""),
("""/* The upper half of @oid is an offset for the address, see tcg_group_guest_mem(). */
static void tcg_out_x86_first(""", """/* Which table has the pages for this access, see CPUNegativeOffsetState.flat, or -1 */
static int tcg_flat_table(TCGContext *s, MemOpIdx oi)
{
    if (!tcg_flat || s->addr_type != TCG_TYPE_I64) {
        return -1;
    }
    switch (get_mmuidx(oi)) {
    case 0:         /* the kernel */
        return 0;
    case 2:         /* a user program, 64 or 32 bits */
    case 3:
        return 1;
    default:
        return -1;
    }
}

/*
 * @g becomes the place of the guest's address @addr in the memory of the host,
 * for accesses from @addr + @disp + @lo to @addr + @disp + @hi.  @t is a
 * register for other values.  tcg_flat_exception() has to know this code.
 */
static void tcg_out_flat_check(TCGContext *s, TCGLabelQemuLdst *l, int k, TCGReg addr, TCGReg g,
                               TCGReg t, int disp, MemOpIdx oi, bool wr, int lo, int hi)
{
    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int size = memop_size(get_memop(oi)), last;

    if (disp + lo) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, addr, disp + lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, g, addr);
    }
    tcg_out_shifti(s, (k ? SHIFT_SHR : SHIFT_SAR) + P_REXW, g, s->page_bits);
    tcg_out_ld(s, TCG_TYPE_PTR, t, TCG_AREG0, NEG_OFS(flat[k][wr]));
    tcg_out_modrm_sib_offset(s, OPC_MOVL_GvEv + P_REXW, g, t, g, 3, 0);
    tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);

    if (a_mask && a_mask == size - 1 && size >= 16 && l->datalo_reg >= TCG_REG_XMM0) {
        /* The host has the same instruction: tcg_out_x86_access() */
        a_mask = 0;
        if (hi - lo < size) {
            tcg_out_jcc_slow(s, l, 0, JCC_JL);
            return;
        }
    }
    if (!a_mask && hi - lo < size && !(s->range_checks & TB_CHECK_RANGE)) {
        /* An access over the end of the page causes an exception. */
        tcg_out_jcc_slow(s, l, 0, JCC_JL);
        return;
    }
    if (s->range_checks & TB_CHECK_NONE) {
        /* The next check does not find this if the access goes over the end of a page. */
        tcg_out_jcc_slow(s, l, 1, JCC_JL);
    }

    /* Bit 12 of the last address: not possible, or in the gap behind the page */
    last = disp + (hi & ~a_mask);
    if (last) {
        tcg_out_modrm_offset(s, OPC_LEA, t, g, last);
    } else {
        t = g;
    }
    if (a_mask) {
        if (t == TCG_REG_EAX) {
            tcg_out8(s, 0xa9);
        } else {
            tcg_out_modrm(s, OPC_GRP3_Ev, EXT3_TESTi, t);
        }
        tcg_out32(s, 1u << s->page_bits | a_mask);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    } else if (t < 4) {
        /* test ah, ch, dh or bh */
        tcg_out8(s, 0xf6);
        tcg_out8(s, 0xc4 + t);
        tcg_out8(s, 1 << (s->page_bits - 8));
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    } else {
        /* bt */
        tcg_out_modrm(s, 0xba | P_EXT, 4, t);
        tcg_out8(s, s->page_bits);
        tcg_out_jcc_slow(s, l, 0, JCC_JB);
    }
}

/* The upper half of @oid is an offset for the address, see tcg_group_guest_mem(). */
static void tcg_out_x86_first("""),
("""    k = x86_stack_page(s, addr, oi, lo, hi);
    if (k >= 0) {
        l->own_check = true;
        tcg_out_x86_stack_check(s, l, k, addr, g, disp, lo, hi);
    } else {
        tcg_out_tlb_cmp(s, addr, disp, g, t, oi, wr, lo, hi);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
        tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    }
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
""", """    if ((k = tcg_flat_table(s, oi)) >= 0) {
        tcg_out_flat_check(s, l, k, addr, g, t, disp, oi, wr, lo, hi);
    } else {
        k = x86_stack_page(s, addr, oi, lo, hi);
        if (k >= 0) {
            l->own_check = true;
            tcg_out_x86_stack_check(s, l, k, addr, g, disp, lo, hi);
        } else {
            tcg_out_tlb_cmp(s, addr, disp, g, t, oi, wr, lo, hi);
            tcg_out_jcc_slow(s, l, 0, JCC_JNE);
            tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
        }
        tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);
    }
    tcg_out_x86_access(s, data, disp, g, tcg_flat_table(s, oi) >= 0, oi, type, is_ld, fpu_insn);
"""),
("""static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             uint64_t oid, TCGType type, bool is_ld, uint32_t fpu_insn)
""", """static void tcg_out_x86_next(TCGContext *s, TCGReg data, TCGReg addr, TCGReg g,
                             uint64_t oid, int ofs, TCGType type, bool is_ld, uint32_t fpu_insn)
"""),
("""    /* Otherwise the check of the first access cannot fail for this one. */
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
""", """    /* Otherwise the check of the first access cannot fail for this one. */
    tcg_out_x86_access(s, data, ofs, g, false, oi, type, is_ld, fpu_insn);
"""),
("""            tcg_out_x86_access(s, l->datalo_reg, l->addr_reg, l->disp, g, l->oi, l->type,
                               l->is_ld, l->fpu_insn);
""", """            tgen_arithr(s, ARITH_ADD + P_REXW, g, l->addr_reg);
            tcg_out_x86_access(s, l->datalo_reg, l->disp, g, false, l->oi, l->type,
                               l->is_ld, l->fpu_insn);
"""),
("""        tcg_out_x86_next(s, a0, a1, a2, args[3], type, true, 0);
""", """        tcg_out_x86_next(s, a0, a1, a2, args[3], args[4], type, true, 0);
"""),
("""        tcg_out_x86_next(s, a0, a1, a2, args[3], type, false, 0);
""", """        tcg_out_x86_next(s, a0, a1, a2, args[3], args[4], type, false, 0);
"""),
("""        tcg_out_x86_next(s, -1, a0, a1, a2, type, !(args[3] & FPM_STORE), args[3]);
""", """        tcg_out_x86_next(s, -1, a0, a1, a2, args[4], type, !(args[3] & FPM_STORE), args[3]);
"""),
])
