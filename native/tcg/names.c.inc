/*
 * names.c.inc - which programs of Linux use the virtual CPUs: for the log
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * The thread that measures the time looks at the memory of the guest for this;
 * the virtual CPUs do nothing for it.  Linux has a pointer to the running
 * thread (struct task_struct) in the memory of each CPU, near its GS base, and
 * the name of the thread is in this struct.  The two offsets differ from kernel
 * to kernel.  They are found with the thread that runs when there is nothing to
 * do, which is called "swapper/" and the number of the CPU: each pointer behind
 * the GS base with this name somewhere behind it is a candidate.  Then the
 * candidates are asked for names while programs run, and the one with the most
 * names wins.  Since Linux 6.15 the GS base is not the start of the memory of
 * the CPU any more, but its distance from where the variables are linked.  The
 * first instructions of the system call tell where to look: they read the stack
 * from a variable next to the pointer.  With another guest nothing is found,
 * and nothing is written.
 */

#include "qemu/units.h"
#include "qemu/cutils.h"

#define TASK_AREA       (512 * KiB)     /* of the memory of a CPU */
#define TASK_SIZE_MAX   (16 * KiB)
#define TASK_NAME       16
#define TASK_FOUND      64
#define TASK_NAMES      1000
#define TASK_LOOKS      20000
#define TASK_SEARCHES   60

typedef struct CPUTask {
    vaddr slot;                         /* the offsets */
    uint32_t name;
    vaddr idle;                         /* the pointer when there was nothing to do */
    int good, bad;
    char last[TASK_NAME];
} CPUTask;

static CPUTask cpu_tasks[TASK_FOUND];
static int cpu_nb_tasks;
static bool cpu_task_known;
static int cpu_task_looks, cpu_task_searches;
static struct {
    char name[TASK_NAME];
    unsigned n;
} cpu_task_names[TASK_NAMES];

/* Read the memory of the guest at a virtual address of its kernel, only RAM.  Called with the RCU lock. */
static bool cpu_task_read(CPUState *cs, vaddr addr, void *buf, size_t len)
{
    char *to = buf;

    while (len) {
        size_t part = MIN(len, -(addr | TARGET_PAGE_MASK));
        MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;
        hwaddr phys = x86_cpu_get_phys_page_attrs_debug(cs, addr & TARGET_PAGE_MASK, &attrs), xlat, l = part;
        MemoryRegion *mr;

        if (phys == -1) {
            return false;
        }
        mr = address_space_translate(cs->as, phys + (addr & ~TARGET_PAGE_MASK), &xlat, &l, false,
                                     MEMTXATTRS_UNSPECIFIED);
        if (!memory_region_is_ram(mr) || memory_region_is_ram_device(mr) || l < part) {
            return false;
        }
        memcpy(to, qemu_map_ram_ptr(mr->ram_block, xlat), part);
        to += part;
        addr += part;
        len -= part;
    }
    return true;
}

/* The first place with this name (at a multiple of 4), or 0 */
static uint32_t cpu_task_find(const char *task, const char *name)
{
    for (uint32_t i = 4; i < TASK_SIZE_MAX - TASK_NAME; i += 4) {
        if (task[i] == name[0] && !strcmp(task + i, name)) {
            return i;
        }
    }
    return 0;
}

static inline bool cpu_task_pointer(uint64_t v)
{
    return v >> 47 == 0x1ffff && v < -(uint64_t)TASK_SIZE_MAX && !(v & 7);
}

/* The start of the memory of this CPU of the guest, or 0 */
static vaddr cpu_task_area(CPUState *cs)
{
    CPUX86State *env = cpu_env(cs);
    vaddr now = env->segs[R_GS].base, other = env->kernelgsbase;

    return !(env->efer & MSR_EFER_LMA) ? 0 : cpu_task_pointer(now) ? now : cpu_task_pointer(other) ? other : 0;
}

/* Where the entry of the system call finds its stack, from the GS base: "mov %gs:x,%rsp" */
static vaddr cpu_task_hint(CPUState *cs)
{
    vaddr at = cpu_env(cs)->lstar;
    uint8_t c[96];
    int32_t d;

    if (!at || !cpu_task_read(cs, at, c, sizeof(c))) {
        return 0;
    }
    for (int i = 0; i < sizeof(c) - 9; i++) {
        if (c[i] == 0x65 && c[i + 1] == 0x48 && c[i + 2] == 0x8b && c[i + 3] == 0x25) {
            memcpy(&d, c + i + 4, 4);
            return at + i + 8 + d;
        }
        if (c[i] == 0x65 && c[i + 1] == 0x48 && c[i + 2] == 0x8b && c[i + 3] == 0x24 && c[i + 4] == 0x25) {
            memcpy(&d, c + i + 5, 4);
            return d;
        }
    }
    return 0;
}

/* This CPU has nothing to do: look for the offsets, sometimes.  Called with the RCU lock. */
static void cpu_task_search(CPUState *cs, int64_t now)
{
    static int64_t next;

    vaddr area = cpu_task_area(cs), hint, *seen;
    char want[TASK_NAME], *task;
    uint64_t *page;

    if (cpu_nb_tasks || cpu_task_searches >= TASK_SEARCHES || now < next || !area) {
        return;
    }
    next = now + NANOSECONDS_PER_SECOND;
    cpu_task_searches++;
    snprintf(want, sizeof(want), "swapper/%d", cs->cpu_index);
    page = g_malloc(TARGET_PAGE_SIZE);
    task = g_malloc(TASK_SIZE_MAX);
    seen = g_new0(vaddr, 4096);
    hint = (cpu_task_hint(cs) & TARGET_PAGE_MASK) - TARGET_PAGE_SIZE;
    for (uint32_t k = 0; k < TASK_AREA / TARGET_PAGE_SIZE && cpu_nb_tasks < TASK_FOUND; k++) {
        /* The pages next to the hint first, then all from the start */
        vaddr ofs = k < 3 ? hint + k * TARGET_PAGE_SIZE : (k - 3) * TARGET_PAGE_SIZE;

        if (!cpu_task_read(cs, area + ofs, page, TARGET_PAGE_SIZE)) {
            if (k < 3) {
                continue;
            }
            break;
        }
        for (int i = 0; i < TARGET_PAGE_SIZE / 8 && cpu_nb_tasks < TASK_FOUND; i++) {
            vaddr v = page[i];
            uint32_t name = 0, h = v * 0x9e3779b97f4a7c15ull >> 52;

            if (!cpu_task_pointer(v) || v - area < TASK_AREA || v - area - hint < TASK_AREA) {
                continue;
            }
            /* The same pointer is there many times. */
            for (int k = 0; k < cpu_nb_tasks && !name; k++) {
                name = cpu_tasks[k].idle == v ? cpu_tasks[k].name : 0;
            }
            if (!name) {
                if (seen[h] == v) {
                    continue;
                }
                seen[h] = v;
                if (!cpu_task_read(cs, v, task, TASK_SIZE_MAX) || !(name = cpu_task_find(task, want))) {
                    continue;
                }
            }
            cpu_tasks[cpu_nb_tasks++] = (CPUTask) { .slot = ofs + i * 8, .name = name, .idle = v };
        }
    }
    g_free(page);
    g_free(task);
    g_free(seen);
}

static bool cpu_task_name(CPUState *cs, const CPUTask *t, vaddr *task, char *name)
{
    vaddr area = cpu_task_area(cs);
    int n = 0;

    if (!area || !cpu_task_read(cs, area + t->slot, task, 8) || !cpu_task_pointer(*task) ||
        !cpu_task_read(cs, *task + t->name, name, TASK_NAME)) {
        return false;
    }
    while (n < TASK_NAME && name[n] >= 32 && name[n] < 127) {
        n++;
    }
    return n && n < TASK_NAME && !name[n];
}

/* This CPU is busy: with what?  Called with the RCU lock. */
static void cpu_task_look(CPUState *cs)
{
    char name[TASK_NAME];
    vaddr task;

    if (!cpu_nb_tasks) {
        return;
    }
    if (!cpu_task_known) {
        int best = 0;

        for (int i = 0; i < cpu_nb_tasks; i++) {
            CPUTask *t = &cpu_tasks[i];

            if (!cpu_task_name(cs, t, &task, name)) {
                t->bad++;
            } else if (strncmp(name, "swapper/", 8) && strcmp(name, t->last)) {
                /* Another name than the last time */
                t->good++;
                memcpy(t->last, name, sizeof(name));
            }
            best = t->good - 4 * t->bad > cpu_tasks[best].good - 4 * cpu_tasks[best].bad ? i : best;
        }
        if (cpu_tasks[best].good >= 8 && cpu_tasks[best].bad * 8 < cpu_tasks[best].good) {
            cpu_tasks[0] = cpu_tasks[best];
            cpu_nb_tasks = 1;
            cpu_task_known = true;
        } else if (++cpu_task_looks > TASK_LOOKS) {
            cpu_nb_tasks = cpu_task_looks = 0;      /* start again */
        }
        return;
    }
    if (cpu_task_name(cs, &cpu_tasks[0], &task, name)) {
        int i = 0;

        while (i < TASK_NAMES - 1 && cpu_task_names[i].n && strcmp(cpu_task_names[i].name, name)) {
            i++;
        }
        if (!cpu_task_names[i].n || i == TASK_NAMES - 1) {
            pstrcpy(cpu_task_names[i].name, TASK_NAME, i == TASK_NAMES - 1 ? "others" : name);
        }
        cpu_task_names[i].n++;
    }
}

/* @steps: how often the CPUs were looked at.  100 % is one CPU that is always busy. */
static void cpu_task_line(const char *what, unsigned steps)
{
    char s[700];
    int pos = 0;

    for (int k = 0; k < 16 && steps && pos < 640; k++) {
        int best = 0;
        unsigned part;

        for (int i = 1; i < TASK_NAMES; i++) {
            best = cpu_task_names[i].n > cpu_task_names[best].n ? i : best;
        }
        part = (1000ull * cpu_task_names[best].n + steps / 2) / steps;
        if (part < 5) {
            break;
        }
        pos += snprintf(s + pos, sizeof(s) - pos, "%s %s %u.%u%%", k ? "," : "", cpu_task_names[best].name,
                        part / 10, part % 10);
        cpu_task_names[best].n = 0;
    }
    if (pos) {
        fprintf(stderr, "time, %s (100%% is one CPU):%s\n", what, s);
        fflush(stderr);
    }
    memset(cpu_task_names, 0, sizeof(cpu_task_names));
}
