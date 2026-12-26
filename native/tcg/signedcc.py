#!/usr/bin/env python3
"""signedcc.py <qemu-src>: DEC + JG and ADD + JL without a call.

The loops of video decoders end with DEC and JG, or with ADD and JL.  For these QEMU called a function that computed all
flags, for each round.  But the condition is just a comparison of the value before with a constant: a DEC is greater than
zero if the value was greater than one.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("signedcc.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("signedcc: %s OK" % path)


sub("target/i386/tcg/translate.c", [
("""    bool cc_op_dirty;
""", """    bool cc_op_dirty;
    /* If the last calculation was with a constant */
    bool cc_imm_valid;
    target_long cc_imm;
"""),
("""    dc->cc_op = CC_OP_DYNAMIC;
    dc->cc_op_dirty = false;
""", """    dc->cc_op = CC_OP_DYNAMIC;
    dc->cc_op_dirty = false;
    dc->cc_imm_valid = false;
"""),
("""    case CC_OP_LOGICB ... CC_OP_LOGICQ:
        /* Mostly used for test+jump */
""", """    case CC_OP_INCB ... CC_OP_INCQ:
    case CC_OP_DECB ... CC_OP_DECQ:
        /* SF != OF: the sum is negative, if it does not overflow. */
        if (jcc_op != JCC_L && jcc_op != JCC_LE) {
            goto slow_jcc;
        }
        if (!reg || reg == cpu_cc_dst || reg == cpu_cc_src) {
            reg = tcg_temp_new();
        }
        size = s->cc_op & 3;
        cond = s->cc_op >= CC_OP_DECB ? 1 : -1;
        /* the value before */
        tcg_gen_addi_tl(reg, cpu_cc_dst, cond);
        tcg_gen_ext_tl(reg, reg, size | MO_SIGN);
        cc = (CCPrepare) { .cond = jcc_op == JCC_L ? TCG_COND_LT : TCG_COND_LE,
                           .reg = reg, .imm = cond };
        break;

    case CC_OP_ADDB ... CC_OP_ADDQ:
        size = s->cc_op & 3;
        if ((jcc_op != JCC_L && jcc_op != JCC_LE) ||
            (size == MO_64 && !s->cc_imm_valid)) {
            goto slow_jcc;
        }
        if (!reg || reg == cpu_cc_dst || reg == cpu_cc_src) {
            reg = tcg_temp_new();
        }
        cond = jcc_op == JCC_L ? TCG_COND_LT : TCG_COND_LE;
        if (s->cc_imm_valid) {
            /* One with 64 bits is made from 32 bits: its negative value exists. */
            target_long imm = size == MO_8 ? (int8_t)s->cc_imm :
                              size == MO_16 ? (int16_t)s->cc_imm :
                              (int32_t)s->cc_imm;

            /*
             * cc_src is this constant.  If the instruction has a page fault,
             * cc_src is needed for the overflow flag: see lazy_dep().
             */
            tcg_gen_sub_tl(reg, cpu_cc_dst, cpu_cc_src);
            tcg_gen_ext_tl(reg, reg, size | MO_SIGN);
            cc = (CCPrepare) { .cond = cond, .reg = reg, .imm = -imm };
        } else {
            /* The sum of both with 64 bits */
            TCGv src = tcg_temp_new();

            tcg_gen_sub_tl(reg, cpu_cc_dst, cpu_cc_src);
            tcg_gen_ext_tl(reg, reg, size | MO_SIGN);
            tcg_gen_ext_tl(src, cpu_cc_src, size | MO_SIGN);
            tcg_gen_add_tl(reg, reg, src);
            cc = (CCPrepare) { .cond = cond, .reg = reg };
        }
        break;

    case CC_OP_LOGICB ... CC_OP_LOGICQ:
        /* Mostly used for test+jump */
"""),
])
s = open(ROOT + "target/i386/tcg/decode-new.c.inc").read()
a = "        set_cc_op(s, decode.cc_op);\n"
if s.count(a) != 1:
    sys.exit("signedcc.py: decode-new.c.inc: %d" % s.count(a))
s = s.replace(a, a + """        s->cc_imm_valid = decode.op[2].unit == X86_OP_IMM &&
                          decode.immediate == (int32_t)decode.immediate;
        s->cc_imm = decode.immediate;
""")
open(ROOT + "target/i386/tcg/decode-new.c.inc", "w").write(s)
print("signedcc: target/i386/tcg/decode-new.c.inc OK")
