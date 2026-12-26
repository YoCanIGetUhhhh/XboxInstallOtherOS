#!/usr/bin/env python3
"""ident.py <qemu-src>: the guest learns that this CPU does not need protection against guessed jumps.

Since 2018 Linux makes every indirect call of the kernel with a "retpoline": two jumps and a return to a place that the
processor does not expect, so that it cannot be led to guess a wrong target.  Under emulation there is nothing to guess, but
such a return is the slowest jump of all.  A CPU with "automatic IBRS" needs none of that (bit 8 of leaf 0x80000021; Linux
then sets a bit in EFER that means nothing here).  Measured: switching between two programs takes 20 % less time.

"null-sel-clr-base": loading an empty selector clears the base of FS and GS.  That is so here, and Linux does not have to
load each of them twice.

TOPOEXT is allowed (not switched on by itself): with it Linux sees which virtual CPUs are threads of the same core.

Page tables with five levels are not offered: the tables of this engine are made for addresses of 48 bits, and five levels
only make each walk longer.  (With "CPU tuning for emulation" switched off Linux used them, and the engine crashed.)
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("ident.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("ident: %s OK" % path)


sub("target/i386/cpu.c", [
    ("          CPUID_7_0_ECX_LA57 | CPUID_7_0_ECX_PKS | CPUID_7_0_ECX_VAES | \\\n",
     "          CPUID_7_0_ECX_PKS | CPUID_7_0_ECX_VAES | \\\n"),
    ("          CPUID_EXT3_3DNOWPREFETCH | CPUID_EXT3_KERNEL_FEATURES)\n",
     "          CPUID_EXT3_3DNOWPREFETCH | CPUID_EXT3_TOPOEXT | \\\n          CPUID_EXT3_KERNEL_FEATURES)\n"),
    ("""        .cpuid = { .eax = 0x80000021, .reg = R_EAX, },
        .tcg_features = 0,
""", """        .cpuid = { .eax = 0x80000021, .reg = R_EAX, },
        /* null-sel-clr-base, auto-ibrs */
        .tcg_features = (1u << 6) | (1u << 8),
"""),
])
