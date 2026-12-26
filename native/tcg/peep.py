#!/usr/bin/env python3
"""peep.py <qemu-src> (after pin.py): small things in generated code.

  R8 to R15 go directly from memory to RAX etc. of the guest when nothing else needs them, not through a third register.
  64 bit shifts do not mask their count: the host does that itself.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, cnt in pairs:
        n = s.count(old)
        if n != cnt:
            sys.exit("peep.py: %s: expected %d matches, found %d for:\n%s" % (path, cnt, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("peep: %s OK" % path)


sub("tcg/tcg.c", [
("""    if (ts->val_type == TEMP_VAL_MEM) {
        temp_load(s, ts, tcg_target_available_regs[itype],
                  allocated_regs, preferred_regs);
    }
    tcg_debug_assert(ts->val_type == TEMP_VAL_REG);
    ireg = ts->reg;

    if (ots->pinned && !IS_DEAD_ARG(0)) {
""", """    if (ts->val_type == TEMP_VAL_MEM) {
        if (ots->pinned && !IS_DEAD_ARG(0) && IS_DEAD_ARG(1) &&
            itype == TCG_TYPE_I64 && otype == itype && ts->kind == TEMP_GLOBAL) {
            /* Nothing else needs it in a register. */
            tcg_debug_assert(s->reg_to_temp[ots->pin_reg] == NULL ||
                             s->reg_to_temp[ots->pin_reg] == ots);
            tcg_out_ld(s, itype, ots->pin_reg, ts->mem_base->reg, ts->mem_offset);
            pin_is_set(s, ots);
            return;
        }
        temp_load(s, ts, tcg_target_available_regs[itype],
                  allocated_regs, preferred_regs);
    }
    tcg_debug_assert(ts->val_type == TEMP_VAL_REG);
    ireg = ts->reg;

    if (ots->pinned && !IS_DEAD_ARG(0)) {
""", 1),
])
sub("target/i386/tcg/emit.c.inc", [
("""    mask = ot == MO_64 ? 63 : 31;
    tcg_gen_andi_tl(s->T1, s->T1, mask);
""", """    mask = ot == MO_64 ? 63 : 31;
    if (!SHIFT_MASKS_COUNT || ot != MO_64) {
        tcg_gen_andi_tl(s->T1, s->T1, mask);
    }
""", 3),
("""        tcg_gen_andi_tl(s->T1, s->T1, (8 << ot) - 1);
        tcg_gen_shr_tl(s->T0, s->T0, s->T1);
""", """        if (!SHIFT_MASKS_COUNT || ot != MO_64) {
            tcg_gen_andi_tl(s->T1, s->T1, (8 << ot) - 1);
        }
        tcg_gen_shr_tl(s->T0, s->T0, s->T1);
""", 1),
("""static void gen_BT(DisasContext *s, X86DecodedInsn *decode)
{
""", """/* A shift of 64 bits uses only the lower six bits of its count. */
#ifdef __x86_64__
#define SHIFT_MASKS_COUNT  true
#else
#define SHIFT_MASKS_COUNT  false
#endif

static void gen_BT(DisasContext *s, X86DecodedInsn *decode)
{
""", 1),
])
