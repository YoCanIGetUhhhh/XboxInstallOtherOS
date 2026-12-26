#!/usr/bin/env python3
"""protect.py <qemu-src> (after flat.py): the page of a new block is protected against writes before its code is read.

QEMU translates a block first, and then watches the page for writes, if there was no other block in this page before.  If
another virtual CPU changes the code in between, nobody notices it, and the old code runs forever.  Linux changes its own
code all the time while it starts ("Oops: int3" in one of 250 starts with 3 virtual CPUs).

A write that is on its way at this moment can still be missed.  So the code is compared again after the translation.

And the other way round: a write to a page with code first invalidates the blocks there, and then writes.  If another
virtual CPU translates the old code again in between, its block is not invalidated.  So after the write we look if there
was a new block in this page.
"""
import re, sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("protect.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("protect: %s OK" % path)


sub("accel/tcg/tb-maint.c", [
("""void tb_lock_page0(tb_page_addr_t paddr)
{
    page_lock(page_find_alloc(paddr >> TARGET_PAGE_BITS, true));
}
""", """/*
 * From now on, writes to this page wait until the block is complete, and then
 * invalidate it.  If there is a block in the page already, it is protected.
 */
static void page_protect_code(tb_page_addr_t paddr, PageDesc *pd)
{
    if (!pd->first_tb) {
        tlb_protect_code(paddr & TARGET_PAGE_MASK);
    }
}

void tb_lock_page0(tb_page_addr_t paddr)
{
    PageDesc *pd = page_find_alloc(paddr >> TARGET_PAGE_BITS, true);

    page_lock(pd);
    page_protect_code(paddr, pd);
}
"""),
("""    if (pindex0 < pindex1) {
        /* Correct locking order, we may block. */
        page_lock(pd1);
        return;
    }
""", """    if (pindex0 < pindex1) {
        /* Correct locking order, we may block. */
        page_lock(pd1);
        page_protect_code(paddr1, pd1);
        return;
    }
"""),
("""    if (!page_trylock(pd1)) {
        return;
    }
""", """    if (!page_trylock(pd1)) {
        page_protect_code(paddr1, pd1);
        return;
    }
"""),
])
s = open(ROOT + "accel/tcg/tb-maint.c").read()
i = s.index("     * Drop the lock on page0 and get both page locks in the right order.\n")
j = s.index("\n}\n", i)
f = s[i:j]
a = "    page_lock(pd0);\n"
if f.count(a) != 1 or f.count("    page_lock(pd1);\n") != 1:
    sys.exit("protect.py: tb_lock_page1:\n" + f)
f = f.replace(a, a + "    page_protect_code(paddr0, pd0);\n    page_protect_code(paddr1, pd1);\n") if f.index(a) > f.index("    page_lock(pd1);\n") else \
    f.replace("    page_lock(pd1);\n", "    page_lock(pd1);\n    page_protect_code(paddr0, pd0);\n    page_protect_code(paddr1, pd1);\n")
s = s[:i] + f + s[j:]
open(ROOT + "accel/tcg/tb-maint.c", "w").write(s)

sub("accel/tcg/translate-all.c", [
# --- from the store
("""        tb_lock_page0(phys_pc);
        existing_tb = tb_link_page(tb);
        if (unlikely(existing_tb != tb)) {
""", """        tb_lock_page0(phys_pc);
        if (unlikely(tb->key != tcg_store_hash2(host_pc, tb->size))) {
            /* Another vCPU has changed the code before the page was locked. */
            tb_unlock_pages(tb);
            tb_set_page_addr0(tb, -1);
            qatomic_store_release(&tb->store_state, TB_STORE_DORMANT);
            return NULL;
        }
        existing_tb = tb_link_page(tb);
        if (unlikely(existing_tb != tb)) {
"""),
# --- a new one
("""        tcg_store_misses++;
        guest_size = MIN(sizeof(guest_code), -(pc | TARGET_PAGE_MASK));
        memcpy(guest_code, host_pc, guest_size);
    }
""", """        tcg_store_misses++;
        may_store = true;
    }
"""),
("""    int guest_size = 0;

    assert_memory_lock();
""", """    int guest_size = 0;
    bool may_store = false;

    assert_memory_lock();
"""),
("""    if (phys_pc != -1) {
        tb_lock_page0(phys_pc);
    }

    tcg_ctx->gen_tb = tb;
""", """    if (phys_pc != -1) {
        tb_lock_page0(phys_pc);
        if (host_pc) {
            guest_size = MIN(sizeof(guest_code), -(pc | TARGET_PAGE_MASK));
            memcpy(guest_code, host_pc, guest_size);
        }
    }

    tcg_ctx->gen_tb = tb;
"""),
("""    tcg_ctx->gen_tb = NULL;

    cold_end = tcg_ctx->code_ptr;
""", """    tcg_ctx->gen_tb = NULL;

    if (unlikely(guest_size && memcmp(guest_code, host_pc, MIN(tb->size, guest_size)))) {
        /*
         * The code has changed: a write of another vCPU that was on its way
         * when the page was protected.  Begin again.
         */
        tb_unlock_pages(tb);
        tcg_ctx->cold_gen_ptr = tb;
        goto buffer_overflow;
    }

    cold_end = tcg_ctx->code_ptr;
"""),
("""    if (tb->size <= guest_size && tb_page_addr1(tb) == -1 &&
        tcg_ctx->nb_ahead <= TB_AHEAD_MAX &&
        !memcmp(guest_code, host_pc, tb->size)) {
""", """    if (may_store && tb->size <= guest_size && tb_page_addr1(tb) == -1 &&
        tcg_ctx->nb_ahead <= TB_AHEAD_MAX) {
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# After a write to a page with code
# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/tb-internal.h", [("""void tb_lock_page0(tb_page_addr_t);
""", """void tb_lock_page0(tb_page_addr_t);
/* How often a translation has begun in this page (or in another one with the same number) */
#define TB_PAGE_STARTS  4096
extern uint32_t tb_page_starts[TB_PAGE_STARTS];
static inline uint32_t *tb_page_start(ram_addr_t addr)
{
    return &tb_page_starts[(addr >> TARGET_PAGE_BITS) % TB_PAGE_STARTS];
}
""")])
sub("accel/tcg/tb-maint.c", [("""static void page_protect_code(tb_page_addr_t paddr, PageDesc *pd)
{
""", """uint32_t tb_page_starts[TB_PAGE_STARTS];

static void page_protect_code(tb_page_addr_t paddr, PageDesc *pd)
{
    /* Also a memory barrier; pairs with tlb_code_written(). */
    qatomic_inc(tb_page_start(paddr));
""")])
sub("include/hw/core/cpu.h", [("""typedef struct CPUTLBCommon {
""", """typedef struct CPUTLBCommon {
    /* Writes to pages with code, see tlb_code_written() */
    int nb_code_writes;
    struct {
        uint64_t addr;
        uint32_t size;
        uint32_t starts;
    } code_write[2];
""")])
sub("include/exec/cputlb.h", [("""void tlb_set_page_full(CPUState *cpu, int mmu_idx, vaddr addr,
                       CPUTLBEntryFull *full);
""", """void tlb_set_page_full(CPUState *cpu, int mmu_idx, vaddr addr,
                       CPUTLBEntryFull *full);
/* After writing to memory that was looked up with the functions here */
void tlb_code_written_slow(CPUState *cpu);
static inline void tlb_code_written(CPUState *cpu)
{
    if (unlikely(cpu->neg.tlb.c.nb_code_writes)) {
        tlb_code_written_slow(cpu);
    }
}
""")])
s = open(ROOT + "accel/tcg/cputlb.c").read()


def rep(old, new, cnt=1):
    global s
    if s.count(old) != cnt:
        sys.exit("protect.py: cputlb.c: expected %d matches, found %d for:\n%s" % (cnt, s.count(old), old))
    s = s.replace(old, new)


rep("""    ram_addr_t ram_addr = mem_vaddr + full->xlat_section;

    trace_memory_notdirty_write_access(mem_vaddr, ram_addr, size);

    if (!cpu_physical_memory_get_dirty_flag(ram_addr, DIRTY_MEMORY_CODE)) {
        tb_invalidate_phys_range_fast(ram_addr, size, retaddr);
    }
""", """    ram_addr_t ram_addr = mem_vaddr + full->xlat_section;

    trace_memory_notdirty_write_access(mem_vaddr, ram_addr, size);

    if (!cpu_physical_memory_get_dirty_flag(ram_addr, DIRTY_MEMORY_CODE)) {
        CPUTLBCommon *c = &cpu->neg.tlb.c;
        uint32_t starts = qatomic_read(tb_page_start(ram_addr));
        int i;

        smp_mb();
        tb_invalidate_phys_range_fast(ram_addr, size, retaddr);
        i = c->nb_code_writes;
        i = i < ARRAY_SIZE(c->code_write) ? i : 0;
        c->code_write[i].addr = ram_addr;
        c->code_write[i].size = size;
        c->code_write[i].starts = starts;
        c->nb_code_writes = i + 1;
    }
""")
rep("""static int probe_access_internal(CPUState *cpu, vaddr addr,
""", """/*
 * The last write was to a page with code, and has invalidated the blocks there
 * before it changed the memory.  If another vCPU has begun to translate this
 * page since then, it may have seen the old code.
 */
void tlb_code_written_slow(CPUState *cpu)
{
    CPUTLBCommon *c = &cpu->neg.tlb.c;
    int n = c->nb_code_writes;

    c->nb_code_writes = 0;
    /* Pairs with page_protect_code(). */
    smp_mb();
    for (int i = 0; i < n; i++) {
        if (unlikely(qatomic_read(tb_page_start(c->code_write[i].addr)) != c->code_write[i].starts)) {
            tb_invalidate_phys_range_fast(c->code_write[i].addr, c->code_write[i].size, 0);
        }
    }
}

static int probe_access_internal(CPUState *cpu, vaddr addr,
""")
for n, t in (("1", "uint8_t"), ("2", "uint16_t"), ("4", "uint32_t"), ("8", "uint64_t"), ("16", "Int128")):
    rep("static void do_st%s_mmu(CPUState *cpu, vaddr addr, %s val,\n" % (n, t),
        "static void do_st%s_mmu_early(CPUState *cpu, vaddr addr, %s val,\n" % (n, t))
rep("""#include "ldst_common.c.inc"
""", "".join("""static void do_st%s_mmu(CPUState *cpu, vaddr addr, %s val, MemOpIdx oi, uintptr_t ra)
{
    do_st%s_mmu_early(cpu, addr, val, oi, ra);
    tlb_code_written(cpu);
}

""" % (n, t, n) for n, t in (("1", "uint8_t"), ("2", "uint16_t"), ("4", "uint32_t"), ("8", "uint64_t"), ("16", "Int128"))) + """#include "ldst_common.c.inc"
""")
rep("#define ATOMIC_MMU_CLEANUP\n", "#define ATOMIC_MMU_CLEANUP  tlb_code_written(env_cpu(env))\n")
i = s.index("void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,\n                         uint8_t (*vregs)[32])\n{")
j = s.index("\n}\n", i)
f = s[i:j]
if f.count("    x86_slow_access(env, rec, regs, vregs, &addr, &oi);\n") != 2:
    sys.exit("protect.py: tcg_x86_slow_access")
f = f.replace("    x86_slow_access(env, rec, regs, vregs, &addr, &oi);\n", "    x86_slow_access(env, rec, regs, vregs, &addr, &oi);\n    tlb_code_written(cpu);\n")
s = s[:i] + f + s[j:]
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("protect: accel/tcg/cputlb.c OK")
sub("target/i386/tcg/mem_helper.c", [
("""#include "exec/cpu_ldst.h"
""", """#include "exec/cpu_ldst.h"
#include "exec/cputlb.h"
"""),
("""            memmove(hd, hs, len);
""", """            memmove(hd, hs, len);
            tlb_code_written(env_cpu(env));
"""),
("""                if (i < len) {
                    memcpy(hd + i, &val, len - i);
                }
            }
""", """                if (i < len) {
                    memcpy(hd + i, &val, len - i);
                }
            }
            tlb_code_written(env_cpu(env));
"""),
])
