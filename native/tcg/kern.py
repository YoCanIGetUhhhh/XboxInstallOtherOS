#!/usr/bin/env python3
"""kern.py <qemu-src>: cheaper system calls, returns from interrupts, switches between programs, and reading of the clock.

  - After SYSCALL, SYSRET and IRET the next block is looked up at once.  Before, the generated code returned to the main
    loop each time.  It still does if an interrupt waits, because these instructions can enable interrupts.
  - The SSE and AVX registers are saved and restored in one go instead of 64 calls for 8 bytes each.  This happens at
    each switch between two programs.
  - All virtual CPUs took the same lock to read the time stamp counter.  Now each one reads it by itself, and only takes
    the lock if the counter of the host went backwards.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("kern.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("kern: %s OK" % path)


# ---------- SYSCALL, SYSRET, IRET ----------
sub("target/i386/tcg/translate.c", [("""#define DISAS_EOB_RECHECK_TF   DISAS_TARGET_4
""", """#define DISAS_EOB_RECHECK_TF   DISAS_TARGET_4

/*
 * EIP has already been updated, and the instruction may have changed all the
 * flags of the next block, and the interrupt flag (IRET).
 */
#define DISAS_EOB_NEW_STATE    DISAS_TARGET_5
"""), ("""    if (mode == DISAS_EOB_RECHECK_TF) {
        gen_helper_rechecking_single_step(tcg_env);
        tcg_gen_exit_tb(NULL, 0);
    } else if ((s->flags & HF_TF_MASK) && mode != DISAS_EOB_INHIBIT_IRQ) {
        gen_helper_single_step(tcg_env);
""", """    if (mode == DISAS_EOB_RECHECK_TF) {
        gen_helper_rechecking_single_step(tcg_env);
        gen_goto_new_state();
    } else if ((s->flags & HF_TF_MASK) && mode != DISAS_EOB_INHIBIT_IRQ) {
        gen_helper_single_step(tcg_env);
    } else if (mode == DISAS_EOB_NEW_STATE && !inhibit_reset) {
        gen_goto_new_state();
"""), ("""gen_eob(DisasContext *s, int mode)
{
    bool inhibit_reset;
""", """gen_goto_new_state(void)
{
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    TCGLabel *l = gen_new_label();
    TCGv_i32 t = tcg_temp_new_i32();

    /* The main loop delivers an interrupt that waits. */
    tcg_gen_ld_i32(t, tcg_env,
                   (intptr_t)offsetof(X86CPU, parent_obj.interrupt_request) -
                   (intptr_t)offsetof(X86CPU, env));
    tcg_gen_brcondi_i32(TCG_COND_NE, t, 0, l);
    tcg_gen_lookup_and_goto_ptr();
    gen_set_label(l);
#endif
    tcg_gen_exit_tb(NULL, 0);
}

static void
gen_eob(DisasContext *s, int mode)
{
    bool inhibit_reset;
"""), ("""    case DISAS_EOB_ONLY:
    case DISAS_EOB_RECHECK_TF:
""", """    case DISAS_EOB_ONLY:
    case DISAS_EOB_RECHECK_TF:
    case DISAS_EOB_NEW_STATE:
""")])

sub("target/i386/tcg/emit.c.inc", [("""        gen_helper_iret_protected(tcg_env, tcg_constant_i32(s->dflag - 1),
                                  eip_next_i32(s));
    }
    assume_cc_op(s, CC_OP_EFLAGS);
    s->base.is_jmp = DISAS_EOB_ONLY;
""", """        gen_helper_iret_protected(tcg_env, tcg_constant_i32(s->dflag - 1),
                                  eip_next_i32(s));
    }
    assume_cc_op(s, CC_OP_EFLAGS);
    s->base.is_jmp = PE(s) && LMA(s) ? DISAS_EOB_NEW_STATE : DISAS_EOB_ONLY;
""")])

# ---------- SSE and AVX state ----------
sub("target/i386/tcg/access.h", [("""uint8_t  access_ldb(X86Access *ac, vaddr addr);
""", """/* The place of the bytes in the memory of the host, or NULL if not in one piece. */
void *access_direct(X86Access *ac, vaddr addr, unsigned len);

uint8_t  access_ldb(X86Access *ac, vaddr addr);
""")])
sub("target/i386/tcg/access.c", [("""uint8_t access_ldb(X86Access *ac, vaddr addr)
{
""", """void *access_direct(X86Access *ac, vaddr addr, unsigned len)
{
    vaddr offset = addr - ac->vaddr;

    if (!ac->haddr1 || addr < ac->vaddr || offset + len > ac->size) {
        return NULL;
    }
    if (offset + len <= ac->size1) {
        return ac->haddr1 + offset;
    }
#ifndef CONFIG_USER_ONLY
    if (offset >= ac->size1 && ac->haddr2) {
        return ac->haddr2 + (offset - ac->size1);
    }
#endif
    return NULL;
}

uint8_t access_ldb(X86Access *ac, vaddr addr)
{
""")])

sub("target/i386/tcg/fpu_helper.c", [("""static void do_xsave_sse(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    target_ulong addr;
""", """/*
 * Copy 16 bytes of each XMM register, from the @half (0: XMM, 1: upper half of
 * YMM) on, to or from an area where they are one after the other.
 */
static inline void xmm_to_area(CPUX86State *env, char *p, int n, int half)
{
    for (int i = 0; i < n; i++) {
        memcpy(p + i * 16, &env->xmm_regs[i].ZMM_Q(half * 2), 16);
    }
}

static inline void xmm_from_area(CPUX86State *env, const char *p, int n,
                                 int half)
{
    for (int i = 0; i < n; i++) {
        memcpy(&env->xmm_regs[i].ZMM_Q(half * 2), p + i * 16, 16);
    }
}

static void do_xsave_sse(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    target_ulong addr;
    void *p;
"""), ("""    addr = ptr + XO(legacy.xmm_regs);
    for (i = 0; i < nb_xmm_regs; i++) {
        access_stq(ac, addr, env->xmm_regs[i].ZMM_Q(0));
""", """    addr = ptr + XO(legacy.xmm_regs);
    p = access_direct(ac, addr, nb_xmm_regs * 16);
    if (likely(p)) {
        xmm_to_area(env, p, nb_xmm_regs, 0);
        return;
    }
    for (i = 0; i < nb_xmm_regs; i++) {
        access_stq(ac, addr, env->xmm_regs[i].ZMM_Q(0));
"""), ("""static void do_xsave_ymmh(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
""", """static void do_xsave_ymmh(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    void *p;
"""), ("""    for (i = 0; i < nb_xmm_regs; i++, ptr += 16) {
        access_stq(ac, ptr, env->xmm_regs[i].ZMM_Q(2));
""", """    p = access_direct(ac, ptr, nb_xmm_regs * 16);
    if (likely(p)) {
        xmm_to_area(env, p, nb_xmm_regs, 1);
        return;
    }
    for (i = 0; i < nb_xmm_regs; i++, ptr += 16) {
        access_stq(ac, ptr, env->xmm_regs[i].ZMM_Q(2));
"""), ("""static void do_xrstor_sse(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    target_ulong addr;
""", """static void do_xrstor_sse(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    target_ulong addr;
    void *p;
"""), ("""    addr = ptr + XO(legacy.xmm_regs);
    for (i = 0; i < nb_xmm_regs; i++) {
        env->xmm_regs[i].ZMM_Q(0) = access_ldq(ac, addr);
""", """    addr = ptr + XO(legacy.xmm_regs);
    p = access_direct(ac, addr, nb_xmm_regs * 16);
    if (likely(p)) {
        xmm_from_area(env, p, nb_xmm_regs, 0);
        return;
    }
    for (i = 0; i < nb_xmm_regs; i++) {
        env->xmm_regs[i].ZMM_Q(0) = access_ldq(ac, addr);
"""), ("""static void do_xrstor_ymmh(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
""", """static void do_xrstor_ymmh(X86Access *ac, target_ulong ptr)
{
    CPUX86State *env = ac->env;
    int i, nb_xmm_regs;
    void *p;
"""), ("""    for (i = 0; i < nb_xmm_regs; i++, ptr += 16) {
        env->xmm_regs[i].ZMM_Q(2) = access_ldq(ac, ptr);
""", """    p = access_direct(ac, ptr, nb_xmm_regs * 16);
    if (likely(p)) {
        xmm_from_area(env, p, nb_xmm_regs, 1);
        return;
    }
    for (i = 0; i < nb_xmm_regs; i++, ptr += 16) {
        env->xmm_regs[i].ZMM_Q(2) = access_ldq(ac, ptr);
""")])

# ---------- time stamp counter ----------
sub("include/system/cpu-timers.h", [("""int64_t cpu_get_ticks(void);
""", """int64_t cpu_get_ticks(void);

/*
 * The same for a virtual CPU, without a lock.  @last is the last value that it
 * got, in a place of its own.
 */
int64_t cpu_get_ticks_since(int64_t *last);
""")])
sub("system/cpu-timers.c", [("""int64_t cpu_get_ticks(void)
{
""", """int64_t cpu_get_ticks_since(int64_t *last)
{
    int64_t ticks;

    if (likely(qatomic_read(&timers_state.cpu_ticks_enabled))) {
        ticks = qatomic_read(&timers_state.cpu_ticks_offset) +
                cpu_get_host_ticks();
        if (likely(ticks >= *last)) {
            *last = ticks;
            return ticks;
        }
    }

    qemu_spin_lock(&timers_state.vm_clock_lock);
    if (timers_state.cpu_ticks_prev < *last) {
        timers_state.cpu_ticks_prev = *last;
    }
    ticks = cpu_get_ticks_locked();
    qemu_spin_unlock(&timers_state.vm_clock_lock);
    *last = ticks;
    return ticks;
}

int64_t cpu_get_ticks(void)
{
""")])
sub("target/i386/cpu.h", [("""    uint64_t tsc_adjust;
""", """    uint64_t tsc_adjust;
    int64_t tsc_last;           /* see cpu_get_ticks_since() */
""")])
sub("target/i386/tcg/misc_helper.c", [("""    val = cpu_get_tsc(env) + env->tsc_offset + env->tsc_adjust;
""", """#ifdef CONFIG_USER_ONLY
    val = cpu_get_tsc(env) + env->tsc_offset + env->tsc_adjust;
#else
    val = (icount_enabled() ? cpu_get_tsc(env)
           : cpu_get_ticks_since(&env->tsc_last)) +
          env->tsc_offset + env->tsc_adjust;
#endif
"""), ("""#include "qemu/processor.h"
""", """#include "qemu/processor.h"
#ifndef CONFIG_USER_ONLY
#include "system/cpu-timers.h"
#endif
""")])
