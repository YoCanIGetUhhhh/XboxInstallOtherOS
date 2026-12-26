#!/usr/bin/env python3
"""bigtlb.py <qemu-src> (after flat.py): the TLB can have up to 16384 entries for each mode instead of 4096.

Generated code uses the tables of flat.py, so the size of the TLB does not slow it down any more, and three of four new
entries threw away one that was still in use: a browser needs more than 16 MB.
"""
import os, sys

ROOT = sys.argv[1].rstrip("/") + "/"
BITS = int(os.environ.get("TLBBITS", "14"))


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("bigtlb.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("bigtlb: %s OK" % path)


sub("accel/tcg/tb-internal.h", [
("""    MIN_CONST(12, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)
""", """    MIN_CONST(%d, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)
""" % BITS),
("""    MIN(12, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)
""", """    MIN(%d, TARGET_VIRT_ADDR_SPACE_BITS - TARGET_PAGE_BITS)
""" % BITS),
])
sub("include/hw/core/cpu.h", [("""#define TLB_MAX_GROUPS      64
""", """#define TLB_MAX_GROUPS      %d
""" % max(64, (1 << BITS) >> 6))])
