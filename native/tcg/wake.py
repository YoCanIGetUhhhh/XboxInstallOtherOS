#!/usr/bin/env python3
"""wake.py <qemu-src>: a virtual CPU without work looks around for some microseconds before its thread goes to sleep.

Programs that talk to each other (a browser has ten processes, the desktop as many) wait all the time for an answer that
comes at once, and Linux sends an interrupt to the other CPUs each time a process ends or gives memory back, and waits
until they have seen it.  To stop a thread of the host and to start it again takes longer than all of that.  As with KVM,
the time is adapted: after short pauses it is longer.  Not if the host has no more CPUs than the guest.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("wake.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("wake: %s OK" % path)


sub("system/cpus.c", [("""void qemu_wait_io_event(CPUState *cpu)
{
    bool slept = false;

    while (cpu_thread_is_idle(cpu)) {
""", """/* The shortest and the longest time that a CPU without work looks for some, in ns */
#define IDLE_POLL_MIN 50000
#define IDLE_POLL_MAX 200000

static bool idle_poll_on(void)
{
    static int on = -1;

    if (on < 0) {
        const char *e = getenv("UWP_IDLE_POLL");
        CPUState *cpu;
        int n = 0;

        CPU_FOREACH(cpu) {
            n++;
        }
        on = e && *e ? *e != '0' : n > 1 && g_get_num_processors() > n;
    }
    return on;
}

/* Everybody who has work for this CPU calls cpu_exit(). */
static void idle_poll(CPUState *cpu, int64_t start, int64_t limit)
{
    bql_unlock();
    do {
        for (int i = 0; i < 8; i++) {
            if (qatomic_read(&cpu->exit_request)) {
                break;
            }
            cpu_relax();
        }
    } while (!qatomic_read(&cpu->exit_request) && get_clock() - start < limit);
    bql_lock();
}

void qemu_wait_io_event(CPUState *cpu)
{
    static __thread int64_t limit = IDLE_POLL_MIN;
    int64_t start = 0;
    bool slept = false;

    if (cpu->halted && tcg_enabled() && idle_poll_on() && cpu_thread_is_idle(cpu)) {
        start = get_clock();
        idle_poll(cpu, start, limit);
    }
    while (cpu_thread_is_idle(cpu)) {
"""),
("""        qemu_cond_wait(cpu->halt_cond, &bql);
    }
    if (slept) {
""", """        qemu_cond_wait(cpu->halt_cond, &bql);
    }
    if (start) {
        int64_t time = get_clock() - start;

        if (time > IDLE_POLL_MAX) {
            limit = IDLE_POLL_MIN;
        } else if (time > limit) {
            limit = MIN(2 * limit, IDLE_POLL_MAX);
        }
        /* Seen: the generated code does not have to stop once more for it. */
        qatomic_set_mb(&cpu->exit_request, 0);
    }
    if (slept) {
"""),
])
s = open(ROOT + "system/cpus.c").read()
for inc in ('#include "qemu/processor.h"\n', '#include "qemu/timer.h"\n', '#include "system/tcg.h"\n'):
    if inc not in s:
        s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n' + inc, 1)
open(ROOT + "system/cpus.c", "w").write(s)
