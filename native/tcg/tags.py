#!/usr/bin/env python3
"""tags.py <qemu-src> (after stack.py): a shorter address check.

The TLB has the address of the page with some flags in its lower bits, and each access made such an address from its own
one with AND and a mask of four bytes.  Now the TLB has this value rotated: the number of the page is at the bottom and the
flags are at the top.  A shift makes the number from an address, that is three bytes less in each of about a third of all
instructions of the guest.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("tags.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("tags: %s OK" % path)


sub("include/exec/tlb-common.h", [
("""        uintptr_t addr_read;
        uintptr_t addr_write;
        uintptr_t addr_code;
""", """        /* Rotated by TARGET_PAGE_BITS, see tlb_tag(); -1 if not valid */
        uintptr_t addr_read;
        uintptr_t addr_write;
        uintptr_t addr_code;
"""),
])
s = open(ROOT + "accel/tcg/cputlb.c").read()
a = """static inline uint64_t tlb_read_idx(const CPUTLBEntry *entry,
"""
assert s.count(a) == 1
s = s.replace(a, """/*
 * The TLB has the address of a page (in the upper bits) and flags rotated, so
 * that generated code only has to shift an address to compare it.
 */
static inline uint64_t tlb_tag(uint64_t addr)
{
    return ror64(addr, TARGET_PAGE_BITS);
}

static inline uint64_t tlb_untag(uint64_t tag)
{
    return rol64(tag, TARGET_PAGE_BITS);
}

""" + a)
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
s = open(ROOT + "accel/tcg/cputlb.c").read()
for old, new, cnt in (
    ("    return qatomic_read(ptr);\n}\n\nstatic inline uint64_t tlb_addr_write", "    return tlb_untag(qatomic_read(ptr));\n}\n\nstatic inline uint64_t tlb_addr_write", 1),
    ("index = (addr >> TARGET_PAGE_BITS) & (n * 2 - 1);", "index = tlb_untag(addr) >> TARGET_PAGE_BITS & (n * 2 - 1);", 1),
    ("new.table[(addr >> TARGET_PAGE_BITS) & (n * 2 - 1)] = *te;", "new.table[tlb_untag(addr) >> TARGET_PAGE_BITS & (n * 2 - 1)] = *te;", 1),
    ("page == (tlb_entry->addr_read & mask) ||", "page == (tlb_untag(tlb_entry->addr_read) & mask) ||", 1),
    ("page == (tlb_entry->addr_code & mask));", "page == (tlb_untag(tlb_entry->addr_code) & mask));", 1),
    ("    uintptr_t addr = tlb_entry->addr_write;\n", "    uintptr_t addr = tlb_untag(tlb_entry->addr_write);\n", 1),
    ("                        tlb_entry->addr_write | TLB_NOTDIRTY);", "                        tlb_entry->addr_write | tlb_tag(TLB_NOTDIRTY));", 1),
    ("    if (tlb_entry->addr_write == (addr | TLB_NOTDIRTY) &&", "    if (tlb_entry->addr_write == tlb_tag(addr | TLB_NOTDIRTY) &&", 1),
    ("        tlb_entry->addr_write = addr;\n", "        tlb_entry->addr_write = tlb_tag(addr);\n", 1),
    ("    ent->addr_idx[access_type] = address;\n", "    ent->addr_idx[access_type] = tlb_tag(address);\n", 1),
    ("    tlb_addr |= tlbe->addr_read;\n", "    tlb_addr |= tlb_untag(tlbe->addr_read);\n", 1),
):
    if s.count(old) != cnt:
        sys.exit("tags.py: cputlb.c: %d times: %s" % (s.count(old), old))
    s = s.replace(old, new)
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("tags: accel/tcg/cputlb.c OK")

sub("tcg/i386/tcg-target.c.inc", [
# the general path
("""        tlb_mask = s->page_mask | a_mask;
        tgen_arithi(s, ARITH_AND + trexw, TCG_REG_L1, tlb_mask, 0);

        /* cmp 0(TCG_REG_L0), TCG_REG_L1 */
        tcg_out_modrm_offset(s, OPC_CMP_GvEv + trexw,
                             TCG_REG_L1, TCG_REG_L0, cmp_ofs);
""", """        QEMU_BUILD_BUG_ON(TCG_TARGET_REG_BITS != 64);
        tlb_mask = s->page_mask | a_mask;
        tcg_out_tlb_tag(s, TCG_REG_L1, a_mask, tlb_mask, trexw);

        /* cmp 0(TCG_REG_L0), TCG_REG_L1 */
        tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW,
                             TCG_REG_L1, TCG_REG_L0, cmp_ofs);
"""),
("""static TCGLabelQemuLdst *prepare_host_addr(TCGContext *s, HostAddress *h,
                                           TCGReg addr, MemOpIdx oi, bool is_ld)
{
""", """static void tcg_out_tlb_tag(TCGContext *s, TCGReg t, unsigned a_mask,
                            int tlb_mask, int rexw);

static TCGLabelQemuLdst *prepare_host_addr(TCGContext *s, HostAddress *h,
                                           TCGReg addr, MemOpIdx oi, bool is_ld)
{
"""),
("""static void tcg_out_tlb_cmp(TCGContext *s, TCGReg addr, int disp,
""", """/*
 * From an address in @t to what must be in the TLB, see tlb_tag(): the number
 * of the page, and above it zeros, or a part of the address that must be zero.
 */
static void tcg_out_tlb_tag(TCGContext *s, TCGReg t, unsigned a_mask,
                            int tlb_mask, int rexw)
{
    if (a_mask) {
        tgen_arithi(s, ARITH_AND + rexw, t, tlb_mask, 0);
        tcg_out_shifti(s, SHIFT_ROR + P_REXW, t, s->page_bits);
    } else {
        tcg_out_shifti(s, SHIFT_SHR + rexw, t, s->page_bits);
    }
}

static void tcg_out_tlb_cmp(TCGContext *s, TCGReg addr, int disp,
"""),
("""    tgen_arithi(s, ARITH_AND + P_REXW, t, (int)(s->page_mask | a_mask), 0);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, g,
                         wr ? offsetof(CPUTLBEntry, addr_write)
""", """    tcg_out_tlb_tag(s, t, a_mask, s->page_mask | a_mask, P_REXW);
    tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, g,
                         wr ? offsetof(CPUTLBEntry, addr_write)
"""),
# the common routine for one access
("""                    tgen_arithi(s, ARITH_AND + P_REXW, t, -4096 | a_mask, 0);
                    tcg_out_shifti(s, SHIFT_SHR, g, 12 - CPU_TLB_ENTRY_BITS);
""", """                    if (a_mask) {
                        tgen_arithi(s, ARITH_AND + P_REXW, t, -4096 | a_mask, 0);
                        tcg_out_shifti(s, SHIFT_ROR + P_REXW, t, 12);
                    } else {
                        tcg_out_shifti(s, SHIFT_SHR + P_REXW, t, 12);
                    }
                    tcg_out_shifti(s, SHIFT_SHR, g, 12 - CPU_TLB_ENTRY_BITS);
"""),
# the pages of the stack
("""            /* It must be possible to read and to write it. */
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
                                 offsetof(CPUTLBEntry, addr_read));
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
            no[0] = s->code_ptr++;
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
                                 offsetof(CPUTLBEntry, addr_write));
""", """            /* It must be possible to read and to write it. */
            tcg_out_mov(s, TCG_TYPE_I64, v, t);
            tcg_out_shifti(s, SHIFT_SHR + P_REXW, v, 12);
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, v, u,
                                 offsetof(CPUTLBEntry, addr_read));
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
            no[0] = s->code_ptr++;
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, v, u,
                                 offsetof(CPUTLBEntry, addr_write));
"""),
("""            tcg_out_modrm_offset(s, 0x87 + P_REXW, v, TCG_AREG0,
                                 NEG_OFS(stack_page[k].page));
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
""", """            tcg_out_modrm_offset(s, 0x87 + P_REXW, v, TCG_AREG0,
                                 NEG_OFS(stack_page[k].page));
            tcg_out_shifti(s, SHIFT_SHR + P_REXW, t, 12);
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
"""),
])
