#!/usr/bin/env python3
"""ahead.py <qemu-src> (after lazy.py): do not store flags that the next block overwrites.

Most blocks end with a comparison and a conditional jump, and nothing after the jump looks at the flags again. Up to now
each block stored them (three values) for the next one. flags-ahead.c.inc looks at the first instructions on both
sides of the jump; if they set new flags before anything reads the old ones, nothing is stored.
"""
import os, sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("ahead.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("ahead: %s OK" % path)


here = os.path.dirname(os.path.abspath(__file__))
open(ROOT + "target/i386/tcg/flags-ahead.c.inc", "w").write(open(os.path.join(here, "flags-ahead.c.inc")).read())

sub("include/tcg/tcg.h", [("""void tcg_lazy_global(TCGTemp *ts);
""", """void tcg_lazy_global(TCGTemp *ts);
/*
 * tcg_branch_drops_lazy: after the last operation, a conditional branch, no
 * code reads the lazy integer globals (both ways); do not store them.
 */
void tcg_branch_drops_lazy(void);
""")])
sub("tcg/tcg.c", [
("""static inline TCGTemp *pin_owner(TCGContext *s, TCGReg reg)
{
""", """/* In TCGOP_FLAGS of a conditional branch */
#define BRANCH_DROPS_LAZY 1

void tcg_branch_drops_lazy(void)
{
    TCGOp *op = tcg_last_op();

    if (op && (op->opc == INDEX_op_brcond_i64 ||
               op->opc == INDEX_op_brcond_i32)) {
        TCGOP_FLAGS(op) |= BRANCH_DROPS_LAZY;
    }
}

static inline TCGTemp *pin_owner(TCGContext *s, TCGReg reg)
{
"""),
("""static void la_bb_sync(TCGContext *s, int ng, int nt)
{
    la_global_sync(s, ng);
""", """static void la_bb_sync(TCGContext *s, int ng, int nt, bool drops_lazy)
{
    if (drops_lazy) {
        int state[TCG_MAX_LAZY];

        for (int i = 0; i < s->nb_lazy_int; i++) {
            state[i] = s->temps[s->lazy_temp[i]].state;
        }
        la_global_sync(s, ng);
        for (int i = 0; i < s->nb_lazy_int; i++) {
            TCGTemp *ts = &s->temps[s->lazy_temp[i]];

            ts->state = state[i];
            la_reset_pref(ts);
        }
    } else {
        la_global_sync(s, ng);
    }
"""),
("""                la_bb_sync(s, nb_globals, nb_temps);
""", """                la_bb_sync(s, nb_globals, nb_temps,
                           TCGOP_FLAGS(op) & BRANCH_DROPS_LAZY);
"""),
("""static void tcg_reg_alloc_cbranch(TCGContext *s, TCGRegSet allocated_regs)
{
    sync_globals(s, allocated_regs, false);
""", """static void tcg_reg_alloc_cbranch(TCGContext *s, TCGRegSet allocated_regs,
                                  bool drops_lazy)
{
    sync_globals(s, allocated_regs, drops_lazy ? 2 : 0);
"""),
("""static void sync_globals(TCGContext *s, TCGRegSet allocated_regs, bool lazy)
""", """/* @lazy: leave out 1: all lazy globals, 2: only the integers */
static void sync_globals(TCGContext *s, TCGRegSet allocated_regs, int lazy)
"""),
("""        if (lazy && ts->lazy) {
            continue;
        }
""", """        if (lazy && ts->lazy && (lazy == 1 || ts->type <= TCG_TYPE_I64)) {
            continue;
        }
"""),
("""        tcg_reg_alloc_cbranch(s, i_allocated_regs);
""", """        tcg_reg_alloc_cbranch(s, i_allocated_regs,
                              TCGOP_FLAGS(op) & BRANCH_DROPS_LAZY);
"""),
])

sub("target/i386/tcg/translate.c", [
("""#include "exec/translation-block.h"
""", """#include "exec/translation-block.h"
#include "exec/cpu_ldst.h"
"""),
("""static bool fpu_host_ok(DisasContext *s);
""", """#include "flags-ahead.c.inc"

static bool fpu_host_ok(DisasContext *s);
"""),
("""    case DISAS_TOO_MANY:
        gen_update_cc_op(dc);
        gen_jmp_rel_csize(dc, 0, 0);
""", """    case DISAS_TOO_MANY:
        gen_end_cc(dc, dc->pc);
        gen_jmp_rel_csize(dc, 0, 0);
"""),
])
sub("target/i386/tcg/emit.c.inc", [
("""    gen_bnd_jmp(s);
    gen_jcc(s, decode->b & 0xf, taken);
    gen_conditional_jump_labels(s, decode->immediate, NULL, taken);
""", """    gen_bnd_jmp(s);
    if (flags_dead_at(s, s->pc) &&
        flags_dead_at(s, s->pc + decode->immediate)) {
        gen_jcc_noeob(s, decode->b & 0xf, taken);
        tcg_branch_drops_lazy();
        gen_discard_cc(s);
    } else {
        gen_jcc(s, decode->b & 0xf, taken);
    }
    gen_conditional_jump_labels(s, decode->immediate, NULL, taken);
"""),
("""static void gen_JMP(DisasContext *s, X86DecodedInsn *decode)
{
    gen_update_cc_op(s);
""", """static void gen_JMP(DisasContext *s, X86DecodedInsn *decode)
{
    if (s->dflag == MO_16) {
        gen_update_cc_op(s);
    } else {
        gen_end_cc(s, s->pc + decode->immediate);
    }
"""),
])
