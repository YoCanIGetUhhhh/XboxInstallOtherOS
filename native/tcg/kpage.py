#!/usr/bin/env python3
"""kpage.py <qemu-src> (after slim.py): Linux asks to forget the address of one page of the kernel.

The addresses of up to sixteen programs are kept now (see keep.py), and all of their tables were searched for this page.
But the tables of the programs only have addresses that a program can use, and those of the kernel are not among them.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("kpage.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("kpage: %s OK" % path)


sub("accel/tcg/cputlb.c", [("""    bool global_low;            /* lower half has global pages */
""", """    bool global_low;            /* lower half has global pages */
    uint16_t high;              /* tables that had pages of the upper half */
"""), ("""        cs->global_low = false;
""", """        cs->global_low = false;
        cs->high = 0;
"""), ("""    addr &= TARGET_PAGE_MASK;
    tlb_flush_page_contexts(cpu, addr, idxmap,
                            (addr >> 63) || cpu->neg.tlb.c.ctxs->global_low);
""", """    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    addr &= TARGET_PAGE_MASK;
    tlb_flush_page_contexts(cpu, addr, idxmap, addr >> 63 ? !cs->idxmap || cs->high & cs->idxmap : cs->global_low);
"""), ("""    /* Note that the tlb is no longer clean.  */
    tlb->c.dirty |= 1 << mmu_idx;
    tlb_mark_used(desc, index);
""", """    /* Note that the tlb is no longer clean.  */
    tlb->c.dirty |= 1 << mmu_idx;
    tlb_mark_used(desc, index);
    if (addr_page >> 63) {
        cs->high |= 1 << mmu_idx;
    }
""")])
