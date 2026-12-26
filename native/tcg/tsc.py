#!/usr/bin/env python3
"""tsc.py <qemu-src>: tell the guest that its time stamp counter can be used as a clock.

It counts at the same rate for all virtual CPUs and never stops, but QEMU did not say so.  Linux up to 6.11 then does not
use it on a system with more than one CPU, later versions give it up when a busy host delays a timer.  Reading the time
is then a system call and an access to the HPET, with the big lock, instead of some instructions, and browsers do that
all the time.  With these three bits (constant_tsc, nonstop_tsc, tsc_adjust) Linux from 5.16 on trusts the counter
without checking it against another clock.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("tsc.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("tsc: %s OK" % path)


sub("target/i386/cpu.c", [
    ("#define TCG_APM_FEATURES 0\n", "#define TCG_APM_FEATURES CPUID_APM_INVTSC\n"),
    ("""        .tcg_features = TCG_APM_FEATURES,
        .unmigratable_flags = CPUID_APM_INVTSC,
""", """        .tcg_features = TCG_APM_FEATURES,
"""),
    ("#define TCG_7_0_EBX_FEATURES (CPUID_7_0_EBX_SMEP | ",
     "#define TCG_7_0_EBX_FEATURES (CPUID_7_0_EBX_TSC_ADJUST | \\\n          CPUID_7_0_EBX_SMEP | "),
])

sub("target/i386/tcg/misc_helper.c", [
    ("    val = cpu_get_tsc(env) + env->tsc_offset;\n",
     "    val = cpu_get_tsc(env) + env->tsc_offset + env->tsc_adjust;\n"),
])

sub("target/i386/tcg/system/misc_helper.c", [
    ("""    case MSR_TSC_AUX:
        env->tsc_aux = val;
        break;
""", """    case MSR_TSC_AUX:
        env->tsc_aux = val;
        break;
    case MSR_TSC_ADJUST:
        env->tsc_adjust = val;
        break;
"""),
    ("""    case MSR_TSC_AUX:
        val = env->tsc_aux;
        break;
""", """    case MSR_TSC_AUX:
        val = env->tsc_aux;
        break;
    case MSR_TSC_ADJUST:
        val = env->tsc_adjust;
        break;
"""),
])
