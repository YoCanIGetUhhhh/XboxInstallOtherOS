#!/usr/bin/env python3
"""pause.py <qemu-src>: PAUSE and exceptions without the big lock.

PAUSE: a guest uses it while it waits for a lock that another virtual CPU holds.  QEMU left the generated code, took its
big lock and came back, up to 100000 times per second with a desktop: the more the virtual CPUs waited for each other,
the more they were in the way of each other.  Now it waits a moment and goes on.

Exceptions (page faults, system calls through interrupts...) only change the state of this virtual CPU and the memory of
the guest.  Only the exit from a nested guest needs the lock.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("pause.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("pause: %s OK" % path)


sub("target/i386/helper.h", [("""DEF_HELPER_FLAGS_1(pause, TCG_CALL_NO_WG, noreturn, env)
""", """DEF_HELPER_FLAGS_1(pause, TCG_CALL_NO_WG, noreturn, env)
DEF_HELPER_FLAGS_1(pause_short, TCG_CALL_NO_RWG, void, env)
""")])

sub("target/i386/tcg/misc_helper.c", [("""G_NORETURN void helper_pause(CPUX86State *env)
{
""", """/*
 * PAUSE while other virtual CPUs run at the same time.  Programs count their
 * tries, and the other CPU takes longer for its work than a real one, so this
 * takes longer as well.
 */
#define PAUSE_TICKS 1500

void helper_pause_short(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);
    int64_t start = cpu_get_host_ticks();

    do {
        cpu_relax();
        cpu_relax();
        cpu_relax();
        cpu_relax();
    } while (cpu_get_host_ticks() - start < PAUSE_TICKS &&
             (int32_t)qatomic_read(&cs->neg.icount_decr.u32) >= 0);
}

G_NORETURN void helper_pause(CPUX86State *env)
{
"""), ("""#include "qemu/log.h"
""", """#include "qemu/log.h"
#include "qemu/timer.h"
#include "qemu/processor.h"
""")])

sub("target/i386/tcg/emit.c.inc", [("""    gen_update_cc_op(s);
    gen_update_eip_next(s);
    gen_helper_pause(tcg_env);
""", """    if (tb_cflags(s->base.tb) & CF_PARALLEL) {
        gen_helper_pause_short(tcg_env);
        return;
    }
    gen_update_cc_op(s);
    gen_update_eip_next(s);
    gen_helper_pause(tcg_env);
""")])

sub("accel/tcg/cpu-exec.c", [("""        bql_lock();
        tcg_ops->do_interrupt(cpu);
        bql_unlock();
""", """        /* It takes the big lock itself if necessary. */
        tcg_ops->do_interrupt(cpu);
""")])

sub("target/i386/tcg/system/seg_helper.c", [("""    if (cs->exception_index == EXCP_VMEXIT) {
        assert(env->old_exception == -1);
        do_vmexit(env);
    } else {
""", """    if (cs->exception_index == EXCP_VMEXIT) {
        BQL_LOCK_GUARD();
        assert(env->old_exception == -1);
        do_vmexit(env);
    } else if (env->hflags & HF_GUEST_MASK) {
        BQL_LOCK_GUARD();
        do_interrupt_all(cpu, cs->exception_index,
                         env->exception_is_int,
                         env->error_code,
                         env->exception_next_eip, 0);
        env->old_exception = -1;
    } else {
""")])
