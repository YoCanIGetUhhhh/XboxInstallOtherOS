#!/usr/bin/env python3
"""fpflags.py <qemu-src> (after store.py): flags of the emulator's own calculations do not get into the guest's MXCSR.

cpu_loop_exit() is also called when no generated code runs, for example by the translation of a block when a page is
missing.  Then the MXCSR of the host has nothing to do with the guest.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("fpflags.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("fpflags: %s OK" % path)


sub("include/hw/core/cpu.h", [("""    uint32_t host_fpcsr_default;
""", """    uint32_t host_fpcsr_default;
    uint32_t host_fpcsr_live;   /* the host uses host_fpcsr */
""")])
sub("accel/tcg/cpu-exec-common.c", [("""    if (cpu->neg.host_fpcsr_default) {
        cpu->neg.host_fpcsr |= _mm_getcsr() & 0x3f;
        _mm_setcsr(cpu->neg.host_fpcsr_default);
    }
""", """    if (cpu->neg.host_fpcsr_live) {
        cpu->neg.host_fpcsr |= _mm_getcsr() & 0x3f;
        _mm_setcsr(cpu->neg.host_fpcsr_default);
        cpu->neg.host_fpcsr_live = false;
    }
""")])
sub("tcg/i386/tcg-target.c.inc", [
("""            tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                                 offsetof(CPUState, neg.host_fpcsr) - (int)sizeof(CPUState));
""", """            tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                                 offsetof(CPUState, neg.host_fpcsr) - (int)sizeof(CPUState));
            tcg_out_sti(s, TCG_TYPE_I32, true, TCG_AREG0, NEG_OFS(host_fpcsr_live));
"""),
("""        tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                             offsetof(CPUState, neg.host_fpcsr_default) - (int)sizeof(CPUState));
""", """        tcg_out_modrm_offset(s, 0xae | P_EXT, 2, TCG_AREG0,
                             offsetof(CPUState, neg.host_fpcsr_default) - (int)sizeof(CPUState));
        tcg_out_sti(s, TCG_TYPE_I32, false, TCG_AREG0, NEG_OFS(host_fpcsr_live));
"""),
])
