#!/usr/bin/env python3
"""short.py <qemu-src> (after memory.py): shorter checks in front of the accesses to the memory of the guest.

What an entry of the table has for a page that cannot be used now has a lowest byte that is never zero.  So for a single
access TEST and a jump are enough, which is one operation for the processor, and the access itself adds the address of the
guest.  Before, there were three: an addition, a jump and the access.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("short.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("short: %s OK" % path)


sub("accel/tcg/flat.c.inc", [(""" * address in it is negative (without an overflow, the flags tell it to JL),
 * bit 12 is set in it, and no host has memory there.
 */""", """ * address in it is negative (without an overflow, the flags tell it to JL),
 * bit 12 is set in it for all addresses but the first one of the page, and no
 * host has memory there.  The lowest byte is not zero, as it is for pages in use.
 */"""), ("""    return -(INT64_C(1) << 48) + TARGET_PAGE_SIZE - n * TARGET_PAGE_SIZE;
""", """    return -(INT64_C(1) << 48) + TARGET_PAGE_SIZE - 1 - n * TARGET_PAGE_SIZE;
"""), ("""    p += 3;                                 /* add */
""", """    p += p[0] == 0x84 ? 2 : 3;              /* test r8, r8 (with or without a prefix), or add */
""")])

sub("tcg/i386/tcg-target.c.inc", [("""/*
 * The access itself, at @g + @disp in the memory of the host.  With @aligned
 * it has to cause an exception if it is not aligned.
 */
static void tcg_out_x86_access(TCGContext *s, TCGReg data, int disp, TCGReg g, bool aligned,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOp opc = get_memop(oi);

    if (fpu_insn) {
        tcg_out_x86_fpm(s, fpu_insn, g, -1, disp);
""", """/*
 * The access itself, at @g + @index + @disp in the memory of the host (@index
 * can be -1).  With @aligned it has to cause an exception if it is not aligned.
 */
static void tcg_out_x86_access_at(TCGContext *s, TCGReg data, int disp, TCGReg g, int index, bool aligned,
                                  MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    MemOp opc = get_memop(oi);

    if (fpu_insn) {
        tcg_out_x86_fpm(s, fpu_insn, g, index, disp);
"""), ("""        tcg_out_vex_modrm_offset(s, insn, data, 0, g, disp);
    } else {
        HostAddress h = { .base = g, .index = -1, .ofs = disp };
""", """        tcg_out_vex_modrm_sib_offset(s, insn, data, 0, g, index, 0, disp);
    } else {
        HostAddress h = { .base = g, .index = index, .ofs = disp };
"""), ("""static void tcg_out_jcc_slow(TCGContext *s, TCGLabelQemuLdst *l, int n, int jcc)
""", """static void tcg_out_x86_access(TCGContext *s, TCGReg data, int disp, TCGReg g, bool aligned,
                               MemOpIdx oi, TCGType type, bool is_ld, uint32_t fpu_insn)
{
    tcg_out_x86_access_at(s, data, disp, g, -1, aligned, oi, type, is_ld, fpu_insn);
}

static void tcg_out_jcc_slow(TCGContext *s, TCGLabelQemuLdst *l, int n, int jcc)
"""), (""" * for accesses from @addr + @disp + @lo to @addr + @disp + @hi.  @t is a
 * register for other values.  tcg_flat_exception() has to know this code.
 */
static void tcg_out_flat_check(TCGContext *s, TCGLabelQemuLdst *l, int k, TCGReg addr, TCGReg g,
                               TCGReg t, int disp, MemOpIdx oi, bool wr, int lo, int hi)
{
    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int size = memop_size(get_memop(oi)), last;
    TCGReg from = addr;

    tcg_debug_assert(s->page_bits == FLAT_BASE_BIAS);
""", """ * for accesses from @addr + @disp + @lo to @addr + @disp + @hi.  @t is a
 * register for other values.  tcg_flat_exception() has to know this code.
 *
 * If @index and the return value are true, @g is only the distance between the
 * guest and the host, and the access (the next instruction) has to add @addr.
 */
static bool tcg_out_flat_check(TCGContext *s, TCGLabelQemuLdst *l, int k, TCGReg addr, TCGReg g,
                               TCGReg t, int disp, MemOpIdx oi, bool wr, int lo, int hi, bool index)
{
    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int size = memop_size(get_memop(oi)), last;
    TCGReg from = addr;
    bool one;

    tcg_debug_assert(s->page_bits == FLAT_BASE_BIAS);
    if (a_mask && a_mask == size - 1 && size >= 16 && l->datalo_reg >= TCG_REG_XMM0) {
        /* The host has the same instruction: tcg_out_x86_access() */
        a_mask = 0;
        one = hi - lo < size;
    } else {
        /* An access over the end of the page causes an exception. */
        one = !a_mask && hi - lo < size && (size == 1 || !(s->range_checks & TB_CHECK_RANGE));
    }
"""), ("""    tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);

    if (a_mask && a_mask == size - 1 && size >= 16 && l->datalo_reg >= TCG_REG_XMM0) {
        /* The host has the same instruction: tcg_out_x86_access() */
        a_mask = 0;
        if (hi - lo < size) {
            tcg_out_jcc_slow(s, l, 0, JCC_JL);
            return;
        }
    }
    if (!a_mask && hi - lo < size && !(s->range_checks & TB_CHECK_RANGE)) {
        /* An access over the end of the page causes an exception. */
        tcg_out_jcc_slow(s, l, 0, JCC_JL);
        return;
    }
""", """    if (one && index) {
        /* See flat_none() */
        tcg_out_modrm(s, OPC_TESTB + P_REXB_R + P_REXB_RM, g, g);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
        return true;
    }
    tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);
    if (one) {
        tcg_out_jcc_slow(s, l, 0, JCC_JL);
        return false;
    }
"""), ("""        tcg_out_modrm(s, 0xba | P_EXT, 4, t);
        tcg_out8(s, s->page_bits);
        tcg_out_jcc_slow(s, l, 0, JCC_JB);
    }
}
""", """        tcg_out_modrm(s, 0xba | P_EXT, 4, t);
        tcg_out8(s, s->page_bits);
        tcg_out_jcc_slow(s, l, 0, JCC_JB);
    }
    return false;
}
"""), ("        tcg_out_flat_check(s, l, k, addr, g, t, disp, oi, wr, lo, hi);", "        tcg_out_flat_check(s, l, k, addr, g, t, disp, oi, wr, lo, hi, false);"),
    ("        tcg_out_flat_check(s, l, k, addr, g, t, 0, oi, true, 0, hi);", "        tcg_out_flat_check(s, l, k, addr, g, t, 0, oi, true, 0, hi, false);")])
