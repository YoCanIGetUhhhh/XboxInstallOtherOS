#!/usr/bin/env python3
"""sha.py <qemu-src> (after lazy.py): SHA-1 and SHA-256 instructions on the host; string compare instructions no longer
make the block forget all vector registers.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("sha.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("sha: %s OK" % path)


sub("tcg/i386/tcg-target-opc.h.inc", [("""DEF(x86_vec_flush, 0, 0, 0, TCG_OPF_NOT_PRESENT)
""", """DEF(x86_vec_flush, 0, 0, 1, TCG_OPF_NOT_PRESENT)
/* The SHA instructions, which have no VEX form */
DEF(x86_sha, 1, 2, 1, 0)
DEF(x86_sha256rnds2, 1, 3, 0, 0)
""")])
sub("tcg/i386/tcg-target-con-str.h", [("""REGS('x', ALL_VECTOR_REGS)
""", """REGS('x', ALL_VECTOR_REGS)
REGS('y', 1u << TCG_REG_XMM0)
""")])
sub("tcg/i386/tcg-target-con-set.h", [("""C_O1_I3(x, 0, x, x)
""", """C_O1_I3(x, 0, x, x)
C_O1_I3(x, 0, x, y)
"""),
("""C_O1_I2(x, x, x)
""", """C_O1_I2(x, 0, x)
C_O1_I2(x, x, x)
""")])
sub("include/tcg/x86-simd.h", [
("""void tcg_gen_x86_vec_flush(void);
""", """void tcg_gen_x86_vec_flush(uint32_t regs);
"""),
("""/* Bring the state into the CPU,""", """extern bool tcg_x86_sha_ok;
/* @insn: opcode, map << 8, immediate byte << 24 */
void tcg_gen_x86_sha(TCGv_vec r, TCGv_vec a, TCGv_vec b, uint32_t insn);
void tcg_gen_x86_sha256rnds2(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec k);

/* Bring the state into the CPU,"""),
])
s = open(ROOT + "tcg/tcg-op-vec.c").read()
a = """void tcg_gen_x86_vec_flush(void)
{
    tcg_emit_op(INDEX_op_x86_vec_flush, 0);
}
"""
assert s.count(a) == 1
s = s.replace(a, """void tcg_gen_x86_vec_flush(uint32_t regs)
{
    tcg_gen_op1(INDEX_op_x86_vec_flush, TCG_TYPE_V128, regs);
}

bool tcg_x86_sha_ok;

static void __attribute__((constructor)) x86_sha_init(void)
{
    unsigned a, b, c, d;

    tcg_x86_sha_ok = __get_cpuid_count(7, 0, &a, &b, &c, &d) && (b & (1u << 29));
}

void tcg_gen_x86_sha(TCGv_vec r, TCGv_vec a, TCGv_vec b, uint32_t insn)
{
    vec_gen_4(INDEX_op_x86_sha, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b), insn);
}

void tcg_gen_x86_sha256rnds2(TCGv_vec r, TCGv_vec a, TCGv_vec b, TCGv_vec k)
{
    vec_gen_4(INDEX_op_x86_sha256rnds2, vec_type(r), 0, tcgv_vec_arg(r), tcgv_vec_arg(a), tcgv_vec_arg(b),
              tcgv_vec_arg(k));
}
""")
if "<cpuid.h>" not in s:
    a = "#include \"qemu/osdep.h\"\n"
    assert s.count(a) == 1
    s = s.replace(a, a + "#ifdef __x86_64__\n#include <cpuid.h>\n#endif\n")
open(ROOT + "tcg/tcg-op-vec.c", "w").write(s)
print("sha: tcg/tcg-op-vec.c OK")

sub("tcg/optimize.c", [("""            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                if (test_bit(s->lazy_temp[i], ctx.temps_used.l)) {
""", """            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                if (((op->args[0] >> ((i - s->nb_lazy_int) & 15)) & 1) &&
                    test_bit(s->lazy_temp[i], ctx.temps_used.l)) {
""")])
sub("tcg/tcg.c", [
("""            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                ts = &s->temps[s->lazy_temp[i]];
                ts->state = TS_DEAD | TS_MEM;
""", """            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                if (!((op->args[0] >> ((i - s->nb_lazy_int) & 15)) & 1)) {
                    continue;
                }
                ts = &s->temps[s->lazy_temp[i]];
                ts->state = TS_DEAD | TS_MEM;
"""),
("""            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                temp_save(s, &s->temps[s->lazy_temp[i]], s->reserved_regs);
            }
""", """            for (i = s->nb_lazy_int; i < s->nb_lazy; i++) {
                if ((op->args[0] >> ((i - s->nb_lazy_int) & 15)) & 1) {
                    temp_save(s, &s->temps[s->lazy_temp[i]], s->reserved_regs);
                }
            }
"""),
])
sub("tcg/i386/tcg-target.c.inc", [
("""    case INDEX_op_x86_simd3:
        tcg_out_x86_simd(s, args[4], a0, a2, args[3]);
        break;
""", """    case INDEX_op_x86_simd3:
        tcg_out_x86_simd(s, args[4], a0, a2, args[3]);
        break;
    case INDEX_op_x86_sha:
        tcg_out_modrm(s, (args[3] & 0xff) | (((args[3] >> 8) & 3) == 2 ? P_EXT38 : P_EXT3A), a0, a2);
        if (((args[3] >> 8) & 3) == 3) {
            tcg_out8(s, args[3] >> 24);
        }
        break;
    case INDEX_op_x86_sha256rnds2:
        tcg_out_modrm(s, 0xcb | P_EXT38, a0, a2);
        break;
"""),
("""    case INDEX_op_x86_simd3:
        return""", """    case INDEX_op_x86_sha:
        return C_O1_I2(x, 0, x);
    case INDEX_op_x86_sha256rnds2:
        return C_O1_I3(x, 0, x, y);
    case INDEX_op_x86_simd3:
        return"""),
])

sub("target/i386/tcg/simd-host.c.inc", [
("""        if (s->simd_mode) {
            tcg_gen_x86_vec_flush();
        }
""", """        if (s->simd_mode) {
            tcg_gen_x86_vec_flush(0xffff);
        }
"""),
("""/* The next instruction uses CPUX86State.xmm_regs. */
static void gen_simd_env(DisasContext *s)
{
    simd_set_mode(s, 0);
}
""", """/* The next instruction uses CPUX86State.xmm_regs. */
static void gen_simd_env(DisasContext *s)
{
    simd_set_mode(s, 0);
}

/* The same if it uses only these registers */
static void gen_simd_env_regs(DisasContext *s, uint32_t regs)
{
    if (s->simd_mode) {
        tcg_gen_x86_vec_flush(regs);
    }
}
"""),
("""    form = simd_forms[s->opmap - 1][pp][b];
""", """    if (!vex && pp == 0 && tcg_x86_sha_ok &&
        ((s->opmap == 2 && b >= 0xc8 && b <= 0xcd) || (s->opmap == 3 && b == 0xcc))) {
        X86DecodedOp *src = &op[s->opmap == 3 ? 1 : 2];

        a = simd_get(s, op[0].n, t);
        w = src->has_ea ? simd_load(s, decode, MO_128, t) : simd_get(s, src->n, t);
        v = simd_temp(s, t);
        if (s->opmap == 2 && b == 0xcb) {
            tcg_gen_x86_sha256rnds2(v, a, w, simd_get(s, 0, t));
        } else {
            tcg_gen_x86_sha(v, a, w, b | s->opmap << 8 |
                            (s->opmap == 3 ? (uint32_t)(decode->immediate & 0xff) << 24 : 0));
        }
        simd_put(s, op[0].n, v);
        return true;
    }
    form = simd_forms[s->opmap - 1][pp][b];
"""),
])
s = open(ROOT + "target/i386/tcg/simd-host.c.inc").read()
a = "#else\nstatic void gen_simd_env(DisasContext *s)\n{\n}\n"
assert s.count(a) == 1
s = s.replace(a, a + "\nstatic void gen_simd_env_regs(DisasContext *s, uint32_t regs)\n{\n}\n")
open(ROOT + "target/i386/tcg/simd-host.c.inc", "w").write(s)

sub("target/i386/tcg/decode-new.c.inc", [("""            (s->opmap == 1 && decode.b == 0x77)) {
            gen_simd_env(s);
        }
""", """            (s->opmap == 1 && decode.b == 0x77)) {
            if (s->opmap == 3 && decode.b >= 0x60 && decode.b <= 0x63) {
                /* pcmpestrm, pcmpestri, pcmpistrm, pcmpistri */
                uint32_t regs = 1;

                for (int i = 0; i < 3; i++) {
                    if (decode.op[i].unit == X86_OP_SSE && !decode.op[i].has_ea) {
                        regs |= 1u << (decode.op[i].n & 15);
                    }
                }
                gen_simd_env_regs(s, regs);
            } else {
                gen_simd_env(s);
            }
        }
""")])
