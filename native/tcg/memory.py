#!/usr/bin/env python3
"""memory.py <qemu-src> (after slim.py): one more line per minute in the log says what the engine needs memory for.

An app on the Xbox can have 5 GB for everything: the memory of Linux, the translated code, the graphics of Linux (textures of
the browser and of the desktop) and the tables of the engine.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, *want in pairs:
        n = s.count(old)
        if n != (want[0] if want else 1):
            sys.exit("memory.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("memory: %s OK" % path)


sub("include/hw/core/cpu.h", [("""void cpu_times_start(void);
""", """void cpu_times_start(void);

/* What the engine uses memory for, in bytes: see cpu_memory_line() */
enum {
    UWP_MEM_FLAT,           /* tables with an entry for each page of an address space */
    UWP_MEM_TLB,
    UWP_MEM_JUMPS,          /* jump caches */
    UWP_MEM_GRAPHICS,       /* textures and buffers of the guest, estimated */
    UWP_MEM_GRAPHICS_MAX,
    UWP_MEM_PIECES,         /* their number */
    UWP_MEM_NUM
};
extern int64_t uwp_mem[UWP_MEM_NUM];
#define UWP_MEM_ADD(what, bytes)  qatomic_add(&uwp_mem[UWP_MEM_##what], (int64_t)(bytes))
""")])

sub("system/cpus.c", [("""/* The Big QEMU Lock (BQL) */
""", """int64_t uwp_mem[UWP_MEM_NUM];

/* The Big QEMU Lock (BQL) */
""")])

sub("accel/tcg/flat.c.inc", [
    ("""    *t->total -= t->nb_chunks - kept;
""", """    *t->total -= t->nb_chunks - kept;
    UWP_MEM_ADD(FLAT, -(int64_t)(t->nb_chunks - kept) * FLAT_CHUNK);
"""),
    ("""        ++*t->total;
""", """        ++*t->total;
        UWP_MEM_ADD(FLAT, FLAT_CHUNK);
""")])

E = "(sizeof(CPUTLBEntry) + sizeof(CPUTLBEntryFull) + sizeof(CPUTLBCheck))"
sub("accel/tcg/cputlb.c", [
    ("""    memset(fast->table, -1, sizeof_tlb(fast));
    memset(desc->used, 0, sizeof(desc->used));
    return true;
""", """    memset(fast->table, -1, sizeof_tlb(fast));
    memset(desc->used, 0, sizeof(desc->used));
    UWP_MEM_ADD(TLB, n * %s);
    return true;
""" % E),
    ("""    g_free(old.table);
    g_free(old_full);
    g_free(old_check);
""", """    g_free(old.table);
    g_free(old_full);
    g_free(old_check);
    UWP_MEM_ADD(TLB, -(int64_t)(n * %s));
""" % E),
    ("""    g_free(old.table);
    g_free(full);
    g_free(check);
""", """    UWP_MEM_ADD(TLB, -(int64_t)(tlb_n_entries(&old) * %s));
    g_free(old.table);
    g_free(full);
    g_free(check);
""" % E)])

sub("accel/tcg/tb-jmp-cache.c", [
    ("""           VirtualAlloc((void *)(addr & -(uintptr_t)TB_LINK_PART), TB_LINK_PART, MEM_COMMIT, PAGE_READWRITE);
""", """           VirtualAlloc((void *)(addr & -(uintptr_t)TB_LINK_PART), TB_LINK_PART, MEM_COMMIT, PAGE_READWRITE) &&
           (UWP_MEM_ADD(JUMPS, TB_LINK_PART), true);
"""),
    ("""            jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
""", """            jc->link_page = qemu_anon_ram_alloc(size, NULL, false, false);
            UWP_MEM_ADD(JUMPS, size);
"""),
    ("""    jc->next_way = 0;
""", """    jc->next_way = 0;
    UWP_MEM_ADD(JUMPS, sizeof(*jc) + sizeof(jc->l1) / 2);
"""),
    ("""    if (t) {
        memset(t, 0, offsetof(TBJumpTable, e));
""", """    if (t) {
        UWP_MEM_ADD(JUMPS, tb_jc_table_size(groups));
        memset(t, 0, offsetof(TBJumpTable, e));
"""),
    ("""static void tb_jc_table_free(TBJumpTable *t)
{
""", """static void tb_jc_table_free(TBJumpTable *t)
{
    UWP_MEM_ADD(JUMPS, -(int64_t)tb_jc_table_size(t->mask + 1));
""")])

sub("hw/display/virtio-gpu-virgl.c", [
    ("""struct virtio_gpu_virgl_resource {
    struct virtio_gpu_simple_resource base;
""", """struct virtio_gpu_virgl_resource {
    struct virtio_gpu_simple_resource base;
    int64_t uwp_size;           /* see UWP_MEM_GRAPHICS */
"""),
    ("""static void virgl_cmd_create_resource_3d(VirtIOGPU *g,
                                         struct virtio_gpu_ctrl_command *cmd)
{
""", """/* About as much as this needs */
static int64_t virgl_resource_size(const struct virtio_gpu_resource_create_3d *c)
{
    int64_t n = (int64_t)c->width * MAX(c->height, 1) * MAX(c->depth, 1) * MAX(c->array_size, 1) *
                MAX(c->nr_samples, 1);

    if (c->target == 0) {
        return n;                       /* a buffer: bytes */
    }
    switch (c->format) {
    case 9: case 10: case 64: case 74: case 164: case 169: case 177: case 180: case 183:
        break;                          /* one byte: A8, L8, R8 ... */
    case 5: case 6: case 7: case 16: case 48: case 53: case 65: case 91: case 92:
        n *= 2;                         /* two: 5551, 4444, 565, Z16, R16, R8G8 */
        break;
    case 31: case 94: case 34:
        n *= 16;                        /* R32G32B32A32 */
        break;
    default:
        n *= 4;
        break;
    }
    return c->last_level ? n * 4 / 3 : n;
}

static void virgl_cmd_create_resource_3d(VirtIOGPU *g,
                                         struct virtio_gpu_ctrl_command *cmd)
{
"""),
    ("""    res->base.width = c3d.width;
    res->base.height = c3d.height;
    res->base.format = c3d.format;
    res->base.resource_id = c3d.resource_id;
""", """    res->base.width = c3d.width;
    res->base.height = c3d.height;
    res->base.format = c3d.format;
    res->base.resource_id = c3d.resource_id;
    res->uwp_size = virgl_resource_size(&c3d);
    uwp_mem[UWP_MEM_GRAPHICS] += res->uwp_size;
    uwp_mem[UWP_MEM_GRAPHICS_MAX] = MAX(uwp_mem[UWP_MEM_GRAPHICS_MAX], uwp_mem[UWP_MEM_GRAPHICS]);
    uwp_mem[UWP_MEM_PIECES]++;
"""),
    ("""    virgl_renderer_resource_unref(unref.resource_id);

    virtio_gpu_reslist_remove(g, &res->base);
""", """    virgl_renderer_resource_unref(unref.resource_id);
    uwp_mem[UWP_MEM_GRAPHICS] -= res->uwp_size;
    uwp_mem[UWP_MEM_PIECES] -= res->uwp_size != 0;

    virtio_gpu_reslist_remove(g, &res->base);
""")])

p = "target/i386/tcg/system/excp_helper.c"
sub(p, [
    ("""static void *cpu_times_thread(void *opaque)
{
""", """#ifdef _WIN32
/* The memory that this program has from Windows: how much there is of each size.  UWP_AREAS=0 switches it off. */
static void cpu_memory_areas(void)
{
    enum { SIZES = 256, SHOW = 12 };
    static struct { size_t size, sum; unsigned n; } c[SIZES];
    static int on = -1;
    MEMORY_BASIC_INFORMATION m;
    char *p = NULL, s[640];
    void *base = NULL;
    size_t sum = 0, all = 0, mapped = 0, other = 0;
    unsigned areas = 0;
    int nb = 0, pos = 0;

    if (on < 0) {
        const char *e = getenv("UWP_AREAS");
        on = !(e && *e == '0');
    }
    if (!on) {
        return;
    }
    for (bool more = true; more;) {
        more = VirtualQuery(p, &m, sizeof(m)) == sizeof(m);
        if (!more || m.State == MEM_FREE || m.AllocationBase != base) {
            /* The end of an area */
            if (sum) {
                /* Sizes that are nearly the same count as one. */
                size_t step = MAX(65536, pow2floor(sum) / 16);
                int i = 0;

                sum = QEMU_ALIGN_UP(sum, step);
                while (i < nb && c[i].size != sum) {
                    i++;
                }
                if (i < SIZES) {
                    nb = MAX(nb, i + 1);
                    c[i].size = sum;
                    c[i].sum += sum;
                    c[i].n++;
                } else {
                    other += sum;
                }
                areas++;
            }
            sum = 0;
            base = more && m.State != MEM_FREE ? m.AllocationBase : NULL;
        }
        if (more) {
            if (m.State == MEM_COMMIT && m.Type == MEM_PRIVATE) {
                sum += m.RegionSize;
                all += m.RegionSize;
            } else if (m.State == MEM_COMMIT && m.Type == MEM_MAPPED) {
                mapped += m.RegionSize;
            }
            p = (char *)m.BaseAddress + m.RegionSize;
        }
    }
    for (int k = 0; k < SHOW; k++) {
        int best = 0;

        for (int i = 1; i < nb; i++) {
            best = c[i].sum > c[best].sum ? i : best;
        }
        if (!nb || !c[best].sum) {
            break;
        }
        pos += snprintf(s + pos, sizeof(s) - pos, "%s %u x %.2f", k ? "," : "", c[best].n, c[best].size / 1048576.0);
        c[best].sum = 0;
    }
    for (int i = 0; i < nb; i++) {
        other += c[i].sum;
    }
    memset(c, 0, sizeof(c));
    fprintf(stderr, "memory: %u areas with %d MB (%d MB more is mapped):%s MB, others %d MB\\n",
            areas, (int)(all >> 20), (int)(mapped >> 20), pos ? s : "", (int)(other >> 20));
}
#endif

static void cpu_memory_line(void)
{
#define MB(x) (int)((qatomic_read(&uwp_mem[UWP_MEM_##x]) + 524288) >> 20)
    char all[48] = "";
#ifdef _WIN32
    static BOOL (WINAPI *info)(HANDLE, PROCESS_MEMORY_COUNTERS *, DWORD);
    static bool known;
    PROCESS_MEMORY_COUNTERS_EX c = { .cb = sizeof(c) };

    if (!known) {
        HMODULE k = GetModuleHandleW(L"kernelbase.dll");

        known = true;
        info = k ? (void *)GetProcAddress(k, "K32GetProcessMemoryInfo") : NULL;
    }
    if (info && info(GetCurrentProcess(), (PROCESS_MEMORY_COUNTERS *)&c, sizeof(c))) {
        snprintf(all, sizeof(all), "%d MB in all: ", (int)(c.PrivateUsage >> 20));
    }
    cpu_memory_areas();
#endif
    fprintf(stderr, "memory: %sgraphics of Linux %d MB in %d pieces (most %d MB), tables %d + %d MB, jumps %d MB\\n",
            all, MB(GRAPHICS), (int)uwp_mem[UWP_MEM_PIECES], MB(GRAPHICS_MAX), MB(FLAT), MB(TLB), MB(JUMPS));
    fflush(stderr);
#undef MB
}

static void *cpu_times_thread(void *opaque)
{
"""),
    ("""                cpu_programs_line();
""", """                cpu_programs_line();
                cpu_memory_line();
"""),
    ("""    cpu_programs_line();
    rcu_unregister_thread();
""", """    cpu_programs_line();
    cpu_memory_line();
    rcu_unregister_thread();
""")])
s = open(ROOT + p).read()
s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n#ifdef _WIN32\n#include <psapi.h>\n#endif\n', 1)
open(ROOT + p, "w").write(s)
