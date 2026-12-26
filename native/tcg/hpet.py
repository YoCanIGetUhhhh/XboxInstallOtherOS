#!/usr/bin/env python3
"""hpet.py <qemu-src>: a HPET timer that is switched off does not run.

Linux uses the periodic timer of the HPET at the start and then changes to the timers of the local APICs.  It clears the
"interrupt enable" bit only, and QEMU woke its main loop for each period (250 to 1000 times per second) for nothing.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"
p = ROOT + "hw/timer/hpet.c"
s = open(p).read()
old = """static void hpet_arm(HPETTimer *t, uint64_t tick)
{
"""
if s.count(old) != 1:
    sys.exit("hpet.py: expected 1 match, found %d" % s.count(old))
s = s.replace(old, """static void hpet_arm(HPETTimer *t, uint64_t tick)
{
    if (!timer_enabled(t) && !(t->config & HPET_TN_TYPE_LEVEL)) {
        /*
         * No interrupt, and no status bit either.  Setting the enable bit
         * calls hpet_set_timer(), which starts at the right time.
         */
        timer_del(t->qemu_timer);
        return;
    }

""")
open(p, "w").write(s)
print("hpet: hw/timer/hpet.c OK")
