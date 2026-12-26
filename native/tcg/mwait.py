#!/usr/bin/env python3
"""mwait.py <qemu-src> (after times.py): MONITOR and MWAIT for the CPUs of the guest that have nothing to do.

Linux wakes another CPU with an interrupt if that CPU has stopped with HLT: three accesses to the interrupt controller, an
interrupt there, its end, and the way through QEMU's main loop.  If the CPU waits with MWAIT, Linux only sets a flag in memory
that the CPU is watching.  Programs that ask each other all the time (Windows programs and Wine's server, the browser's
processes, programs and the desktop) wait only half as long for an answer.  Linux 6.0 and later use MWAIT if the CPU has it.

 * MONITOR remembers the 64 bytes and where they are.
 * MWAIT looks at them for a moment (50 to 200 us, as wake.py does for HLT), without any lock.
 * After that the thread sleeps.  The other CPUs are told to look for it: whenever one of them leaves the kernel of the guest,
   switches to another program, waits in a loop or stops, it compares the bytes and wakes the thread.
UWP_MWAIT=0 switches it off (the guest uses HLT as before).
"""
import re
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, *want in pairs:
        n = s.count(old)
        if n != (want[0] if want else 1):
            sys.exit("mwait.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("mwait: %s OK" % path)


sub("include/hw/core/cpu.h", [("""    uint8_t time_in;
""", """    uint8_t time_in;
    bool mwait_watch;       /* another CPU sleeps in MWAIT: see x86_mwait_look() */
    bool mwait_sleeps;      /* this one does (it is also halted) */
"""), ("""void cpu_times_start(void);
""", """void cpu_times_start(void);
bool cpu_idle_poll_on(void);
""")])

sub("target/i386/cpu.h", [("""    /* Fields up to this point are cleared by a CPU reset */
    struct {} end_reset_fields;
""", """    /* MONITOR and MWAIT: the line, what was in it, and the line again while the thread of this CPU sleeps */
    const uint64_t *mwait_line;
    const uint64_t *mwait_sleep;
    uint64_t mwait_copy[8];
    int64_t mwait_since, mwait_limit;

    /* Fields up to this point are cleared by a CPU reset */
    struct {} end_reset_fields;
"""), ("""bool x86_cpu_exec_halt(CPUState *cpu);
""", """bool x86_cpu_exec_halt(CPUState *cpu);
bool x86_mwait_woken(CPUX86State *env);
void x86_mwait_look(CPUState *cs);
""")] if "bool x86_cpu_exec_halt(CPUState *cpu);\n" in open(ROOT + "target/i386/cpu.h").read() else [("""    /* Fields up to this point are cleared by a CPU reset */
    struct {} end_reset_fields;
""", """    /* MONITOR and MWAIT: the line, what was in it, and the line again while the thread of this CPU sleeps */
    const uint64_t *mwait_line;
    const uint64_t *mwait_sleep;
    uint64_t mwait_copy[8];
    int64_t mwait_since, mwait_limit;

    /* Fields up to this point are cleared by a CPU reset */
    struct {} end_reset_fields;
"""), ("""#endif /* I386_CPU_H */
""", """/* target/i386/tcg/system/misc_helper.c */
bool x86_mwait_woken(CPUX86State *env);
void x86_mwait_end(CPUX86State *env);
void x86_mwait_look(CPUState *cs);

#endif /* I386_CPU_H */
""")])

sub("target/i386/cpu.c", [("""    cpu->mwait.ecx |= CPUID_MWAIT_EMX | CPUID_MWAIT_IBE;
""", """    cpu->mwait.ecx |= CPUID_MWAIT_EMX | CPUID_MWAIT_IBE;
#ifndef CONFIG_USER_ONLY
    if (tcg_enabled()) {
        const char *e = getenv("UWP_MWAIT");

        /* Lines of 64 bytes, and one kind of C1: Linux takes MWAIT in place of HLT then. */
        if (!(e && *e == '0')) {
            cpu->mwait.eax = cpu->mwait.ebx = 64;
            cpu->mwait.edx = 0x10;
        }
    }
#endif
"""), ("""    return x86_cpu_pending_interrupt(cs, cs->interrupt_request) != 0;
}
#endif /* !CONFIG_USER_ONLY */
""", """    return x86_cpu_pending_interrupt(cs, cs->interrupt_request) != 0 ||
        (cs->mwait_sleeps && x86_mwait_woken(cpu_env(cs)));
}
#endif /* !CONFIG_USER_ONLY */
""")])

sub("target/i386/tcg/system/seg_helper.c", [("""    if (!cpu_has_work(cpu)) {
        return false;
    }

    /* Complete HLT instruction.  */
""", """    if (!cpu_has_work(cpu)) {
        return false;
    }
    if (cpu->mwait_sleeps) {
        x86_mwait_end(env);
    }

    /* Complete HLT instruction.  */
""")])

sub("target/i386/tcg/system/misc_helper.c", [("""G_NORETURN void helper_hlt(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);

    do_end_instruction(env);
""", """/* The shortest and the longest time that MWAIT looks at its line before the thread sleeps, in ns */
#define MWAIT_POLL_MIN 50000
#define MWAIT_POLL_MAX 200000

static bool mwait_changed(const uint64_t *line, const uint64_t *copy)
{
    uint64_t d = 0;

    for (int i = 0; i < 8; i++) {
        d |= qatomic_read(&line[i]) ^ copy[i];
    }
    return d != 0;
}

/* For any thread: has somebody written to the line for which this CPU sleeps? */
bool x86_mwait_woken(CPUX86State *env)
{
    const uint64_t *line = qatomic_load_acquire(&env->mwait_sleep);

    return line && mwait_changed(line, env->mwait_copy);
}

/* This CPU does not wait any more. */
void x86_mwait_end(CPUX86State *env)
{
    int64_t time = get_clock() - env->mwait_since;

    qatomic_set(&env->mwait_sleep, NULL);
    env_cpu(env)->mwait_sleeps = false;
    if (time > MWAIT_POLL_MAX) {
        env->mwait_limit = MWAIT_POLL_MIN;
    } else if (time > env->mwait_limit) {
        env->mwait_limit = MIN(2 * env->mwait_limit, MWAIT_POLL_MAX);
    }
}

/*
 * Another CPU sleeps in MWAIT, and this one may have written to its line.
 * Pairs with helper_mwait(): either that CPU sees the change before it goes to
 * sleep, or this one sees CPUState.mwait_watch after its write.
 */
void x86_mwait_look(CPUState *me)
{
    CPUState *cs;
    bool sleeps = false;

    qatomic_set(&me->mwait_watch, false);
    smp_mb();
    CPU_FOREACH(cs) {
        if (cs == me || !qatomic_read(&cpu_env(cs)->mwait_sleep)) {
            continue;
        }
        if (x86_mwait_woken(cpu_env(cs))) {
            bql_lock();
            qemu_cpu_kick(cs);
            bql_unlock();
        } else {
            sleeps = true;
        }
    }
    if (sleeps) {
        qatomic_set(&me->mwait_watch, true);
    }
}

G_NORETURN void helper_hlt(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);

    do_end_instruction(env);
    if (cs->mwait_watch) {
        x86_mwait_look(cs);
    }
"""), ("""    /* XXX: store address? */
    cpu_svm_check_intercept_param(env, SVM_EXIT_MONITOR, 0, GETPC());
}
""", """    cpu_svm_check_intercept_param(env, SVM_EXIT_MONITOR, 0, GETPC());

    /* NULL if it is not RAM: MWAIT does nothing then. */
    env->mwait_line = probe_access(env, ptr & ~63ULL, 64, MMU_DATA_LOAD, cpu_mmu_index(env_cpu(env), false), GETPC());
    if (env->mwait_line) {
        for (int i = 0; i < 8; i++) {
            env->mwait_copy[i] = qatomic_read(&env->mwait_line[i]);
        }
        smp_mb();
    }
}
"""), ("""    CPUState *cs = env_cpu(env);

    if ((uint32_t)env->regs[R_ECX] != 0) {
        raise_exception_ra(env, EXCP0D_GPF, GETPC());
    }
    cpu_svm_check_intercept_param(env, SVM_EXIT_MWAIT, 0, GETPC());
    env->eip += next_eip_addend;

    /* XXX: not complete but not completely erroneous */
    if (cs->cpu_index != 0 || CPU_NEXT(cs) != NULL) {
        helper_pause(env);
    } else {
        helper_hlt(env);
    }
}
""", """    CPUState *cs = env_cpu(env), *other;
    const uint64_t *line = env->mwait_line;
    bool masked = (env->regs[R_ECX] & 1) && !(env->eflags & IF_MASK);

    /* ECX bit 0: interrupts end it even if they are masked. */
    if ((uint32_t)env->regs[R_ECX] & ~1u) {
        raise_exception_ra(env, EXCP0D_GPF, GETPC());
    }
    cpu_svm_check_intercept_param(env, SVM_EXIT_MWAIT, 0, GETPC());
    env->eip += next_eip_addend;
    if (cs->cpu_index == 0 && CPU_NEXT(cs) == NULL && !masked) {
        /* Nobody else can write to the line. */
        helper_hlt(env);
    }

    do_end_instruction(env);
    if (cs->mwait_watch) {
        x86_mwait_look(cs);
    }
    env->mwait_line = NULL;
    cs->exception_index = -1;
    if (line) {
        env->mwait_since = get_clock();
        env->mwait_limit = MAX(env->mwait_limit, MWAIT_POLL_MIN);
        cs->time_in = CPU_TIME_IDLE;
        do {
            for (int i = 0; i < 8; i++) {
                /* Whoever has work for this CPU calls cpu_exit(). */
                if (mwait_changed(line, env->mwait_copy) || qatomic_read(&cs->exit_request)) {
                    x86_mwait_end(env);
                    cpu_loop_exit(cs);
                }
                cpu_relax();
            }
        } while (cpu_idle_poll_on() && get_clock() - env->mwait_since < env->mwait_limit);

        if (!masked) {
            qatomic_store_release(&env->mwait_sleep, line);
            CPU_FOREACH(other) {
                if (other != cs) {
                    qatomic_set(&other->mwait_watch, true);
                }
            }
            smp_mb();
            if (!mwait_changed(line, env->mwait_copy)) {
                cs->mwait_sleeps = true;
                cs->halted = 1;
                cs->exception_index = EXCP_HLT;
                cpu_loop_exit(cs);
            }
        }
        x86_mwait_end(env);
    }
    cpu_loop_exit(cs);
}
"""), ("""            env->cr[3] = t0;
            tlb_switch_context(env_cpu(env), tag, keep, X86_CR3_MMUIDX_BITS);
            break;
""", """            env->cr[3] = t0;
            tlb_switch_context(env_cpu(env), tag, keep, X86_CR3_MMUIDX_BITS);
            if (env_cpu(env)->mwait_watch) {
                x86_mwait_look(env_cpu(env));
            }
            break;
""")])
s = open(ROOT + "target/i386/tcg/system/misc_helper.c").read()
for inc in ('#include "qemu/processor.h"\n', '#include "qemu/timer.h"\n', '#include "qemu/main-loop.h"\n', '#include "exec/exec-all.h"\n'):
    if inc not in s:
        s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n' + inc, 1)
open(ROOT + "target/i386/tcg/system/misc_helper.c", "w").write(s)

sub("target/i386/tcg/misc_helper.c", [("""    CPUState *cs = env_cpu(env);
    int64_t start = cpu_get_host_ticks();

""", """    CPUState *cs = env_cpu(env);
    int64_t start = cpu_get_host_ticks();

#ifndef CONFIG_USER_ONLY
    if (cs->mwait_watch) {
        x86_mwait_look(cs);
    }
#endif
"""), ("""G_NORETURN void helper_pause(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);

""", """G_NORETURN void helper_pause(CPUX86State *env)
{
    CPUState *cs = env_cpu(env);

#ifndef CONFIG_USER_ONLY
    if (cs->mwait_watch) {
        x86_mwait_look(cs);
    }
#endif
""")])

# At the end of SYSRET, SYSEXIT and IRET
s = open(ROOT + "target/i386/tcg/seg_helper.c").read()
LOOK = """#ifndef CONFIG_USER_ONLY
    if (env_cpu(env)->mwait_watch) {
        x86_mwait_look(env_cpu(env));
    }
#endif
}
"""
for name in ("helper_sysret", "helper_sysexit", "helper_iret_protected"):
    m = re.search(r"\nvoid %s\([^{]*\{\n" % name, s)
    if not m:
        sys.exit("mwait.py: %s() not found" % name)
    j = s.index("\n}\n", m.end())
    s = s[:j + 1] + LOOK + s[j + 3:]
open(ROOT + "target/i386/tcg/seg_helper.c", "w").write(s)
print("mwait: target/i386/tcg/seg_helper.c OK")

sub("system/cpus.c", [("static bool idle_poll_on(void)\n", "bool cpu_idle_poll_on(void)\n"),
                      ("if (cpu->halted && tcg_enabled() && idle_poll_on() && cpu_thread_is_idle(cpu)) {",
                       "if (cpu->halted && !cpu->mwait_sleeps && tcg_enabled() && cpu_idle_poll_on() && cpu_thread_is_idle(cpu)) {"),
                      ("""        qemu_cond_wait(cpu->halt_cond, &bql);
    }
    if (start) {
""", """        if (cpu->mwait_sleeps) {
            /* If the line has been written in another way than the ones that x86_mwait_look() finds at once */
            qemu_cond_timedwait(cpu->halt_cond, &bql, 10);
        } else {
            qemu_cond_wait(cpu->halt_cond, &bql);
        }
    }
    if (start) {
""")])
