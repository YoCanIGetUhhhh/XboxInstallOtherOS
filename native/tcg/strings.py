#!/usr/bin/env python3
"""strings.py <qemu-src>: REP MOVS and REP STOS copy or fill whole pages at once.

The stock translator runs one element per loop turn, so a page clear with REP STOSB is 4096 guest stores. Here a
helper first does as much as it can with memmove/memset, page by page, keeping RSI/RDI/RCX exact after every
piece (so page faults and interrupts look the same to the guest). Whatever it leaves (device memory, backwards
copies, overlapping pattern copies) still runs through the original loop, which comes back to the helper after
at most 64 elements.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("strings.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("strings: %s OK" % path)


sub("target/i386/helper.h", [(
"""DEF_HELPER_3(boundw, void, env, tl, int)
""",
"""DEF_HELPER_3(boundw, void, env, tl, int)
DEF_HELPER_4(rep_movs, void, env, tl, tl, i32)
DEF_HELPER_3(rep_stos, void, env, tl, i32)
""")])

sub("target/i386/tcg/mem_helper.c", [(
"""void helper_boundw(CPUX86State *env, target_ulong a0, int v)
""",
"""/*
 * REP MOVS / REP STOS in bulk.  desc: bits 0-1 element size, bit 2 set for 64-bit addresses.
 * Registers are kept up to date after each piece, so a fault restarts at the right place.
 */
#define REP_BULK_MAX (1024 * 1024)

static inline void rep_advance(CPUX86State *env, bool code64, target_ulong bytes, target_ulong n, bool src)
{
    if (code64) {
        env->regs[R_EDI] += bytes;
        env->regs[R_ECX] -= n;
        if (src) {
            env->regs[R_ESI] += bytes;
        }
    } else {
        env->regs[R_EDI] = (uint32_t)(env->regs[R_EDI] + bytes);
        env->regs[R_ECX] = (uint32_t)(env->regs[R_ECX] - n);
        if (src) {
            env->regs[R_ESI] = (uint32_t)(env->regs[R_ESI] + bytes);
        }
    }
}

void helper_rep_movs(CPUX86State *env, target_ulong src, target_ulong dst, uint32_t desc)
{
    uintptr_t ra = GETPC();
    int ot = desc & 3;
    bool code64 = desc & 4;
    target_ulong amask = code64 ? (target_ulong)-1 : (uint32_t)-1;
    target_ulong count = env->regs[R_ECX] & amask;
    int mmu_idx = cpu_mmu_index(env_cpu(env), false);
    target_ulong done = 0;

    if (env->df != 1) {
        return;
    }
    while (count && done < REP_BULK_MAX) {
        target_ulong room = MIN(-(src | TARGET_PAGE_MASK), -(dst | TARGET_PAGE_MASK));
        target_ulong n = MIN(room >> ot, count);
        target_ulong len = n << ot;

        if (unlikely(n == 0)) {
            /* One element that crosses a page boundary. */
            n = 1;
            len = (target_ulong)1 << ot;
            switch (ot) {
            case MO_16:
                cpu_stw_data_ra(env, dst, cpu_lduw_data_ra(env, src, ra), ra);
                break;
            case MO_32:
                cpu_stl_data_ra(env, dst, cpu_ldl_data_ra(env, src, ra), ra);
                break;
            default:
                cpu_stq_data_ra(env, dst, cpu_ldq_data_ra(env, src, ra), ra);
                break;
            }
        } else {
            void *hs, *hd;

            hs = probe_access(env, src, len, MMU_DATA_LOAD, mmu_idx, ra);
            if (unlikely(!hs)) {
                return;
            }
            hd = probe_access(env, dst, len, MMU_DATA_STORE, mmu_idx, ra);
            if (unlikely(!hd)) {
                return;
            }
            if (unlikely((uintptr_t)hd - (uintptr_t)hs < len)) {
                /* The copy reads its own output (pattern fill). */
                return;
            }
            memmove(hd, hs, len);
        }
        rep_advance(env, code64, len, n, true);
        src = (src + len) & amask;
        dst = (dst + len) & amask;
        count -= n;
        done += len;
    }
}

void helper_rep_stos(CPUX86State *env, target_ulong dst, uint32_t desc)
{
    uintptr_t ra = GETPC();
    int ot = desc & 3;
    bool code64 = desc & 4;
    target_ulong amask = code64 ? (target_ulong)-1 : (uint32_t)-1;
    target_ulong count = env->regs[R_ECX] & amask;
    int mmu_idx = cpu_mmu_index(env_cpu(env), false);
    uint64_t val = env->regs[R_EAX];
    target_ulong done = 0;

    if (env->df != 1) {
        return;
    }
    val = dup_const(ot, val);
    while (count && done < REP_BULK_MAX) {
        target_ulong room = -(dst | TARGET_PAGE_MASK);
        target_ulong n = MIN(room >> ot, count);
        target_ulong len = n << ot;

        if (unlikely(n == 0)) {
            n = 1;
            len = (target_ulong)1 << ot;
            switch (ot) {
            case MO_16:
                cpu_stw_data_ra(env, dst, val, ra);
                break;
            case MO_32:
                cpu_stl_data_ra(env, dst, val, ra);
                break;
            default:
                cpu_stq_data_ra(env, dst, val, ra);
                break;
            }
        } else {
            void *hd = probe_access(env, dst, len, MMU_DATA_STORE, mmu_idx, ra);

            if (unlikely(!hd)) {
                return;
            }
            if (val == dup_const(MO_8, val)) {
                memset(hd, val, len);
            } else {
                target_ulong i;

                for (i = 0; i + 8 <= len; i += 8) {
                    stq_he_p(hd + i, val);
                }
                if (i < len) {
                    memcpy(hd + i, &val, len - i);
                }
            }
        }
        rep_advance(env, code64, len, n, false);
        dst = (dst + len) & amask;
        count -= n;
        done += len;
    }
}

void helper_boundw(CPUX86State *env, target_ulong a0, int v)
""")])

sub("target/i386/tcg/translate.c", [(
"""#define REP_MAX 65535

static void do_gen_rep(""",
"""#define REP_MAX 65535
#define REP_MAX_BULK 63

static void do_gen_rep("""),
("""    bool had_rf = s->flags & HF_RF_MASK;

    /*
     * Even if EFLAGS.RF was set on entry""",
"""    bool had_rf = s->flags & HF_RF_MASK;
    /* Whole pages at once when addresses are plain 64-bit or 32-bit ones. */
    bool bulk = can_loop && (fn == gen_movs || fn == gen_stos) &&
                s->aflag == (CODE64(s) ? MO_64 : MO_32);

    /*
     * Even if EFLAGS.RF was set on entry"""),
("""    tcg_set_insn_start_param(s->base.insn_start, 1, CC_OP_DYNAMIC);

    /* Any iteration at all?  */
""",
"""    tcg_set_insn_start_param(s->base.insn_start, 1, CC_OP_DYNAMIC);

    if (bulk) {
        TCGLabel *few = gen_new_label();
        TCGv_i32 desc = tcg_constant_i32(ot | (CODE64(s) ? 4 : 0));

        tcg_gen_brcondi_tl(TCG_COND_LTU, cpu_regs[R_ECX], 8, few);
        if (fn == gen_movs) {
            TCGv src = tcg_temp_new();

            gen_string_movl_A0_ESI(s);
            tcg_gen_mov_tl(src, s->A0);
            gen_string_movl_A0_EDI(s);
            gen_helper_rep_movs(tcg_env, src, s->A0, desc);
        } else {
            gen_string_movl_A0_EDI(s);
            gen_helper_rep_stos(tcg_env, s->A0, desc);
        }
        gen_set_label(few);
    }

    /* Any iteration at all?  */
"""),
("""        tcg_gen_brcondi_tl(TCG_COND_TSTNE, cx_next, REP_MAX, loop);
""",
"""        tcg_gen_brcondi_tl(TCG_COND_TSTNE, cx_next, bulk ? REP_MAX_BULK : REP_MAX, loop);
"""),
])
