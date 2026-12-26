#!/usr/bin/env python3
"""invert.py <qemu-src> (after ahead.py): loops need one jump less for each round.

A conditional jump back looks for interrupts before it goes on with the next block.  That code was behind the jump to the
block after the loop, so each round had two jumps.  Now the condition is the opposite one: it leaves the loop.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("invert.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("invert: %s OK" % path)


sub("target/i386/tcg/emit.c.inc", [
("""    TCGLabel *taken = gen_new_label();

    gen_bnd_jmp(s);
    if (flags_dead_at(s, s->pc) &&
        flags_dead_at(s, s->pc + decode->immediate)) {
        gen_jcc_noeob(s, decode->b & 0xf, taken);
        tcg_branch_drops_lazy();
        gen_discard_cc(s);
    } else {
        gen_jcc(s, decode->b & 0xf, taken);
    }
    gen_conditional_jump_labels(s, decode->immediate, NULL, taken);
""", """    TCGLabel *label = gen_new_label();
    /* See gen_jmp_rel(): a jump back looks for exit requests. */
    bool back = s->pc + decode->immediate <= s->base.pc_next;
    int cond = (decode->b & 0xf) ^ back;

    gen_bnd_jmp(s);
    if (flags_dead_at(s, s->pc) &&
        flags_dead_at(s, s->pc + decode->immediate)) {
        gen_jcc_noeob(s, cond, label);
        tcg_branch_drops_lazy();
        gen_discard_cc(s);
    } else {
        gen_jcc(s, cond, label);
    }
    if (back) {
        /* @label: the condition is not true */
        gen_jmp_rel(s, s->dflag, decode->immediate, 0);
        gen_set_label(label);
        gen_jmp_rel_csize(s, 0, 1);
    } else {
        gen_conditional_jump_labels(s, decode->immediate, NULL, label);
    }
"""),
])
