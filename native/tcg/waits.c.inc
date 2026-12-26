/*
 * waits.c.inc - what do the programs of Linux wait for?  For the log, when the user says that the desktop is frozen
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * The app sends Alt + SysRq + K to Linux then, which ends all programs.  Just before, the memory of the guest is read, and
 * nothing in it is changed: the list of all programs, and for each thread of a Windows program (Wine) the system call in
 * which it sleeps and the functions that have called it.  Where the fields are in the data of this kernel is written in the
 * kernel itself (BTF: the description of its types, in every kernel of the usual distributions).
 *
 * A Windows program has two stacks for a thread under Wine: the one of the program, and one for the Linux side of Wine.  The
 * second holds the place on the first where the program has called the system.  A value on a stack counts as "called from
 * there" if it points into code and there is a call instruction before it.
 */

#define WAITS_VMAS      6000
#define WAITS_MODULES   200
#define WAITS_THREADS   60          /* of one program */

typedef struct WaitsBtf {
    uint8_t *types;
    char *strs;
    uint32_t type_len, str_len, nr;
    uint32_t *at;                   /* where type number n starts */
} WaitsBtf;

typedef struct WaitsVma {
    uint64_t start, end, file, pgoff, flags;
} WaitsVma;

typedef struct WaitsModule {
    uint64_t base, size;
    char name[40];
    uint32_t nr_names, nr_funcs, *funcs, *names;
    uint16_t *ords;
} WaitsModule;

typedef struct Waits {
    CPUState *cs;
    int64_t end;                    /* stop at this time */
    /* the kernel */
    int tasks, pid, tgid, comm, stack, thread, mm, signal, state, node, head, files;
    int gsbase, fsindex, tls;
    int pgd, mt, mmap, ma_root, vm_start, vm_end, vm_file, vm_flags, vm_pgoff, vm_next;
    int f_path, p_dentry, d_name, q_name, fdt, fd;
    /* the program that is looked at */
    hwaddr top;
    WaitsVma *vma;
    int nr_vma;
    WaitsModule module[WAITS_MODULES];
    int nr_module;
} Waits;

/* ---- types of the kernel ---- */

static const uint32_t *waits_type(const WaitsBtf *b, uint32_t id)
{
    static const uint32_t none[3];

    return id && id <= b->nr ? (const uint32_t *)(b->types + b->at[id]) : none;
}

static const char *waits_str(const WaitsBtf *b, uint32_t at)
{
    return at < b->str_len ? b->strs + at : "";
}

static int waits_member(const WaitsBtf *b, uint32_t id, const char *name, int depth)
{
    const uint32_t *t = waits_type(b, id);
    uint32_t kind = t[1] >> 24 & 31;

    for (int i = 0; i < 8 && (kind == 8 || kind == 9 || kind == 10 || kind == 11 || kind == 18); i++) {
        t = waits_type(b, t[2]);
        kind = t[1] >> 24 & 31;
    }
    if (kind != 4 && kind != 5) {
        return -1;
    }
    for (uint32_t i = 0; i < (t[1] & 0xffff); i++) {
        const uint32_t *m = t + 3 + 3 * i;
        const char *s = waits_str(b, m[0]);
        int at = (t[1] >> 31 ? m[2] & 0xffffff : m[2]) / 8, r;

        if (*s) {
            if (!strcmp(s, name)) {
                return at;
            }
        } else if (depth < 8 && (r = waits_member(b, m[1], name, depth + 1)) >= 0) {
            return at + r;
        }
    }
    return -1;
}

static int waits_offset(const WaitsBtf *b, const char *type, const char *member)
{
    for (uint32_t id = 1; id <= b->nr; id++) {
        const uint32_t *t = waits_type(b, id);

        if ((t[1] >> 24 & 31) == 4 && (t[1] & 0xffff) && !strcmp(waits_str(b, t[0]), type)) {
            return waits_member(b, id, member, 0);
        }
    }
    return -1;
}

static bool waits_btf_index(WaitsBtf *b)
{
    uint32_t pos = 0, room = 0;

    while (pos + 12 <= b->type_len) {
        const uint32_t *t = (const uint32_t *)(b->types + pos);
        uint32_t n = t[1] & 0xffff, more;

        switch (t[1] >> 24 & 31) {
        case 1: case 14: case 17:                   more = 4; break;
        case 3:                                     more = 12; break;
        case 4: case 5: case 15: case 19:           more = 12 * n; break;
        case 6: case 13:                            more = 8 * n; break;
        case 2: case 7: case 8: case 9: case 10: case 11: case 12: case 16: case 18:    more = 0; break;
        default:                                    return b->nr > 1000;
        }
        if (++b->nr >= room) {
            room = MAX(room * 2, 65536);
            b->at = g_renew(uint32_t, b->at, room);
        }
        b->at[b->nr] = pos;
        pos += 12 + more;
    }
    return b->nr > 1000;
}

/* The description is behind the code of the kernel. */
static bool waits_btf_load(CPUState *cs, WaitsBtf *b)
{
    uint32_t *page = g_malloc(TARGET_PAGE_SIZE);
    vaddr at = cpu_env(cs)->lstar & ~(uint64_t)0x1fffff;
    unsigned missing = 0;
    bool ok = false;

    memset(b, 0, sizeof(*b));
    for (; at >> 31 == 0x1ffffffff && at < 0xffffffffc0000000ull && missing < 8192 && !ok; at += TARGET_PAGE_SIZE) {
        if (!cpu_task_read(cs, at, page, TARGET_PAGE_SIZE)) {
            missing++;
            continue;
        }
        missing = 0;
        for (int i = 0; i < TARGET_PAGE_SIZE / 4 && !ok; i++) {
            uint32_t h[6];          /* magic and version, length of the header, start and length of the types and the names */

            if (page[i] != 0x0001eb9f || !cpu_task_read(cs, at + i * 4, h, sizeof(h)) || h[1] < 24 || h[1] > 64 ||
                h[3] < MiB || h[3] > 64 * MiB || h[5] < 64 * KiB || h[5] > 32 * MiB || h[2] > 64 * MiB || h[4] > 128 * MiB) {
                continue;
            }
            b->type_len = h[3];
            b->str_len = h[5];
            b->types = g_malloc(h[3]);
            b->strs = g_malloc(h[5] + 1);
            b->strs[h[5]] = 0;
            ok = cpu_task_read(cs, at + i * 4 + h[1] + h[2], b->types, h[3]) &&
                 cpu_task_read(cs, at + i * 4 + h[1] + h[4], b->strs, h[5]) && waits_btf_index(b);
            if (!ok) {
                g_free(b->types);
                g_free(b->strs);
                g_free(b->at);
                memset(b, 0, sizeof(*b));
            }
        }
    }
    g_free(page);
    return ok;
}

/* ---- the memory of a program ---- */

static bool waits_phys(CPUState *cs, hwaddr phys, void *buf, size_t len)
{
    hwaddr xlat, l = len;
    MemoryRegion *mr = address_space_translate(cs->as, phys, &xlat, &l, false, MEMTXATTRS_UNSPECIFIED);

    if (!memory_region_is_ram(mr) || memory_region_is_ram_device(mr) || l < len) {
        return false;
    }
    memcpy(buf, qemu_map_ram_ptr(mr->ram_block, xlat), len);
    return true;
}

static bool waits_user(Waits *w, uint64_t addr, void *buf, size_t len)
{
    char *to = buf;

    while (len) {
        size_t part = MIN(len, 4096 - (addr & 4095));
        hwaddr t = w->top;
        int level = 3;
        uint64_t e = 0;

        if (addr >> 47 || !t) {
            return false;
        }
        for (; level >= 0; level--) {
            if (!waits_phys(w->cs, t + (addr >> (12 + 9 * level) & 511) * 8, &e, 8) || !(e & 1)) {
                return false;
            }
            t = e & 0x000ffffffffff000ull;
            if (level && (e & 0x80)) {
                t &= ~((1ull << (12 + 9 * level)) - 1);
                break;
            }
        }
        level = MAX(level, 0);
        if (!waits_phys(w->cs, t + (addr & ((1ull << (12 + 9 * level)) - 1)), to, part)) {
            return false;
        }
        to += part;
        addr += part;
        len -= part;
    }
    return true;
}

static uint64_t waits_kernel(Waits *w, uint64_t addr, int size)
{
    uint64_t v = 0;

    return cpu_task_pointer(addr & ~7ull) && cpu_task_read(w->cs, addr, &v, size) ? v : 0;
}

static void waits_add_vma(Waits *w, uint64_t vma)
{
    WaitsVma v;

    if (!cpu_task_pointer(vma) || w->nr_vma >= WAITS_VMAS) {
        return;
    }
    v.start = waits_kernel(w, vma + w->vm_start, 8);
    v.end = waits_kernel(w, vma + w->vm_end, 8);
    v.file = waits_kernel(w, vma + w->vm_file, 8);
    v.flags = waits_kernel(w, vma + w->vm_flags, 8);
    v.pgoff = waits_kernel(w, vma + w->vm_pgoff, 8);
    if (v.start < v.end && !(v.end >> 47)) {
        w->vma[w->nr_vma++] = v;
    }
}

/* The areas of a program are in a "maple tree". */
static void waits_tree(Waits *w, uint64_t entry, int depth)
{
    uint64_t n[32], at = entry & ~0xffull;
    int type = entry >> 3 & 15, first = type == 3 ? 10 : 16, slots = type == 3 ? 10 : 16;

    if (depth > 8 || !cpu_task_pointer(at) || type < 1 || type > 3 || !cpu_task_read(w->cs, at, n, sizeof(n))) {
        return;
    }
    for (int i = 0; i < slots; i++) {
        uint64_t s = n[first + i];

        if (s >> 47 != 0x1ffff) {
            continue;
        }
        if (type == 1) {
            waits_add_vma(w, s);
        } else {
            waits_tree(w, s, depth + 1);
        }
    }
}

static void waits_open(Waits *w, uint64_t mm)
{
    MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;
    uint64_t pgd = waits_kernel(w, mm + w->pgd, 8);
    hwaddr p = pgd ? x86_cpu_get_phys_page_attrs_debug(w->cs, pgd & TARGET_PAGE_MASK, &attrs) : -1;

    w->top = p == -1 ? 0 : p;
    w->nr_vma = 0;
    for (int i = 0; i < w->nr_module; i++) {
        g_free(w->module[i].funcs);
        g_free(w->module[i].names);
        g_free(w->module[i].ords);
    }
    memset(w->module, 0, sizeof(w->module));
    w->nr_module = 0;
    if (w->mt >= 0) {
        waits_tree(w, waits_kernel(w, mm + w->mt + w->ma_root, 8), 0);
    } else if (w->mmap >= 0) {
        for (uint64_t v = waits_kernel(w, mm + w->mmap, 8); v && w->nr_vma < WAITS_VMAS; v = waits_kernel(w, v + w->vm_next, 8)) {
            waits_add_vma(w, v);
        }
    }
}

static const WaitsVma *waits_vma(const Waits *w, uint64_t addr)
{
    for (int i = 0; i < w->nr_vma; i++) {
        if (addr >= w->vma[i].start && addr < w->vma[i].end) {
            return &w->vma[i];
        }
    }
    return NULL;
}

static void waits_clean(char *s)
{
    for (; *s; s++) {
        if (*s < 32 || *s > 126) {
            *s = '?';
        }
    }
}

/* The name of an open file, without its folder */
static bool waits_file(Waits *w, uint64_t file, char *name, int size)
{
    uint64_t dentry = file ? waits_kernel(w, file + w->f_path + w->p_dentry, 8) : 0;
    uint64_t s = dentry ? waits_kernel(w, dentry + w->d_name + w->q_name, 8) : 0;

    memset(name, 0, size);
    for (int i = 0; s && i < size - 1; i++) {
        if (!cpu_task_read(w->cs, s + i, name + i, 1)) {
            name[i] = 0;
        }
        if (!name[i]) {
            break;
        }
    }
    waits_clean(name);
    return *name;
}

/* ---- DLLs ---- */

static WaitsModule *waits_module(Waits *w, uint64_t addr)
{
    uint64_t base = addr & ~0xffffull;

    for (int i = 0; i < w->nr_module; i++) {
        if (addr - w->module[i].base < w->module[i].size) {
            return &w->module[i];
        }
    }
    for (int i = 0; i < 1600 && base; i++, base -= 0x10000) {
        uint16_t mz;
        uint32_t pe, h[64], dir[10];
        WaitsModule *m;

        if (!waits_user(w, base, &mz, 2)) {
            if (!waits_vma(w, base)) {
                return NULL;            /* nothing of the same DLL can be before a hole */
            }
            continue;
        }
        if (mz != 0x5a4d || !waits_user(w, base + 0x3c, &pe, 4) || pe > 4096 || !waits_user(w, base + pe, h, sizeof(h)) || h[0] != 0x4550) {
            continue;
        }
        if (addr - base >= h[20] || w->nr_module == WAITS_MODULES) {    /* SizeOfImage */
            return NULL;
        }
        m = &w->module[w->nr_module++];
        m->base = base;
        m->size = h[20];
        /* the table of its functions: name, number of functions and names, three lists */
        pe = (h[6] & 0xffff) == 0x20b ? h[34] : h[30];
        if (pe && pe < m->size && waits_user(w, base + pe, dir, sizeof(dir))) {
            waits_user(w, base + dir[3], m->name, sizeof(m->name) - 1);
            waits_clean(m->name);
            if (dir[5] < 20000 && dir[6] < 20000) {
                m->nr_funcs = dir[5];
                m->nr_names = dir[6];
                m->funcs = g_new0(uint32_t, m->nr_funcs + 1);
                m->names = g_new0(uint32_t, m->nr_names + 1);
                m->ords = g_new0(uint16_t, m->nr_names + 1);
                if (!waits_user(w, base + dir[7], m->funcs, 4 * m->nr_funcs) || !waits_user(w, base + dir[8], m->names, 4 * m->nr_names) ||
                    !waits_user(w, base + dir[9], m->ords, 2 * m->nr_names)) {
                    m->nr_names = 0;
                }
            }
        }
        return m;
    }
    return NULL;
}

/* "ntdll.dll!NtWaitForSingleObject+14", or the file and the place in it */
static void waits_place(Waits *w, uint64_t addr, char *s, int size, const char *exe)
{
    const WaitsVma *v = waits_vma(w, addr);
    WaitsModule *m = waits_module(w, addr);
    char file[40] = "";

    if (v && v->file) {
        waits_file(w, v->file, file, sizeof(file));
    }
    if (m) {
        uint32_t rva = addr - m->base, best = 0, name = 0;
        char fn[48] = "";

        for (uint32_t i = 0; i < m->nr_names; i++) {
            uint32_t f = m->ords[i] < m->nr_funcs ? m->funcs[m->ords[i]] : 0;

            if (f <= rva && f > best) {
                best = f;
                name = m->names[i];
            }
        }
        if (name && rva - best < 0x3000 && waits_user(w, m->base + name, fn, sizeof(fn) - 1) && *fn) {
            waits_clean(fn);
            snprintf(s, size, "%s!%s+%x", m->name, fn, rva - best);
        } else {
            snprintf(s, size, "%s+%x", *m->name ? m->name : *file ? file : exe, rva);
        }
    } else if (*file) {
        snprintf(s, size, "%s+%" PRIx64, file, addr - v->start + (v->pgoff << 12));
    } else {
        snprintf(s, size, "%" PRIx64, addr);
    }
}

/* Is there a call instruction just before this place? */
static bool waits_called(Waits *w, uint64_t addr)
{
    const WaitsVma *v = waits_vma(w, addr);
    uint8_t b[7];

    if (!v || !(v->flags & 4) || !waits_user(w, addr - 7, b, 7)) {
        return false;
    }
#define CALL_RM(at, mod, any_rm, rm)  (b[at] == 0xff && (b[(at) + 1] & 0xf8 & 0x38) == 0x10 && b[(at) + 1] >> 6 == (mod) && ((any_rm) || (b[(at) + 1] & 7) == (rm)))
    return b[2] == 0xe8 || CALL_RM(5, 3, true, 0) || CALL_RM(5, 0, true, 0) || CALL_RM(4, 1, true, 0) || CALL_RM(4, 0, false, 4) ||
           CALL_RM(3, 1, false, 4) || CALL_RM(1, 2, true, 0) || CALL_RM(1, 0, false, 5) || CALL_RM(0, 2, false, 4);
#undef CALL_RM
}

/* The callers of a function: values of a stack that point behind a call instruction */
static int waits_stack(Waits *w, uint64_t sp, uint64_t end, int word, int max, char *s, int size, const char *exe)
{
    int n = 0, pos = strlen(s);
    uint8_t buf[4096];

    for (sp &= ~(uint64_t)(word - 1); sp < end && n < max && pos < size - 100; sp += sizeof(buf)) {
        size_t len = MIN(sizeof(buf), end - sp);

        if (!waits_user(w, sp, buf, len)) {
            len = MIN(len, 4096 - (sp & 4095));
            if (!waits_user(w, sp, buf, len)) {
                break;
            }
        }
        for (size_t i = 0; i + word <= len && n < max && pos < size - 100; i += word) {
            uint64_t v = word == 8 ? ldq_le_p(buf + i) : ldl_le_p(buf + i);

            if (v > 0x10000 && !(v >> 47) && waits_called(w, v)) {
                char place[100];

                waits_place(w, v, place, sizeof(place), exe);
                pos += snprintf(s + pos, size - pos, "%s%s", n ? " < " : "", place);
                n++;
            }
        }
        if (len < sizeof(buf)) {
            break;
        }
    }
    return n;
}

/* ---- threads ---- */

static const char *waits_syscall(int nr, bool is32)
{
    static const struct { short nr64, nr32; const char *name; } table[] = {
        { 0, 3, "read" }, { 1, 4, "write" }, { 7, 168, "poll" }, { 16, 54, "ioctl" }, { 17, 180, "pread" }, { 20, 146, "writev" },
        { 23, 142, "select" }, { 34, 29, "pause" }, { 35, 162, "sleep" }, { 45, 371, "recv" }, { 46, 370, "sendmsg" }, { 47, 372, "recvmsg" },
        { 61, 114, "wait4" }, { 72, 221, "fcntl" }, { 128, 177, "sigwait" }, { 130, 179, "sigsuspend" }, { 202, 240, "futex" },
        { -1, 422, "futex" }, { 219, 0, "restart" }, { 230, 267, "sleep" }, { -1, 407, "sleep" }, { 232, 256, "epoll_wait" }, { 247, 284, "waitid" },
        { 270, 308, "select" }, { -1, 413, "select" }, { 271, 309, "poll" }, { -1, 414, "poll" }, { 281, 319, "epoll_wait" }, { 441, 441, "epoll_wait" },
        { 449, 449, "futex_waitv" }, { 455, 455, "futex" }, { 73, 143, "flock" }, { 74, 118, "fsync" }, { 285, 324, "fallocate" }, { 102, 102, "socketcall" } };

    for (int i = 0; i < ARRAY_SIZE(table); i++) {
        if (nr == (is32 ? table[i].nr32 : table[i].nr64)) {
            return table[i].name;
        }
    }
    return NULL;
}

/* What the registers of a program were when it called Linux */
static bool waits_regs(Waits *w, uint64_t task, uint64_t *r)
{
    uint64_t stack = waits_kernel(w, task + w->stack, 8);

    for (int pad = 0; stack && pad <= 32; pad += 16) {
        if (cpu_task_read(w->cs, stack + 16384 - pad - 168, r, 168) && (r[17] == 0x33 || r[17] == 0x23) && r[20] == 0x2b) {
            return true;
        }
    }
    return false;
}

/*
 * Where the Windows side of a thread was when it called the Linux side of Wine.  Wine keeps the registers at the upper end of
 * the stack of the Linux side ("struct syscall_frame"); for a 32-bit program in a 64-bit process they are in the block of
 * the thread.  0 if there is nothing like that: then the lowest value that points into the Windows stack is taken.
 */
static uint64_t waits_windows_sp(Waits *w, uint64_t from, uint64_t stop, uint64_t limit, uint64_t base, uint64_t teb64, int word, uint64_t *ip)
{
    uint64_t lowest = 0;
    uint8_t buf[4096 + 256];

    *ip = 0;
    if (teb64) {
        uint64_t area = 0;
        uint32_t t[0xc8 / 4];

        if (waits_user(w, teb64 + 0x1488, &area, 8) && area && !(area >> 32) && waits_user(w, area + 4, t, sizeof(t)) &&
            t[0xc4 / 4] >= limit && t[0xc4 / 4] < base) {
            *ip = t[0xb8 / 4];
            return t[0xc4 / 4];
        }
    }
    for (uint64_t at = from & ~7ull; at < stop && at < from + MiB; at += 4096) {
        size_t len = MIN(sizeof(buf), stop - at);

        if (!waits_user(w, at, buf, len)) {
            break;
        }
        for (size_t i = 0; i < 4096 && i + word <= len; i += word) {
            uint64_t x = word == 8 ? ldq_le_p(buf + i) : ldl_le_p(buf + i);

            if (x > limit && x < base && (!lowest || x < lowest)) {
                lowest = x;
            }
            if (word == 8 && i + 0x98 <= len && lduw_le_p(buf + i + 0x78) == 0x33 && lduw_le_p(buf + i + 0x90) == 0x2b) {
                x = ldq_le_p(buf + i + 0x88);
                *ip = ldq_le_p(buf + i + 0x70);
            } else if (word == 4 && i + 0x20 <= len && lduw_le_p(buf + i + 0x10) == 0x23 && lduw_le_p(buf + i + 0x12) == 0x2b) {
                x = ldl_le_p(buf + i + 0x0c);
                *ip = ldl_le_p(buf + i + 0x08);
            } else {
                continue;
            }
            if (x > limit && x < base && waits_vma(w, *ip) && waits_vma(w, *ip)->flags & 4) {
                return x;
            }
            *ip = 0;
        }
    }
    return lowest;
}

static void waits_thread(Waits *w, uint64_t task, const char *exe)
{
    char name[TASK_NAME + 1] = "", s[1500] = "", what[80] = "running", file[40] = "";
    uint64_t r[21] = { 0 }, base = 0, limit = 0, sp = 0, teb64 = 0;
    int state = waits_kernel(w, task + w->state, 4), word = 8, nr;
    const char *call;
    const WaitsVma *v;

    cpu_task_read(w->cs, task + w->comm, name, TASK_NAME);
    waits_clean(name);
    if (!waits_regs(w, task, r)) {
        fprintf(stderr, "waits:   %s: no registers\n", name);
        return;
    }
    word = r[17] == 0x23 ? 4 : 8;
    nr = r[15];
    call = waits_syscall(nr, word == 4);
    if (state) {
        int fd = word == 4 ? r[5] : r[14];

        if (call) {
            pstrcpy(what, sizeof(what), call);
        } else {
            snprintf(what, sizeof(what), "system call %d%s", nr, word == 4 ? " (32 bit)" : "");
        }
        if (call && (!strcmp(call, "read") || !strcmp(call, "ioctl") || !strcmp(call, "write") || !strcmp(call, "recvmsg") || !strcmp(call, "epoll_wait")) &&
            fd >= 0 && fd < 100000) {
            uint64_t files = waits_kernel(w, task + w->files, 8), fdt = files ? waits_kernel(w, files + w->fdt, 8) : 0;
            uint64_t list = fdt ? waits_kernel(w, fdt + w->fd, 8) : 0;

            waits_file(w, list ? waits_kernel(w, list + 8ull * fd, 8) : 0, file, sizeof(file));
            snprintf(what + strlen(what), sizeof(what) - strlen(what), "(%d%s%s)", fd, *file ? " " : "", file);
        }
    }
    /* The Linux side */
    v = waits_vma(w, r[19]);
    waits_stack(w, r[19], v ? MIN(v->end, r[19] + 32 * KiB) : r[19] + 8 * KiB, word, 5, s, 600, exe);
    /* The Windows side: its stack is written in the block of the thread (TEB). */
    if (word == 8) {
        uint64_t teb = waits_kernel(w, task + w->thread + w->gsbase, 8), t[7];
        uint32_t t32[8];

        if (teb && !(teb >> 47) && waits_user(w, teb, t, sizeof(t)) && t[6] == teb) {
            base = t[1];
            limit = t[2];
            if (waits_user(w, teb + 0x2000, t32, sizeof(t32)) && t32[6] == teb + 0x2000 && t32[1] > t32[2]) {
                /* a 32-bit program in a 64-bit process */
                base = t32[1];
                limit = t32[2];
                teb64 = teb;
                word = 4;
            }
        }
    } else {
        uint64_t sel = waits_kernel(w, task + w->thread + w->fsindex, 2) >> 3, d;
        uint32_t t32[8], teb;

        if (sel >= 12 && sel < 15 && (d = waits_kernel(w, task + w->thread + w->tls + 8 * (sel - 12), 8))) {
            teb = (d >> 16 & 0xffffff) | (d >> 32 & 0xff000000);
            if (waits_user(w, teb, t32, sizeof(t32)) && t32[6] == teb) {
                base = t32[1];
                limit = t32[2];
            }
        }
    }
    if (base > limit) {
        uint64_t ip;

        sp = r[19] >= limit && r[19] < base ? r[19] : waits_windows_sp(w, r[19], v ? v->end : r[19] + 64 * KiB, limit, base, teb64, word, &ip);
        if (sp) {
            pstrcat(s, sizeof(s), " | ");
            if (sp != r[19] && ip) {
                waits_place(w, ip, s + strlen(s), sizeof(s) - strlen(s), exe);
                pstrcat(s, sizeof(s), " < ");
            }
            waits_stack(w, sp, MIN(base, sp + 24 * KiB), word, 14, s, sizeof(s), exe);
        }
    }
    fprintf(stderr, "waits:   %d %s: %s: %s\n", (int)waits_kernel(w, task + w->pid, 4), name, what, s);
}

/* The Windows programs of which the user knows nothing */
static bool waits_known(const char *name)
{
    static const char *const known[] = { "services.exe", "winedevice.exe", "plugplay.exe", "svchost.exe", "rpcss.exe", "explorer.exe", "conhost.exe",
                                         "tabtip.exe", "start.exe", "wineboot.exe", "wineserver", "wineserver64", "wineserver32", "xalia.exe" };

    for (int i = 0; i < ARRAY_SIZE(known); i++) {
        if (!strncmp(name, known[i], 15)) {
            return true;
        }
    }
    return false;
}

static void waits_report(Waits *w)
{
    uint64_t start = 0, t;
    char name[TASK_NAME], line[900] = "";
    int n = 0, pos = 0;

    CPU_FOREACH(w->cs) {
        vaddr task;

        if (cpu_task_name(w->cs, &cpu_tasks[0], &task, name)) {
            start = task;
            break;
        }
    }
    if (!start) {
        return;
    }
    /* First the names of all programs */
    t = start;
    do {
        char s[60];
        bool user = waits_kernel(w, t + w->mm, 8);
        uint32_t state = waits_kernel(w, t + w->state, 4);

        if ((user || state == 2) && cpu_task_read(w->cs, t + w->comm, name, TASK_NAME) && *name) {
            uint64_t r[21] = { 0 };
            const char *call = user && state && waits_regs(w, t, r) ? waits_syscall(r[15], r[17] == 0x23) : NULL;

            name[TASK_NAME - 1] = 0;
            waits_clean(name);
            snprintf(s, sizeof(s), " %d %s %s;", (int)waits_kernel(w, t + w->tgid, 4), name,
                     !state ? "RUNNING" : state == 2 ? "WAITS FOR A DEVICE" : call ? call : "-");
            if (pos + strlen(s) > 800) {
                fprintf(stderr, "waits: programs:%s\n", line);
                pos = 0;
            }
            pos += snprintf(line + pos, sizeof(line) - pos, "%s", s);
        }
        t = waits_kernel(w, t + w->tasks, 8) - w->tasks;
    } while (cpu_task_pointer(t) && t != start && ++n < 3000 && get_clock() < w->end);
    fprintf(stderr, "waits: programs:%s\n", line);
    /* Then the threads of the Windows programs */
    w->vma = g_new(WaitsVma, WAITS_VMAS);
    n = 0;
    t = start;
    do {
        uint64_t mm = waits_kernel(w, t + w->mm, 8);
        bool wine = false;

        if (mm && cpu_task_read(w->cs, t + w->comm, name, TASK_NAME)) {
            name[TASK_NAME - 1] = 0;
            waits_clean(name);
            if (!waits_known(name)) {
                waits_open(w, mm);
                for (int i = 0; i < w->nr_vma && !wine; i++) {
                    char file[24];

                    wine = w->vma[i].file && waits_file(w, w->vma[i].file, file, sizeof(file)) &&
                           (!strcmp(file, "ntdll.so") || !strcmp(file, "ntdll.dll") || !strcmp(file, "ntdll.dll.so"));
                }
            }
            if (wine) {
                uint64_t head = waits_kernel(w, t + w->signal, 8) + w->head, at = waits_kernel(w, head, 8);

                fprintf(stderr, "waits: %s (%d), %d areas of memory:\n", name, (int)waits_kernel(w, t + w->tgid, 4), w->nr_vma);
                for (int i = 0; i < WAITS_THREADS && cpu_task_pointer(at) && at != head && get_clock() < w->end; i++) {
                    waits_thread(w, at - w->node, name);
                    at = waits_kernel(w, at, 8);
                }
            }
        }
        t = waits_kernel(w, t + w->tasks, 8) - w->tasks;
    } while (cpu_task_pointer(t) && t != start && ++n < 3000 && get_clock() < w->end);
    waits_open(w, 0);
    g_free(w->vma);
}

/* With the lock of all devices; takes about half a second */
static void waits_now(void)
{
    WaitsBtf b;
    Waits *w = g_new0(Waits, 1);
    int64_t t0 = get_clock();
    bool ok = false;

    rcu_read_lock();
    w->cs = first_cpu;
    if (!cpu_task_known || !waits_btf_load(first_cpu, &b)) {
        fprintf(stderr, "waits: not known for this system\n");
    } else {
        const struct { int *at; const char *type, *member; bool may; } f[] = {
            { &w->tasks, "task_struct", "tasks" }, { &w->pid, "task_struct", "pid" }, { &w->tgid, "task_struct", "tgid" },
            { &w->comm, "task_struct", "comm" }, { &w->stack, "task_struct", "stack" }, { &w->thread, "task_struct", "thread" },
            { &w->mm, "task_struct", "mm" }, { &w->signal, "task_struct", "signal" }, { &w->state, "task_struct", "__state" },
            { &w->node, "task_struct", "thread_node" }, { &w->files, "task_struct", "files" }, { &w->head, "signal_struct", "thread_head" },
            { &w->gsbase, "thread_struct", "gsbase" }, { &w->fsindex, "thread_struct", "fsindex" }, { &w->tls, "thread_struct", "tls_array" },
            { &w->pgd, "mm_struct", "pgd" }, { &w->mt, "mm_struct", "mm_mt", true }, { &w->mmap, "mm_struct", "mmap", true },
            { &w->ma_root, "maple_tree", "ma_root", true }, { &w->vm_start, "vm_area_struct", "vm_start" }, { &w->vm_end, "vm_area_struct", "vm_end" },
            { &w->vm_file, "vm_area_struct", "vm_file" }, { &w->vm_flags, "vm_area_struct", "vm_flags" }, { &w->vm_pgoff, "vm_area_struct", "vm_pgoff" },
            { &w->vm_next, "vm_area_struct", "vm_next", true }, { &w->f_path, "file", "f_path" }, { &w->p_dentry, "path", "dentry" },
            { &w->d_name, "dentry", "d_name" }, { &w->q_name, "qstr", "name" }, { &w->fdt, "files_struct", "fdt" }, { &w->fd, "fdtable", "fd" } };

        ok = true;
        for (int i = 0; i < ARRAY_SIZE(f); i++) {
            *f[i].at = waits_offset(&b, f[i].type, f[i].member);
            if (*f[i].at < 0 && !f[i].may) {
                fprintf(stderr, "waits: this kernel has no %s in %s\n", f[i].member, f[i].type);
                ok = false;
            }
        }
        if (ok && w->comm != cpu_tasks[0].name) {
            fprintf(stderr, "waits: the names are at %d, not at %d\n", (int)cpu_tasks[0].name, w->comm);
            ok = false;
        }
        w->end = get_clock() + 2 * NANOSECONDS_PER_SECOND;
        if (ok) {
            waits_report(w);
        }
        g_free(b.types);
        g_free(b.strs);
        g_free(b.at);
    }
    rcu_read_unlock();
    fprintf(stderr, "waits: %d ms\n", (int)((get_clock() - t0) / SCALE_MS));
    fflush(stderr);
    g_free(w);
}
