#!/usr/bin/env python3
"""waits.py <qemu-src> (after names.py): when the app starts a frozen desktop again (Alt + SysRq + K), the log first says what
the programs wait for: all programs with their system call, and for Windows programs the functions of all their threads.

See waits.c.inc.  The memory of the guest is only read."""
import os
import shutil
import sys

ROOT = sys.argv[1].rstrip("/") + "/"
HERE = os.path.dirname(os.path.abspath(__file__)) + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("waits.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("waits: %s OK" % path)


shutil.copy(HERE + "waits.c.inc", ROOT + "target/i386/tcg/system/waits.c.inc")
sub("util/main-loop.c", [("""const void *volatile uwp_main_fn;
""", """const void *volatile uwp_main_fn;
/* Writes to the log what the programs of the guest wait for */
void (*uwp_waits)(void);
""")])
sub("ui/ui-hmp-cmds.c", [("""void hmp_sendkey(Monitor *mon, const QDict *qdict)
{
""", """extern void (*uwp_waits)(void);

void hmp_sendkey(Monitor *mon, const QDict *qdict)
{
"""), ("""    while (1) {
        separator = qemu_strchrnul(keys, '-');
        keyname_len = separator - keys;
""", """    if (uwp_waits && !strcmp(keys, "alt-sysrq-k")) {
        uwp_waits();        /* before Linux ends all programs */
    }
    while (1) {
        separator = qemu_strchrnul(keys, '-');
        keyname_len = separator - keys;
""")])
sub("target/i386/tcg/system/excp_helper.c", [("""void cpu_times_start(void)
{
""", """#include "waits.c.inc"

extern void (*uwp_waits)(void);

void cpu_times_start(void)
{
"""), ("""        started = true;
        qemu_register_shutdown_notifier(&notifier);
""", """        started = true;
        uwp_waits = waits_now;
        qemu_register_shutdown_notifier(&notifier);
""")])
