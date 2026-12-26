#!/usr/bin/env python3
"""gap.py <qemu-src>: behind each page of the guest's main memory are 4 KB that cannot be accessed.

Generated code has to notice when an access goes over the end of a page, because the next page of the program is usually
somewhere else.  Now the CPU of the host does that: such an access hits the gap and causes an exception.  See flat.py.

So the memory is not in one piece for the devices of QEMU.  They get at most one page at a time, which they know from Xen.
"""
import re, sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("gap.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("gap: %s OK" % path)


sub("include/exec/ramblock.h", [("""struct RAMBlock {
    struct rcu_head rcu;
    struct MemoryRegion *mr;
""", """struct RAMBlock {
    struct rcu_head rcu;
    struct MemoryRegion *mr;
    /* Page N is at @host + 2 * N pages; between them nothing can be accessed */
    bool gapped;
""")])

sub("include/exec/ram_addr.h", [
("""static inline void *ramblock_ptr(RAMBlock *block, ram_addr_t offset)
{
    assert(offset_in_ramblock(block, offset));
    return (char *)block->host + offset;
}
""", """/* Where @offset is in a RAMBlock whose pages have gaps */
static inline ram_addr_t ram_gapped_offset(ram_addr_t offset)
{
    return offset + (offset & (ram_addr_t)TARGET_PAGE_MASK);
}

static inline void *ramblock_ptr(RAMBlock *block, ram_addr_t offset)
{
    assert(offset_in_ramblock(block, offset));
    return (char *)block->host +
           (block->gapped ? ram_gapped_offset(offset) : offset);
}

/* The opposite; false if @host is not in this block */
static inline bool ramblock_offset(RAMBlock *block, const void *host,
                                   ram_addr_t *offset)
{
    ram_addr_t d = (const uint8_t *)host - block->host;

    if (block->gapped) {
        if (d >= 2 * block->max_length || (d & TARGET_PAGE_SIZE)) {
            return false;
        }
        d = ((d & (ram_addr_t)TARGET_PAGE_MASK) >> 1) | (d & ~TARGET_PAGE_MASK);
    } else if (d >= block->max_length) {
        return false;
    }
    *offset = d;
    return true;
}

/* All of the guest's main memory, if it has gaps; otherwise both are 0 */
extern uintptr_t ram_gapped_start, ram_gapped_size;
/* In accel/tcg: can and may generated code use memory with gaps? */
bool tcg_wants_gapped_ram(void);
"""),
("""    uint64_t host_addr_offset =
            (uint64_t)(uintptr_t)(host_addr - (void *)rb->host);
    return host_addr_offset >> TARGET_PAGE_BITS;
""", """    ram_addr_t host_addr_offset = 0;

    ramblock_offset(rb, host_addr, &host_addr_offset);
    return host_addr_offset >> TARGET_PAGE_BITS;
"""),
])

sub("system/physmem.c", [
# --- allocation
("""static void ram_block_add(RAMBlock *new_block, Error **errp)
{
""", """uintptr_t ram_gapped_start, ram_gapped_size;

/* See RAMBlock.gapped */
static void *ram_alloc_gapped(size_t size)
{
    const size_t page = TARGET_PAGE_SIZE, all = 2 * size + 4 * page;
    uint8_t *p;
#ifdef _WIN32
    int64_t t;
#endif

    if (ram_gapped_size || qemu_real_host_page_size() != page) {
        return NULL;
    }
#ifdef _WIN32
    p = VirtualAlloc(NULL, all, MEM_RESERVE, PAGE_READWRITE);
    if (p && (uintptr_t)p < 4 * GiB) {
        /* An address minus an offset of 32 bits must not be negative. */
        VirtualFree(p, 0, MEM_RELEASE);
        p = VirtualAlloc((void *)(uintptr_t)(64 * GiB), all, MEM_RESERVE, PAGE_READWRITE);
    }
    if (!p) {
        return NULL;
    }
    t = g_get_monotonic_time();
    for (size_t i = 0; i < size; i += page) {
        if (!VirtualAlloc(p + 2 * page + 2 * i, page, MEM_COMMIT, PAGE_READWRITE)) {
            VirtualFree(p, 0, MEM_RELEASE);
            return NULL;
        }
    }
    fprintf(stderr, "memory with gaps: %d MB in %d ms\\n", (int)(size >> 20),
            (int)((g_get_monotonic_time() - t) / 1000));
#else
    p = mmap(NULL, all, PROT_READ | PROT_WRITE,
             MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) {
        return NULL;
    }
    if ((uintptr_t)p < 4 * GiB) {
        munmap(p, all);
        return NULL;
    }
    for (size_t i = 0; i < all; i += 2 * page) {
        /* MADV_GUARD_INSTALL */
        if ((madvise(p + page + i, page, 102) &&
             mprotect(p + page + i, page, PROT_NONE)) ||
            (i == 0 && mprotect(p, 2 * page, PROT_NONE))) {
            munmap(p, all);
            return NULL;
        }
    }
#endif
    p += 2 * page;
    ram_gapped_size = 2 * size;
    ram_gapped_start = (uintptr_t)p;
    return p;
}

static void ram_free_gapped(void *host, size_t size)
{
#ifdef _WIN32
    VirtualFree((uint8_t *)host - 2 * TARGET_PAGE_SIZE, 0, MEM_RELEASE);
#else
    munmap((uint8_t *)host - 2 * TARGET_PAGE_SIZE, 2 * size + 4 * TARGET_PAGE_SIZE);
#endif
    ram_gapped_start = ram_gapped_size = 0;
}

static void ram_block_add(RAMBlock *new_block, Error **errp)
{
"""),
("""        } else {
            new_block->host = qemu_anon_ram_alloc(new_block->max_length,
                                                  &new_block->mr->align,
                                                  shared, noreserve);
""", """        } else {
            if (tcg_enabled() && !shared && !noreserve &&
                new_block->max_length >= 32 * MiB && tcg_wants_gapped_ram() &&
                !strcmp(memory_region_name(new_block->mr), "pc.ram")) {
                new_block->host = ram_alloc_gapped(new_block->max_length);
                new_block->gapped = new_block->host;
            }
            if (!new_block->host) {
                new_block->host = qemu_anon_ram_alloc(new_block->max_length,
                                                      &new_block->mr->align,
                                                      shared, noreserve);
            }
"""),
("""            memory_try_enable_merging(new_block->host, new_block->max_length);
            free_on_error = true;
""", """            if (!new_block->gapped) {
                memory_try_enable_merging(new_block->host, new_block->max_length);
            }
            free_on_error = true;
"""),
("""    if (new_block->host) {
        qemu_ram_setup_dump(new_block->host, new_block->max_length);
""", """    if (new_block->host && !new_block->gapped) {
        qemu_ram_setup_dump(new_block->host, new_block->max_length);
"""),
("""    if (free_on_error) {
        qemu_anon_ram_free(new_block->host, new_block->max_length);
""", """    if (free_on_error && new_block->gapped) {
        ram_free_gapped(new_block->host, new_block->max_length);
        new_block->host = NULL;
    } else if (free_on_error) {
        qemu_anon_ram_free(new_block->host, new_block->max_length);
"""),
("""    } else {
        qemu_anon_ram_free(block->host, block->max_length);
    }

    if (block->guest_memfd >= 0) {
""", """    } else if (block->gapped) {
        ram_free_gapped(block->host, block->max_length);
    } else {
        qemu_anon_ram_free(block->host, block->max_length);
    }

    if (block->guest_memfd >= 0) {
"""),
# --- not more than one page at a time
("""    if (xen_enabled() && memory_access_is_direct(mr, is_write, attrs)) {
        hwaddr page""", """    if ((xen_enabled() || ram_gapped_size) &&
        memory_access_is_direct(mr, is_write, attrs)) {
        hwaddr page"""),
("""        *size = MIN(*size, block->max_length - addr);
        len = *size;
""", """        *size = MIN(*size, block->max_length - addr);
        if (block->gapped) {
            *size = MIN(*size, TARGET_PAGE_SIZE - (addr & ~TARGET_PAGE_MASK));
        }
        len = *size;
"""),
("""        cache->ptr = qemu_ram_ptr_length(mr->ram_block, cache->xlat, &l, true,
                                         is_write);
    } else {
""", """        if (mr->ram_block && mr->ram_block->gapped &&
            ((cache->xlat ^ (cache->xlat + l - 1)) & (hwaddr)TARGET_PAGE_MASK)) {
            /* Not in one piece: all accesses go the long way. */
            cache->ptr = NULL;
        } else {
            cache->ptr = qemu_ram_ptr_length(mr->ram_block, cache->xlat, &l,
                                             true, is_write);
        }
    } else {
"""),
("""    memory_region_ref(mr);
    *plen = flatview_extend_translation(fv, addr, len, mr, xlat,
                                        l, is_write, attrs);
    fuzz_dma_read_cb(addr, *plen, mr);
""", """    memory_region_ref(mr);
    if (mr->ram_block && mr->ram_block->gapped) {
        /* The next page is not behind this one, so do not look for its end. */
        *plen = l;
    } else {
        *plen = flatview_extend_translation(fv, addr, len, mr, xlat,
                                            l, is_write, attrs);
    }
    fuzz_dma_read_cb(addr, *plen, mr);
"""),
# --- from an address of the host
("""    ram_addr_t res = (uint8_t *)host - (uint8_t *)rb->host;
    assert((uintptr_t)host >= (uintptr_t)rb->host);
    assert(res < rb->max_length);
""", """    ram_addr_t res = 0;
    bool found = ramblock_offset(rb, host, &res);

    assert(found);
"""),
("""    if (block && block->host && host - block->host < block->max_length) {
        goto found;
""", """    if (block && block->host && ramblock_offset(block, host, offset)) {
        goto found;
"""),
("""        if (host - block->host < block->max_length) {
            goto found;
        }
    }

    return NULL;

found:
    *offset = (host - block->host);
""", """        if (ramblock_offset(block, host, offset)) {
            goto found;
        }
    }

    return NULL;

found:
"""),
("""    start1 = (uintptr_t)ramblock_ptr(block, start - block->offset);
    CPU_FOREACH(cpu) {
        tlb_reset_dirty(cpu, start, start1, length);
""", """    start1 = (uintptr_t)ramblock_ptr(block, start - block->offset);
    CPU_FOREACH(cpu) {
        tlb_reset_dirty(cpu, start, start1, block->gapped ? 2 * length : length);
"""),
("""int ram_block_discard_range(RAMBlock *rb, uint64_t start, size_t length)
{
    int ret = -1;
""", """int ram_block_discard_range(RAMBlock *rb, uint64_t start, size_t length)
{
    int ret = -1;

    if (rb->gapped) {
        return -ENOSYS;
    }
"""),
])
s = open(ROOT + "system/physmem.c").read()
a = '#include "exec/ram_addr.h"\n'
if s.count(a) != 1:
    sys.exit("gap.py: physmem.c: include")
if '#include "qemu/units.h"' not in s:
    s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n#include "qemu/units.h"\n', 1)
open(ROOT + "system/physmem.c", "w").write(s)

# The length in tlb_reset_dirty() is used for both.
s = open(ROOT + "accel/tcg/cputlb.c").read()
a = "void tlb_reset_dirty(CPUState *cpu, ram_addr_t start, ram_addr_t start1,\n                     ram_addr_t length)\n"
if s.count(a) != 1:
    sys.exit("gap.py: tlb_reset_dirty")
i = s.index(a)
j = s.index("size_t last = (start + length - 1) >> TARGET_PAGE_BITS;", i)
s = s[:j] + "bool gapped = start1 - ram_gapped_start < ram_gapped_size;\n    size_t last = (start + (gapped ? length / 2 : length) - 1) >> TARGET_PAGE_BITS;" + s[j + len("size_t last = (start + length - 1) >> TARGET_PAGE_BITS;"):]
for old, new in [
("""        addend = (uintptr_t)memory_region_get_ram_ptr(section->mr) + xlat;
""", """        addend = (uintptr_t)qemu_map_ram_ptr(section->mr->ram_block, xlat);
"""),
("""            *ram_addr = w->ram[i].ram_addr + (paddr - w->ram[i].start);
            return w->ram[i].host + (paddr - w->ram[i].start);
        }
    }
""", """            hwaddr ofs = paddr - w->ram[i].start;

            *ram_addr = w->ram[i].ram_addr + ofs;
            return w->ram[i].host +
                   (w->ram[i].gapped ? ram_gapped_offset(ofs) : ofs);
        }
    }
"""),
("""    w->ram[i].host = memory_region_get_ram_ptr(section->mr) +
                     section->offset_within_region;
""", """    w->ram[i].gapped = section->mr->ram_block->gapped;
    w->ram[i].host = qemu_map_ram_ptr(section->mr->ram_block,
                                      section->offset_within_region);
"""),
("""    *ram_addr = w->ram[i].ram_addr + (paddr - w->ram[i].start);
    return w->ram[i].host + (paddr - w->ram[i].start);
}
""", """    xlat = paddr - w->ram[i].start;
    *ram_addr = w->ram[i].ram_addr + xlat;
    return w->ram[i].host +
           (w->ram[i].gapped ? ram_gapped_offset(xlat) : xlat);
}
"""),
]:
    if s.count(old) != 1:
        sys.exit("gap.py: cputlb.c: expected 1 match, found %d for:\n%s" % (s.count(old), old))
    s = s.replace(old, new)
s += """
/*
 * Memory with gaps is for the shorter address checks of generated code, see
 * tcg_out_flat_check().  UWP_FLAT=0 in the environment switches both off.
 */
bool tcg_wants_gapped_ram(void)
{
#ifdef _WIN32
    /* getenv() does not see what the program has set after its start. */
    wchar_t v[8];

    return GetEnvironmentVariableW(L"UWP_FLAT", v, ARRAY_SIZE(v)) != 1 ||
           v[0] != L'0';
#else
    const char *v = getenv("UWP_FLAT");

    return !v || strcmp(v, "0");
#endif
}
"""
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("gap: accel/tcg/cputlb.c OK")
sub("include/hw/core/cpu.h", [("""        uint8_t *host;
        uint64_t ram_addr;
    } ram[4];
""", """        uint8_t *host;
        uint64_t ram_addr;
        bool gapped;
    } ram[4];
""")])

# --- accesses of devices to 2 to 8 bytes in two pages
s = open(ROOT + "system/memory_ldst.c.inc").read()
i = s.index("/* warning: addr must be aligned */")
s = s[:i] + """/* A value which is in two pages of RAM */
static inline bool glue(ram_bytes, SUFFIX)(ARG1_DECL, hwaddr addr,
                                           MemTxAttrs attrs, uint8_t *buf,
                                           int size, bool is_write)
{
    for (int i = 0; i < size; i++) {
        hwaddr l = 1, addr1;
        MemoryRegion *mr = TRANSLATE(addr + i, &addr1, &l, is_write, attrs);
        uint8_t *ptr;

        if (!memory_access_is_direct(mr, is_write, attrs)) {
            return false;
        }
        ptr = qemu_map_ram_ptr(mr->ram_block, addr1);
        if (is_write) {
            *ptr = buf[i];
            invalidate_and_set_dirty(mr, addr1, 1);
        } else {
            buf[i] = *ptr;
        }
    }
    return true;
}

""" + s[i:]
n = 0
for c, size in (("w", 2), ("l", 4), ("q", 8)):
    f = "address_space_ld%s_internal" % ("uw" if c == "w" else c)
    i = s.index(f)
    a = "    if (l < %d || !memory_access_is_direct(mr, false, attrs)) {\n" % size
    j = s.index(a, i)
    b = """    uint8_t bytes[8];

    if (unlikely(l < %d) && glue(ram_bytes, SUFFIX)(ARG1, addr, attrs, bytes, %d, false)) {
        val = endian == DEVICE_LITTLE_ENDIAN ? ld%s_le_p(bytes) :
              endian == DEVICE_BIG_ENDIAN ? ld%s_be_p(bytes) : ld%s_p(bytes);
        r = MEMTX_OK;
    } else if (l < %d || !memory_access_is_direct(mr, false, attrs)) {
""" % (size, size, *(["uw" if c == "w" else c] * 3), size)
    s = s[:j] + b + s[j + len(a):]
    f = "address_space_st%s_internal" % c
    i = s.index(f)
    a = "    if (l < %d || !memory_access_is_direct(mr, true, attrs)) {\n" % size
    j = s.index(a, i)
    b = """    uint8_t bytes[8];

    if (unlikely(l < %d)) {
        switch (endian) {
        case DEVICE_LITTLE_ENDIAN:
            st%s_le_p(bytes, val);
            break;
        case DEVICE_BIG_ENDIAN:
            st%s_be_p(bytes, val);
            break;
        default:
            st%s_p(bytes, val);
            break;
        }
    }
    if (unlikely(l < %d) && glue(ram_bytes, SUFFIX)(ARG1, addr, attrs, bytes, %d, true)) {
        r = MEMTX_OK;
    } else if (l < %d || !memory_access_is_direct(mr, true, attrs)) {
""" % (size, c, c, c, size, size, size)
    s = s[:j] + b + s[j + len(a):]
open(ROOT + "system/memory_ldst.c.inc", "w").write(s)
print("gap: system/memory_ldst.c.inc OK")

# --- save and load the state of the machine
sub("migration/ram.c", [
("""    uint8_t *p = pss->block->host + offset;
    QEMUFile *file = pss->pss_channel;
""", """    uint8_t *p = ramblock_ptr(pss->block, offset);
    QEMUFile *file = pss->pss_channel;
"""),
("""    p = block->host + offset;
    trace_ram_save_page(""", """    p = ramblock_ptr(block, offset);
    trace_ram_save_page("""),
("""    if (!offset_in_ramblock(block, offset)) {
        return NULL;
    }

    return block->host + offset;
""", """    if (!offset_in_ramblock(block, offset)) {
        return NULL;
    }

    return ramblock_ptr(block, offset);
"""),
])
sub("hw/i386/vapic.c", [("""    ram = memory_region_get_ram_ptr(section.mr);
    rom_size = ram[rom_paddr + 2] * ROM_BLOCK_SIZE;
""", """    ram = qemu_map_ram_ptr(section.mr->ram_block, rom_paddr + 2);
    rom_size = ram[0] * ROM_BLOCK_SIZE;
""")])

# --- a request can have more pieces now: one for each page
s = open(ROOT + "hw/virtio/virtio.c").read()
for old, new, cnt in [
("""    hwaddr addr[VIRTQUEUE_MAX_SIZE];
    struct iovec iov[VIRTQUEUE_MAX_SIZE];
""", """    hwaddr addr[VIRTQUEUE_MAX_PIECES];
    struct iovec iov[VIRTQUEUE_MAX_PIECES];
""", 2),
("""                                        VIRTQUEUE_MAX_SIZE - out_num, true,
""", """                                        VIRTQUEUE_MAX_PIECES - out_num, true,
""", 2),
("""                                        VIRTQUEUE_MAX_SIZE, false,
""", """                                        VIRTQUEUE_MAX_PIECES, false,
""", 2),
("""static bool virtqueue_map_desc(VirtIODevice *vdev, unsigned int *p_num_sg,
""", """/* A buffer in the memory of the guest has one piece for each page. */
#define VIRTQUEUE_MAX_PIECES (5 * VIRTQUEUE_MAX_SIZE)

static bool virtqueue_map_desc(VirtIODevice *vdev, unsigned int *p_num_sg,
""", 1),
]:
    if s.count(old) != cnt:
        sys.exit("gap.py: virtio.c: expected %d matches, found %d for:\n%s" % (cnt, s.count(old), old))
    s = s.replace(old, new)
open(ROOT + "hw/virtio/virtio.c", "w").write(s)
print("gap: hw/virtio/virtio.c OK")
