#!/usr/bin/env python3
"""writers.py <qemu-src> (after keep.py and kpage.py): a page with new code is protected without a look at all tables.

Before code from a page is translated, no TLB may allow writes to this page any more.  The engine remembers three addresses
for each page of the guest where that can be.  After some time most pages have been used at more addresses, and then all tables
of 16 address spaces were searched: 0.1 ms for each page with new code, a quarter of a CPU while Windows programs start.
Now each table has a small filter (2 KB, one bit for the pages with the same hash) which tells that the page is not in it.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("writers.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("writers: %s OK" % path)


sub("include/hw/core/cpu.h", [("""    CPUTLBEntryFull *fulltlb;
    CPUTLBCheck *check;
} CPUTLBDesc;
""", """    CPUTLBEntryFull *fulltlb;
    CPUTLBCheck *check;
    /* One bit for the host pages that entries may allow to write to directly: see tlb_wr_hash() */
#define TLB_WR_BITS 14
    bool wr_any;
    uint64_t wr[1 << (TLB_WR_BITS - 6)];
} CPUTLBDesc;
""")])

sub("accel/tcg/cputlb.c", [
("""#include "flat.c.inc"

""", """/*
 * All entries of a table that allow direct writes are in its filter, by the host
 * address of the page.  Other bits can be set too: those of entries that are
 * gone.  With tlb_c.lock held.
 */
static inline uint32_t tlb_wr_hash(uintptr_t host)
{
    return ((uint32_t)(host >> TARGET_PAGE_BITS) * 0x9E3779B1u) >> (32 - TLB_WR_BITS);
}

static inline void tlb_wr_add(CPUTLBDesc *desc, uintptr_t host)
{
    uint32_t h = tlb_wr_hash(host);

    desc->wr[h / 64] |= 1ull << (h % 64);
    desc->wr_any = true;
}

static inline bool tlb_wr_test(const CPUTLBDesc *desc, uintptr_t host)
{
    uint32_t h = tlb_wr_hash(host);

    return (desc->wr[h / 64] >> (h % 64)) & 1;
}

static inline void tlb_wr_clear(CPUTLBDesc *desc)
{
    if (desc->wr_any) {
        memset(desc->wr, 0, sizeof(desc->wr));
        desc->wr_any = false;
    }
}

#include "flat.c.inc"

"""),
("""    memset(desc->vtable, -1, sizeof(desc->vtable));
}
""", """    memset(desc->vtable, -1, sizeof(desc->vtable));
    tlb_wr_clear(desc);
}
"""),
# the search, which also cleans the filter
("""static void tlb_reset_dirty_table_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast,
                                         uintptr_t start, uintptr_t length)
{
    for (int i = 0; i < ARRAY_SIZE(desc->used); i++) {
""", """static inline void tlb_wr_keep(CPUTLBDesc *desc, const CPUTLBEntry *te)
{
    uintptr_t addr = tlb_untag(te->addr_write);

    if ((addr & (TLB_INVALID_MASK | TLB_MMIO |
                 TLB_DISCARD_WRITE | TLB_NOTDIRTY)) == 0) {
        tlb_wr_add(desc, (addr & TARGET_PAGE_MASK) + te->addend);
    }
}

static void tlb_reset_dirty_table_locked(CPUTLBDesc *desc, CPUTLBDescFast *fast,
                                         uintptr_t start, uintptr_t length)
{
    /* All entries are looked at: find out again which pages there are. */
    tlb_wr_clear(desc);
    for (int i = 0; i < ARRAY_SIZE(desc->used); i++) {
"""),
("""            for (int j = 0; j < 1 << TLB_GROUP_BITS; j++) {
                tlb_reset_dirty_range_locked(desc, &te[j], start, length);
            }
        }
    }
    for (int i = 0; i < CPU_VTLB_SIZE; i++) {
        tlb_reset_dirty_range_locked(desc, &desc->vtable[i], start, length);
    }
}

/* The same if""", """            for (int j = 0; j < 1 << TLB_GROUP_BITS; j++) {
                tlb_reset_dirty_range_locked(desc, &te[j], start, length);
                tlb_wr_keep(desc, &te[j]);
            }
        }
    }
    for (int i = 0; i < CPU_VTLB_SIZE; i++) {
        tlb_reset_dirty_range_locked(desc, &desc->vtable[i], start, length);
        tlb_wr_keep(desc, &desc->vtable[i]);
    }
}

/* The same if"""),
("""    for (work = cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        if (all) {
""", """    for (work = cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        if (page == last && !tlb_wr_test(cpu->neg.tlb.d[i], start1)) {
            continue;
        }
        if (all) {
"""),
("""        for (work = ctx->dirty; work != 0; work &= work - 1) {
            int i = ctz32(work);

            if (all) {
                tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
""", """        for (work = ctx->dirty; work != 0; work &= work - 1) {
            int i = ctz32(work);

            if (page == last && !tlb_wr_test(&ctx->d[i], start1)) {
                continue;
            }
            if (all) {
                tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
"""),
("""        tlb_entry->addr_write = tlb_tag(addr);
        flat_set_locked(desc, tlb_entry, true);
""", """        tlb_entry->addr_write = tlb_tag(addr);
        tlb_wr_add(desc, addr + tlb_entry->addend);
        flat_set_locked(desc, tlb_entry, true);
"""),
("""    copy_tlb_helper_locked(te, &tn);
    flat_set_locked(desc, te, false);
""", """    if (direct_write) {
        tlb_wr_add(desc, addend);
    }
    copy_tlb_helper_locked(te, &tn);
    flat_set_locked(desc, te, false);
"""),
])
