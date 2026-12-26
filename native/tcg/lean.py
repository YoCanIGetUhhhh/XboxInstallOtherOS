#!/usr/bin/env python3
"""lean.py <qemu-src>: smaller code for common blocks. The CPU cores wait for code from their caches more than for anything else."""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("lean.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("lean: %s OK" % path)


# 1. Flags that nothing reads were still computed for most conditional jumps.  The jump compares the original registers,
#    but the flags were kept for an exception in between.  Now they are kept only if there is something in between that can
#    cause one: "want" are the lazy globals that a later operation needed originally, see lazy_dep().
sub("include/tcg/tcg.h", [
("""    uint64_t lazy_must[TCG_MAX_INSNS + 1];
""", """#define LAZY_CAN_RESTART (UINT64_C(1) << 63)    /* it can cause an exception */
    uint64_t lazy_must[TCG_MAX_INSNS + 1];
"""),
])
sub("tcg/optimize.c", [
("""    bool has_label = false;
    TCGOp *op, *op_next;
""", """    bool has_label = false, can_restart = false;
    TCGOp *op, *op_next;
"""),
("""            s->lazy_must[nb_insns++] = has_label ? lazy : must;
            lazy = must = 0;
            has_label = false;
""", """            s->lazy_must[nb_insns++] = (has_label ? lazy : must) |
                                       (can_restart ? LAZY_CAN_RESTART : 0);
            lazy = must = 0;
            has_label = can_restart = false;
"""),
("""            op->lazy = lazy_dep(op, nb_oargs, TCGOP_CALLI(op), nb_insns);
            lazy |= op->lazy;
""", """            op->lazy = lazy_dep(op, nb_oargs, TCGOP_CALLI(op), nb_insns);
            lazy |= op->lazy;
            can_restart = true;
"""),
("""        def = &tcg_op_defs[opc];
        /* Now: later it might be a constant. */
""", """        def = &tcg_op_defs[opc];
        can_restart |= def->flags & (TCG_OPF_SIDE_EFFECTS | TCG_OPF_CALL_CLOBBER);
        /* Now: later it might be a constant. */
"""),
("""    s->lazy_must[nb_insns] = has_label ? lazy : must;
""", """    s->lazy_must[nb_insns] = (has_label ? lazy : must) |
                             (can_restart ? LAZY_CAN_RESTART : 0);
"""),
])
s_ = open(ROOT + "tcg/tcg.c").read()
i_ = s_.index("static void __attribute__((noinline))\nliveness_pass_1(TCGContext *s)")
j_ = s_.index("\n}\n", i_)
f_ = s_[i_:j_]


def one(old, new):
    global f_
    n = f_.count(old)
    if n != 1:
        sys.exit("lean.py: liveness_pass_1: expected 1 match, found %d for:\n%s" % (n, old))
    f_ = f_.replace(old, new)


one("""    int i, nb_insns = s->gen_tb->icount;
""", """    int i, nb_insns = s->gen_tb->icount;
    uint64_t want = 0;
""")
one("""        TCGOpcode opc = op->opc;
        const TCGOpDef *def = &tcg_op_defs[opc];
""", """        TCGOpcode opc = op->opc;
        const TCGOpDef *def = &tcg_op_defs[opc];
        uint64_t must;
""")
one("""            la_lazy_reads(s, op->lazy, TS_DEAD);
            break;
        case INDEX_op_insn_start:
            la_lazy_reads(s, s->lazy_must[nb_insns--], TS_DEAD);
            break;
""", """            la_lazy_reads(s, op->lazy | want, TS_DEAD);
            want |= op->lazy;
            break;
        case INDEX_op_insn_start:
            must = s->lazy_must[nb_insns--];
            want |= must & ~LAZY_CAN_RESTART;
            if (must & LAZY_CAN_RESTART) {
                la_lazy_reads(s, must & ~LAZY_CAN_RESTART, TS_DEAD);
            }
            break;
""")
one("""            ts = arg_temp(op->args[0]);
            ts->state = TS_DEAD;
            la_reset_pref(ts);
            break;
""", """            ts = arg_temp(op->args[0]);
            ts->state = TS_DEAD;
            la_reset_pref(ts);
            want &= ~la_own_lazy(ts);
            break;
""")
one("""        do_remove:
            tcg_op_remove(s, op);
            break;
""", """        do_remove:
            for (i = 0; i < nb_oargs; i++) {
                want &= ~la_own_lazy(arg_temp(op->args[i]));
            }
            want |= op->lazy;
            tcg_op_remove(s, op);
            break;
""")
one("""                if ((ts->state & TS_MEM) && !ts->pinned) {
                    arg_life |= SYNC_ARG << i;
                }
                ts->state = TS_DEAD;
                la_reset_pref(ts);
            }

            /* If end of basic block, update.  */
""", """                if ((ts->state & TS_MEM) && !ts->pinned) {
                    arg_life |= SYNC_ARG << i;
                }
                ts->state = TS_DEAD;
                la_reset_pref(ts);
                want &= ~la_own_lazy(ts);
            }

            /* If end of basic block, update.  */
""")
one("""            la_lazy_reads(s, op->lazy, TS_DEAD);

            /* Incorporate constraints for this operand.  */
""", """            if (def->flags & (TCG_OPF_SIDE_EFFECTS | TCG_OPF_CALL_CLOBBER)) {
                la_lazy_reads(s, op->lazy | want, TS_DEAD);
            }
            want |= op->lazy;

            /* Incorporate constraints for this operand.  */
""")
s_ = s_[:i_] + f_ + s_[j_:]
a_ = "static void __attribute__((noinline))\nliveness_pass_1(TCGContext *s)"
c_ = s_.rfind("/*", 0, s_.index(a_))            # the comment before it
s_ = s_[:c_] + """/* The bit of @ts if it is one of the lazy globals itself */
static inline uint64_t la_own_lazy(TCGTemp *ts)
{
    return ts->kind == TEMP_GLOBAL ? ts->lazy : 0;
}

""" + s_[c_:]
open(ROOT + "tcg/tcg.c", "w").write(s_)
print("lean: tcg/tcg.c OK")
