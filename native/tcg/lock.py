#!/usr/bin/env python3
"""lock.py <qemu-src> (after mwait.py): do not sleep at once if another thread has the lock of all devices.

The virtual CPUs and the main thread take this lock for each interrupt, each timer and each access to a device, and have it
only for some microseconds.  A thread that finds it taken went to sleep, and to wake it takes longer than the lock was held:
most of the time that virtual CPUs waited for the lock, nobody had it any more (see times.py).  Now a thread looks for the
lock for a moment first.  UWP_LOCK_SPIN=<microseconds> changes how long, 0 switches it off.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("lock.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("lock: %s OK" % path)


sub("system/cpus.c", [("""void bql_lock_impl(const char *file, int line)
{
    QemuMutexLockFunc bql_lock_fn = qatomic_read(&bql_mutex_lock_func);

    g_assert(!bql_locked());
""", """/* Look for the lock for some microseconds before the thread sleeps: true if it has it. */
static bool bql_spin(void)
{
    static int limit = -1;
    int64_t end = 0;

    if (unlikely(limit < 0)) {
        const char *e = getenv("UWP_LOCK_SPIN");

        limit = e && *e ? atoi(e) * 1000 : g_get_num_processors() > 1 ? 50000 : 0;
    }
    for (unsigned n = 1;; n++) {
        if (!uwp_bql_file && !qemu_mutex_trylock(&bql)) {
            return true;
        }
        for (int i = 0; i < 4; i++) {
            cpu_relax();
        }
        if (!(n % 8)) {
            int64_t now = get_clock();

            if (!end) {
                end = now + limit;
            }
            if (now >= end) {
                return false;
            }
        }
    }
}

void bql_lock_impl(const char *file, int line)
{
    QemuMutexLockFunc bql_lock_fn = qatomic_read(&bql_mutex_lock_func);

    g_assert(!bql_locked());
    if (!qemu_mutex_trylock(&bql)) {
        goto locked;
    }
"""), ("""        CPU_TIME_GUARD(current_cpu, CPU_TIME_LOCK);
        bql_lock_fn(&bql, file, line);
    } else {
        bql_lock_fn(&bql, file, line);
    }
""", """        CPU_TIME_GUARD(current_cpu, CPU_TIME_LOCK);
        if (!bql_spin()) {
            bql_lock_fn(&bql, file, line);
        }
    } else if (!bql_spin()) {
        bql_lock_fn(&bql, file, line);
    }
 locked:
"""), ("""    while (cpu_thread_is_idle(cpu)) {
        if (!slept) {
""", """    while (cpu_thread_is_idle(cpu)) {
        uwp_bql_file = NULL;
        if (!slept) {
"""), ("""            qemu_cond_wait(cpu->halt_cond, &bql);
        }
    }
""", """            qemu_cond_wait(cpu->halt_cond, &bql);
        }
        uwp_bql_line = 1;
        uwp_bql_file = "wake-up";
    }
""")])
s = open(ROOT + "system/cpus.c").read()
# the variables come before their first use now
v = '''/* Who has the lock of all devices: the place where it was taken, line 0 for the main thread, -1 for the thread of the
   graphics card.  See cpu_times_thread() */
const char *volatile uwp_bql_file;
volatile int uwp_bql_line;
__thread int uwp_thread_kind;

'''
if s.count(v) != 1:
    sys.exit("lock.py: uwp_bql_file not found")
s = s.replace(v, "")
a = "/* The Big QEMU Lock (BQL) */\n"
if s.count(a) != 1:
    a = "static QemuMutex bql;\n"
    if s.count(a) != 1:
        sys.exit("lock.py: the lock not found")
s = s.replace(a, v + a)
open(ROOT + "system/cpus.c", "w").write(s)
print("lock: variables OK")
