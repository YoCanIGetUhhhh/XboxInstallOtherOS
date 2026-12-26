#!/usr/bin/env python3
"""tlbfast.py <qemu-src> (after loop.py): faster handling of guest addresses that are not in the table yet.

QEMU walks the four levels of the guest's page tables with several calls for each level, and searches its description
of the memory for each page.  The usual case (page tables and page in RAM, accessed and dirty bits already set) is done
in one function here.  It remembers the last level of tables for each 2 MB, as real CPUs do; everything is forgotten
with each TLB flush.  All other cases, and all page faults, take the normal way.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("tlbfast.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("tlbfast: %s OK" % path)


sub("include/hw/core/cpu.h", [("""typedef struct CPUTLBCommon {
""", """/*
 * For page table walks of the target: the last level of page tables for some
 * addresses, and plain RAM.  An entry is valid if the lower 12 bits of @ctx
 * are the same as @epoch, which changes with each TLB flush.
 */
typedef struct CPUWalkEntry {
    uint64_t tag;
    uint64_t ctx;
    uint64_t *table;
    uint64_t prot;
} CPUWalkEntry;

#define CPU_WALK_ENTRIES 512

typedef struct CPUWalkCache {
    uint32_t epoch;
    unsigned next_ram;
    struct {
        uint64_t start, size;
        uint8_t *host;
        uint64_t ram_addr;
    } ram[4];
    CPUWalkEntry e[CPU_WALK_ENTRIES];
} CPUWalkCache;

typedef struct CPUTLBCommon {
    CPUWalkCache *walk;
""")])

s = open(ROOT + "accel/tcg/cputlb.c").read()


def rep(a, b, n=1):
    global s
    if s.count(a) != n:
        sys.exit("tlbfast.py: cputlb.c: expected %d match(es), found %d for:\n%s" % (n, s.count(a), a))
    s = s.replace(a, b)


rep("""/* Forget the blocks from a page whose mapping has changed. */
static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

""", """static void tlb_walk_flush(CPUState *cpu, bool ram)
{
    CPUWalkCache *w = cpu->neg.tlb.c.walk;

    if (unlikely(++w->epoch == 1 << 12)) {
        memset(w->e, 0, sizeof(w->e));
        w->epoch = 1;
    }
    if (ram) {
        memset(w->ram, 0, sizeof(w->ram));
    }
}

/* Forget the blocks from a page whose mapping has changed. */
static void tlb_flush_page_jmp_cache(CPUState *cpu, vaddr page, bool all)
{
    CPUTLBContexts *cs = cpu->neg.tlb.c.ctxs;

    tlb_walk_flush(cpu, false);
""")
rep("""    if (!keep) {
        tlb_clear_jmp_cache(cpu, true);
    }
""", """    if (!keep) {
        tlb_walk_flush(cpu, false);
        tlb_clear_jmp_cache(cpu, true);
    }
""")
rep("""    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    tcg_flush_jmp_cache(cpu);

    if (to_clean == ALL_MMUIDX_BITS) {
""", """    qemu_spin_unlock(&cpu->neg.tlb.c.lock);

    /* If the memory map has changed, all of them are flushed. */
    tlb_walk_flush(cpu, asked == ALL_MMUIDX_BITS);
    tcg_flush_jmp_cache(cpu);

    if (to_clean == ALL_MMUIDX_BITS) {
""")
# split tlb_set_page_full()
rep("""    unsigned int index, read_flags, write_flags;
    uintptr_t addend;
    CPUTLBEntry *te, tn;
    hwaddr iotlb, xlat, sz, paddr_page;
    vaddr addr_page;
    int asidx, wp_flags, prot;
    bool is_ram, is_romd, direct_write = false;
""", """    unsigned int read_flags, write_flags;
    uintptr_t addend;
    hwaddr iotlb, xlat, sz, paddr_page;
    vaddr addr_page;
    int asidx, prot;
    bool is_ram, is_romd, direct_write = false;
""")
rep("""void tlb_set_page_full(CPUState *cpu, int mmu_idx,
                       vaddr addr, CPUTLBEntryFull *full)
{
    CPUTLB *tlb = &cpu->neg.tlb;
    CPUTLBDesc *desc = tlb->d[mmu_idx];
    CPUTLBContexts *cs = tlb->c.ctxs;
    MemoryRegionSection *section;
""", """static void tlb_install(CPUState *cpu, int mmu_idx, vaddr addr_page,
                        hwaddr paddr_page, CPUTLBEntryFull *full, int prot,
                        uintptr_t addend, hwaddr iotlb,
                        unsigned int read_flags, unsigned int write_flags,
                        bool direct_write);

void tlb_set_page_full(CPUState *cpu, int mmu_idx,
                       vaddr addr, CPUTLBEntryFull *full)
{
    CPUTLB *tlb = &cpu->neg.tlb;
    CPUTLBDesc *desc = tlb->d[mmu_idx];
    MemoryRegionSection *section;
""")
rep("""    wp_flags = cpu_watchpoint_address_matches(cpu, addr_page,
                                              TARGET_PAGE_SIZE);
""", """    tlb_install(cpu, mmu_idx, addr_page, paddr_page, full, prot, addend, iotlb,
                read_flags, write_flags, direct_write);
}

/*
 * If there is plain, writable RAM at this physical address, return the host
 * address and the ram_addr_t.
 */
void *tlb_plain_ram(CPUState *cpu, hwaddr paddr, ram_addr_t *ram_addr)
{
    CPUWalkCache *w = cpu->neg.tlb.c.walk;
    MemoryRegionSection *section;
    hwaddr page = paddr & TARGET_PAGE_MASK, xlat, sz = TARGET_PAGE_SIZE;
    int i, prot = PAGE_READ | PAGE_WRITE;

    for (i = 0; i < ARRAY_SIZE(w->ram); i++) {
        if (likely(paddr - w->ram[i].start < w->ram[i].size)) {
            *ram_addr = w->ram[i].ram_addr + (paddr - w->ram[i].start);
            return w->ram[i].host + (paddr - w->ram[i].start);
        }
    }

    section = address_space_translate_for_iotlb(cpu, 0, page, &xlat, &sz,
                                                MEMTXATTRS_UNSPECIFIED, &prot);
    if (sz < TARGET_PAGE_SIZE || prot != (PAGE_READ | PAGE_WRITE) ||
        !memory_region_is_ram(section->mr) || section->readonly ||
        memory_region_is_romd(section->mr) ||
        page < section->offset_within_address_space ||
        int128_ge(int128_make64(page - section->offset_within_address_space),
                  section->size) ||
        xlat != page - section->offset_within_address_space +
                section->offset_within_region ||
        !QEMU_IS_ALIGNED(section->offset_within_address_space |
                         section->offset_within_region |
                         int128_getlo(section->size), TARGET_PAGE_SIZE)) {
        return NULL;
    }
    i = w->next_ram++ % ARRAY_SIZE(w->ram);
    w->ram[i].start = section->offset_within_address_space;
    w->ram[i].size = int128_get64(section->size);
    w->ram[i].host = memory_region_get_ram_ptr(section->mr) +
                     section->offset_within_region;
    w->ram[i].ram_addr = memory_region_get_ram_addr(section->mr) +
                         section->offset_within_region;
    *ram_addr = w->ram[i].ram_addr + (paddr - w->ram[i].start);
    return w->ram[i].host + (paddr - w->ram[i].start);
}

/* The same as tlb_set_page_full() for a page from tlb_plain_ram(). */
void tlb_set_page_ram(CPUState *cpu, int mmu_idx, vaddr addr,
                      CPUTLBEntryFull *full, void *host, ram_addr_t ram_addr)
{
    unsigned int write_flags = 0;
    bool direct_write = false;

    if (full->lg_page_size > TARGET_PAGE_BITS) {
        tlb_add_large_page(cpu->neg.tlb.d[mmu_idx], addr, full->lg_page_size);
    }
    if (full->prot & PAGE_WRITE) {
        if (cpu_physical_memory_is_clean(ram_addr)) {
            write_flags |= TLB_NOTDIRTY;
        } else {
            direct_write = true;
        }
    }
    tlb_install(cpu, mmu_idx, addr & TARGET_PAGE_MASK, full->phys_addr, full,
                full->prot, (uintptr_t)host, ram_addr, 0, write_flags,
                direct_write);
}

static void tlb_install(CPUState *cpu, int mmu_idx, vaddr addr_page,
                        hwaddr paddr_page, CPUTLBEntryFull *full, int prot,
                        uintptr_t addend, hwaddr iotlb,
                        unsigned int read_flags, unsigned int write_flags,
                        bool direct_write)
{
    CPUTLB *tlb = &cpu->neg.tlb;
    CPUTLBDesc *desc = tlb->d[mmu_idx];
    CPUTLBContexts *cs = tlb->c.ctxs;
    CPUTLBEntry *te, tn;
    unsigned int index;
    int wp_flags;

    wp_flags = cpu_watchpoint_address_matches(cpu, addr_page,
                                              TARGET_PAGE_SIZE);
""")
rep("""void tlb_init(CPUState *cpu)
{
    CPUTLBContexts *cs = g_new0(CPUTLBContexts, 1);
    int i;
""", """void tlb_init(CPUState *cpu)
{
    CPUTLBContexts *cs = g_new0(CPUTLBContexts, 1);
    int i;

    cpu->neg.tlb.c.walk = g_new0(CPUWalkCache, 1);
    cpu->neg.tlb.c.walk->epoch = 1;
""")
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("tlbfast: accel/tcg/cputlb.c OK")

sub("include/exec/cputlb.h", [("""void tlb_set_page_full(CPUState *cpu, int mmu_idx, vaddr addr,
                       CPUTLBEntryFull *full);
""", """void tlb_set_page_full(CPUState *cpu, int mmu_idx, vaddr addr,
                       CPUTLBEntryFull *full);
void *tlb_plain_ram(CPUState *cpu, hwaddr paddr, ram_addr_t *ram_addr);
void tlb_set_page_ram(CPUState *cpu, int mmu_idx, vaddr addr,
                      CPUTLBEntryFull *full, void *host, ram_addr_t ram_addr);
""")])

sub("target/i386/tcg/system/excp_helper.c", [
("""bool x86_cpu_tlb_fill(CPUState *cs, vaddr addr, int size,
""", """/*
 * The usual case of x86_cpu_tlb_fill(): long mode, everything is in RAM, and
 * nothing has to be written to the page tables.  Otherwise return false and
 * let mmu_translate() do it.
 */
static bool x86_fast_tlb_fill(CPUState *cs, CPUX86State *env, vaddr addr,
                              MMUAccessType access_type, int mmu_idx)
{
    CPUWalkCache *w = cs->neg.tlb.c.walk;
    const bool is_user = is_mmu_index_user(mmu_idx);
    const bool nxe = env->efer & MSR_EFER_NXE;
    uint64_t rsvd, cr3, ctx, tag, pte, perm, *table;
    uint32_t need;
    ram_addr_t ram_addr;
    CPUWalkEntry *e;
    CPUTLBEntryFull full;
    int prot, shift = 12;
    void *host;
    hwaddr paddr;

    if (mmu_idx == MMU_PHYS_IDX || mmu_idx == MMU_NESTED_IDX ||
        !(env->cr[0] & CR0_PG_MASK) || !(env->hflags & HF_LMA_MASK) ||
        (env->hflags & HF_SMM_MASK) || (env->hflags2 & HF2_NPT_MASK) ||
        (env->cr[4] & (CR4_LA57_MASK | CR4_PKE_MASK | CR4_PKS_MASK)) ||
        x86_get_a20_mask(env) != -1) {
        return false;
    }
    if (is_mmu_index_32(mmu_idx)) {
        addr = (uint32_t)addr;
    } else if ((int64_t)addr >> 47 != 0 && (int64_t)addr >> 47 != -1) {
        return false;
    }

    rsvd = ~MAKE_64BIT_MASK(0, env_archcpu(env)->phys_bits) & PG_ADDRESS_MASK;
    if (!nxe) {
        rsvd |= PG_NX_MASK;
    }
    cr3 = env->cr[3] & PG_ADDRESS_MASK;
    ctx = cr3 | w->epoch;
    tag = addr >> 21;
    e = &w->e[(tag ^ (tag >> 18)) % CPU_WALK_ENTRIES];

    if (likely(e->tag == tag && e->ctx == ctx)) {
        table = e->table;
        perm = e->prot;
        pte = qatomic_read(&table[(addr >> 12) & 0x1ff]);
        if (!(pte & PG_PRESENT_MASK) || (pte & rsvd)) {
            return false;
        }
    } else {
        table = tlb_plain_ram(cs, cr3, &ram_addr);
        perm = PG_NX_MASK | PG_USER_MASK | PG_RW_MASK;
        for (shift = 39; ; shift -= 9) {
            if (!table) {
                return false;
            }
            pte = qatomic_read(&table[(addr >> shift) & 0x1ff]);
            if (!(pte & PG_PRESENT_MASK) || (pte & rsvd)) {
                return false;
            }
            if (shift == 12) {
                e->tag = tag;
                e->ctx = ctx;
                e->table = table;
                e->prot = perm;
                break;
            }
            if (pte & PG_PSE_MASK) {
                if (shift == 39 ||
                    (pte & (MAKE_64BIT_MASK(0, shift) & PG_ADDRESS_MASK &
                            ~PG_PSE_PAT_MASK))) {
                    return false;
                }
                break;
            }
            if (!(pte & PG_ACCESSED_MASK)) {
                return false;
            }
            perm &= pte ^ PG_NX_MASK;
            table = tlb_plain_ram(cs, pte & PG_ADDRESS_MASK, &ram_addr);
        }
    }
    perm &= pte ^ PG_NX_MASK;

    need = access_type == MMU_DATA_STORE ? PG_ACCESSED_MASK | PG_DIRTY_MASK
                                         : PG_ACCESSED_MASK;
    if ((pte & need) != need) {
        return false;
    }

    /* As mmu_translate() */
    if (is_user && !(perm & PG_USER_MASK)) {
        return false;
    }
    prot = 0;
    if (!is_mmu_index_smap(mmu_idx) || !(perm & PG_USER_MASK)) {
        prot |= PAGE_READ;
        if (((perm & PG_RW_MASK) ||
             !(is_user || (env->cr[0] & CR0_WP_MASK))) &&
            (pte & PG_DIRTY_MASK)) {
            prot |= PAGE_WRITE;
        }
    }
    if ((perm & PG_NX_MASK) &&
        (is_user || !((env->cr[4] & CR4_SMEP_MASK) && (perm & PG_USER_MASK)))) {
        prot |= PAGE_EXEC;
    }
    if (!(prot & (1 << access_type))) {
        return false;
    }

    paddr = (pte & PG_ADDRESS_MASK & ~MAKE_64BIT_MASK(0, shift)) |
            (addr & MAKE_64BIT_MASK(0, shift) & TARGET_PAGE_MASK);
    host = tlb_plain_ram(cs, paddr, &ram_addr);
    if (!host) {
        return false;
    }
    full = (CPUTLBEntryFull) {
        .phys_addr = paddr,
        .attrs = cpu_get_mem_attrs(env),
        .prot = prot,
        .lg_page_size = shift,
        .scope = (pte & PG_GLOBAL_MASK) && (env->cr[4] & CR4_PGE_MASK)
                 ? TLB_SCOPE_GLOBAL
                 : is_user ? TLB_SCOPE_USER : TLB_SCOPE_CONTEXT,
    };
    tlb_set_page_ram(cs, mmu_idx, addr, &full, host, ram_addr);
    return true;
}

bool x86_cpu_tlb_fill(CPUState *cs, vaddr addr, int size,
"""),
("""    TranslateResult out;
    TranslateFault err;

    if (get_physical_address(""", """    TranslateResult out;
    TranslateFault err;

    if (likely(x86_fast_tlb_fill(cs, env, addr, access_type, mmu_idx))) {
        return true;
    }

    if (get_physical_address("""),
])
