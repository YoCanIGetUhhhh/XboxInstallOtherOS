#!/usr/bin/env python3
"""nong.py <qemu-src> (after bigtlb.py): a switch between programs takes only the pages from the kernel that belong to one program.

The pages of the guest's kernel are the same for all programs, so their addresses stay known when Linux switches to another
one.  A few pages of the kernel are not marked in that way, and because of one of them all addresses of the kernel were
forgotten at the next switch: that was a quarter of all page table lookups of a desktop.  Now these pages are written down, and
only they are forgotten.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("nong.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("nong: %s OK" % path)


sub("accel/tcg/cputlb.c", [("""    uint16_t nonglobal;         /* other tables with non-global entries */
""", """    uint16_t nonglobal;         /* other tables with more non-global entries than @ng has place for */
    uint16_t nb_ng;
    uint64_t ng[64];            /* non-global pages in other tables, and the mmu index */
"""), ("""        cs->nonglobal |= (1 << mmu_idx) & ~cs->idxmap;
""", """        if ((1 << mmu_idx) & ~cs->idxmap) {
            if (cs->nb_ng < ARRAY_SIZE(cs->ng)) {
                cs->ng[cs->nb_ng++] = addr_page | mmu_idx;
            } else {
                cs->nonglobal |= 1 << mmu_idx;
            }
        }
"""), ("""    work = (keep ? 0 : idxmap) | cs->nonglobal;
    work &= c->dirty;
    if (work) {
""", """    work = (keep ? 0 : idxmap) | cs->nonglobal;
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
"""), ("""static CPUTLBContext *tlb_find_context(CPUState *cpu, uint32_t tag, bool *keep)
{
""", """static bool tlb_flush_entry_locked(CPUTLBDesc *desc, CPUTLBEntry *tlb_entry, vaddr page);
static void tlb_flush_vtlb_page_mask_locked(CPUTLBDesc *d, vaddr page, vaddr mask);

static CPUTLBContext *tlb_find_context(CPUState *cpu, uint32_t tag, bool *keep)
{
"""), ("""static inline bool tlb_flush_entry_locked(CPUTLBDesc *desc,
                                          CPUTLBEntry *tlb_entry, vaddr page)
""", """static bool tlb_flush_entry_locked(CPUTLBDesc *desc,
                                   CPUTLBEntry *tlb_entry, vaddr page)
"""), ("""    cs->nonglobal &= ~asked;
""", """    cs->nonglobal &= ~asked;
    if (!(~asked & ~cs->idxmap & ALL_MMUIDX_BITS)) {
        cs->nb_ng = 0;
    }
""")])
