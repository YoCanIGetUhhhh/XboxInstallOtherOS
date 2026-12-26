#!/usr/bin/env python3
"""times.py <qemu-src>: one line per minute in the log says what the virtual CPUs spend their time on.

A thread looks 250 times per second what each virtual CPU is doing, so it costs nothing.  The line shows whether programs,
Linux itself, new code or something else is the limit on the Xbox.  Two more lines say what the main thread works on, and
who had the lock of all devices when a virtual CPU had to wait for it (a virtual CPU: the place in the source; timers: the
address of their function in the engine).  UWP_TIMES=0 switches it off.
"""
import re
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new, *want in pairs:
        n = s.count(old)
        if n != (want[0] if want else 1):
            sys.exit("times.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("times: %s OK" % path)


sub("include/hw/core/cpu.h", [("""    /* TODO Move common fields from CPUArchState here. */
    int cpu_index;
""", """    /* What this CPU is doing (CPU_TIME_*), and how many blocks it has translated: see cpu_times_thread() */
    uint8_t time_in;
    uint32_t time_blocks;

    /* TODO Move common fields from CPUArchState here. */
    int cpu_index;
"""), ("""/* Validate placement of CPUNegativeOffsetState. */
""", """enum {
    CPU_TIME_OTHER,         /* the main loop of the CPU */
    CPU_TIME_GUEST,         /* generated code: programs */
    CPU_TIME_KERNEL,        /* generated code: the kernel of the guest */
    CPU_TIME_TRANSLATE,
    CPU_TIME_PAGES,         /* page tables of the guest */
    CPU_TIME_DEVICE,
    CPU_TIME_LOCK,          /* waits for the lock of all devices */
    CPU_TIME_IDLE,
    CPU_TIME_NUM
};

typedef struct CPUTimeGuard {
    uint8_t *in, old;
} CPUTimeGuard;

static inline void cpu_time_end(CPUTimeGuard *g)
{
    *g->in = g->old;
}

/* Until the end of this block of the program, @cpu does @what. */
#define CPU_TIME_GUARD(cpu, what)                                               \\
    __attribute__((cleanup(cpu_time_end), unused)) CPUTimeGuard time_guard =    \\
        { &(cpu)->time_in, (cpu)->time_in };                                    \\
    (cpu)->time_in = (what)

void cpu_times_start(void);

/* Validate placement of CPUNegativeOffsetState. */
""")])

sub("accel/tcg/cpu-exec.c", [("""    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
""", """    cpu->time_in = CPU_TIME_GUEST;
    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
    cpu->time_in = CPU_TIME_OTHER;
"""), ("""        cpu_exec_longjmp_cleanup(cpu);
    }

    return cpu_exec_loop(cpu, sc);
""", """        cpu->time_in = CPU_TIME_OTHER;
        cpu_exec_longjmp_cleanup(cpu);
    }

    return cpu_exec_loop(cpu, sc);
""")])
s = open(ROOT + "accel/tcg/cpu-exec.c").read()
i = s.index("cpu_exec_loop(CPUState *cpu")
a = "                tb = tb_gen_code(cpu, pc, cs_base, flags, cflags);\n"
if s.count(a) != 1 or s.index(a) < i:
    sys.exit("times.py: tb_gen_code() in cpu_exec_loop() not found")
s = s.replace(a, "                cpu->time_in = CPU_TIME_TRANSLATE;\n" + a +
              "                cpu->time_in = CPU_TIME_OTHER;\n                cpu->time_blocks++;\n")
open(ROOT + "accel/tcg/cpu-exec.c", "w").write(s)

sub("accel/tcg/cputlb.c", [("    BQL_LOCK_GUARD();\n", "    CPU_TIME_GUARD(cpu, CPU_TIME_DEVICE);\n    BQL_LOCK_GUARD();\n", 4)])

sub("accel/tcg/tcg-accel-ops-mttcg.c", [("""    tcg_cpu_init_cflags(cpu, current_machine->smp.max_cpus > 1);
""", """    tcg_cpu_init_cflags(cpu, current_machine->smp.max_cpus > 1);
    cpu_times_start();
""")])

sub("system/cpus.c", [("""    g_assert(!bql_locked());
    bql_lock_fn(&bql, file, line);
    set_bql_locked(true);
""", """    g_assert(!bql_locked());
    if (current_cpu) {
        CPU_TIME_GUARD(current_cpu, CPU_TIME_LOCK);
        bql_lock_fn(&bql, file, line);
    } else {
        bql_lock_fn(&bql, file, line);
    }
    uwp_bql_line = current_cpu ? line : uwp_thread_kind;
    uwp_bql_file = file;
    set_bql_locked(true);
"""), ("""    set_bql_locked(false);
    qemu_mutex_unlock(&bql);
""", """    set_bql_locked(false);
    uwp_bql_file = NULL;
    qemu_mutex_unlock(&bql);
"""), ("""void bql_lock_impl(const char *file, int line)
""", """/* Who has the lock of all devices: the place where it was taken, line 0 for the main thread, -1 for the thread of the
   graphics card.  See cpu_times_thread() */
const char *volatile uwp_bql_file;
volatile int uwp_bql_line;
__thread int uwp_thread_kind;

void bql_lock_impl(const char *file, int line)
"""), ("""    qemu_cond_wait(cond, &bql);
""", """    uwp_bql_file = NULL;
    qemu_cond_wait(cond, &bql);
    uwp_bql_line = current_cpu ? 1 : uwp_thread_kind;
    uwp_bql_file = "wake-up";
"""), ("""    qemu_cond_timedwait(cond, &bql, ms);
""", """    uwp_bql_file = NULL;
    qemu_cond_timedwait(cond, &bql, ms);
    uwp_bql_line = current_cpu ? 1 : uwp_thread_kind;
    uwp_bql_file = "wake-up";
"""), ("""    static __thread int64_t limit = IDLE_POLL_MIN;
    int64_t start = 0;
    bool slept = false;

""", """    static __thread int64_t limit = IDLE_POLL_MIN;
    int64_t start = 0;
    bool slept = false;
    CPU_TIME_GUARD(cpu, cpu_thread_is_idle(cpu) ? CPU_TIME_IDLE : cpu->time_in);

""")])

# Does the main thread wait, or does it have work?
s = open(ROOT + "util/main-loop.c").read()
s, n = re.subn(r'\n    ((?:g_poll_)?ret = qemu_poll_ns\([^;]*;)\n',
               r'\n    uwp_main_busy = 0;\n    \1\n    uwp_main_in = "lock";\n    uwp_main_busy = 1;\n', s)
if n != 2:
    sys.exit("times.py: the waits of the main loop: found %d" % n)
s, n = re.subn(r'(uwp_main_busy = 1;\n+    replay_mutex_lock\(\);\n+    bql_lock\(\);\n)', r'\1    uwp_main_in = "loop";\n', s)
if n != 2:
    sys.exit("times.py: the lock of the main loop: found %d" % n)
# Windows: the parts of the main loop, see native/patch_qemu_mainloop.py
i = s.rindex("static int os_host_main_loop_wait(int64_t timeout)\n")
for a, b in (("    g_main_context_prepare(context, &max_priority);\n", "    uwp_main_in = \"prepare\";\n%s"),
             ("        select_ret = select(nfds + 1, &rfds, &wfds, &xfds, &tv0);\n", "        uwp_main_in = \"sockets\";\n%s"),
             ("    if (g_main_context_check(context, max_priority, poll_fds, n_poll_fds)) {\n", "    uwp_main_in = \"events\";\n%s"),
             ("        g_main_context_dispatch(context);\n    }\n", "%s    uwp_main_in = \"loop\";\n")):
    if s.count(a, i) != 1:
        sys.exit("times.py: the main loop of Windows: found %d matches for:\n%s" % (s.count(a, i), a))
    j = s.index(a, i)
    s = s[:j] + b % a + s[j + len(a):]
a = "static int os_host_main_loop_wait(int64_t timeout)\n"
i = s.index('#include "qemu/main-loop.h"\n') + len('#include "qemu/main-loop.h"\n')
s = s[:i] + ("\n/* What the main thread does: see cpu_times_thread() */\nvolatile int uwp_main_busy;\n"
             "const char *volatile uwp_main_in = \"start\";\nconst void *volatile uwp_main_fn;\n") + s[i:]
open(ROOT + "util/main-loop.c", "w").write(s)
print("times: util/main-loop.c OK")

sub("util/async.c", [("""    bh->cb(bh->opaque);

    if (reentrancy_guard) {
""", """    if (bql_locked()) {
        const char *was = uwp_main_in;

        uwp_main_fn = NULL;
        uwp_main_in = bh->name;
        bh->cb(bh->opaque);
        uwp_main_fn = NULL;
        uwp_main_in = was;
    } else {
        bh->cb(bh->opaque);
    }

    if (reentrancy_guard) {
"""), ("""void aio_bh_call(QEMUBH *bh)
""", """extern const char *volatile uwp_main_in;
extern const void *volatile uwp_main_fn;

void aio_bh_call(QEMUBH *bh)
""")])
s = open(ROOT + "util/async.c").read()
if '#include "qemu/main-loop.h"\n' not in s:
    s = s.replace('#include "block/aio.h"\n', '#include "block/aio.h"\n#include "qemu/main-loop.h"\n', 1)
    open(ROOT + "util/async.c", "w").write(s)
sub("util/qemu-timer.c", [("""        cb(opaque);
        qemu_mutex_lock(&timer_list->active_timers_lock);
""", """        if (bql_locked()) {
            const char *was = uwp_main_in;

            uwp_main_fn = cb;
            uwp_main_in = "timer";
            cb(opaque);
            uwp_main_fn = NULL;
            uwp_main_in = was;
        } else {
            cb(opaque);
        }
        qemu_mutex_lock(&timer_list->active_timers_lock);
"""), ("""bool timerlist_run_timers(QEMUTimerList *timer_list)
""", """extern const char *volatile uwp_main_in;
extern const void *volatile uwp_main_fn;

bool timerlist_run_timers(QEMUTimerList *timer_list)
""")])

# The network of the guest
sub("net/slirp.c", [("""    MainLoopPoll *poll = data;
    SlirpState *s = container_of(notifier, SlirpState, poll_notifier);

    switch (poll->state) {
    case MAIN_LOOP_POLL_FILL:
""", """    MainLoopPoll *poll = data;
    SlirpState *s = container_of(notifier, SlirpState, poll_notifier);
    const char *was = uwp_main_in;

    uwp_main_in = "network";
    switch (poll->state) {
    case MAIN_LOOP_POLL_FILL:
        uwp_main_in = "network list";
"""), ("""                           net_slirp_get_revents, poll->pollfds);
        break;
    default:
        g_assert_not_reached();
    }
""", """                           net_slirp_get_revents, poll->pollfds);
        break;
    default:
        g_assert_not_reached();
    }
    uwp_main_in = was;
"""), ("""static void net_slirp_poll_notify(Notifier *notifier, void *data)
{
""", """extern const char *volatile uwp_main_in;

static void net_slirp_poll_notify(Notifier *notifier, void *data)
{
""")])

# Pictures: Linux says that a part of the screen has changed.
sub("hw/display/virtio-gpu-virgl.c", [("static void virgl_cmd_resource_flush(VirtIOGPU *g,\n",
                                       "extern unsigned cpu_times_pictures;\n\nstatic void virgl_cmd_resource_flush(VirtIOGPU *g,\n")])
s = open(ROOT + "hw/display/virtio-gpu-virgl.c").read()
i = s.index("static void virgl_cmd_resource_flush(VirtIOGPU *g,\n")
j = s.index("    VIRTIO_GPU_FILL_CMD(", i)
s = s[:j] + "    cpu_times_pictures++;\n" + s[j:]
a = "    virgl_renderer_force_ctx_0();\n    switch (cmd->cmd_hdr.type) {\n"
if s.count(a) != 1:
    sys.exit("times.py: virtio_gpu_virgl_process_cmd() not found")
s = s.replace(a, "    if (!gpu_thread_self()) {\n        uwp_main_fn = (void *)(uintptr_t)cmd->cmd_hdr.type;\n"
              "        uwp_main_in = \"gpu\";\n    }\n" + a)
s = s.replace("extern unsigned cpu_times_pictures;\n", "extern unsigned cpu_times_pictures;\nextern const char *volatile uwp_main_in;\nextern const void *volatile uwp_main_fn;\n", 1)
open(ROOT + "hw/display/virtio-gpu-virgl.c", "w").write(s)
s = open(ROOT + "hw/display/virtio-gpu.c").read()
a = "static void virtio_gpu_resource_flush(VirtIOGPU *g,\n"
if s.count(a) != 1:
    sys.exit("times.py: virtio_gpu_resource_flush() not found")
s = s.replace(a, "unsigned cpu_times_pictures;     /* see cpu_times_thread() */\n\n" + a)
j = s.index("    VIRTIO_GPU_FILL_CMD(", s.index(a))
s = s[:j] + "    cpu_times_pictures++;\n" + s[j:]
a = "    gpu_self = true;\n"
if s.count(a) != 1:
    sys.exit("times.py: gpu_thread_run() not found")
s = s.replace(a, a + "    uwp_thread_kind = -1;\n")
s = s.replace("static __thread bool gpu_self;\n", "static __thread bool gpu_self;\nextern __thread int uwp_thread_kind;\n", 1)
open(ROOT + "hw/display/virtio-gpu.c", "w").write(s)
print("times: pictures OK")

s = open(ROOT + "target/i386/tcg/system/excp_helper.c").read()
m = re.search(r"\nbool x86_cpu_tlb_fill\(CPUState \*cs, vaddr addr, int size,\n[^{]*\{\n", s)
if not m:
    sys.exit("times.py: x86_cpu_tlb_fill() not found")
# behind the declarations of the function
j = s.index("\n\n", m.end())
s = s[:j] + "\n    CPU_TIME_GUARD(cs, CPU_TIME_PAGES);" + s[j:]
for inc in ('#include "qemu/thread.h"\n', '#include "qemu/timer.h"\n', '#include "qemu/rcu.h"\n', '#include "system/runstate.h"\n'):
    if inc not in s:
        s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n' + inc, 1)
s += r"""
/*
 * What do the CPUs spend their time on?  A thread looks from time to time,
 * and writes one line per minute.
 */
extern volatile int uwp_main_busy, uwp_bql_line;
extern const char *volatile uwp_main_in, *volatile uwp_bql_file;
extern const void *volatile uwp_main_fn;
extern unsigned cpu_times_pictures;
extern volatile unsigned uwp_gpu_in, uwp_gpu_seq;
#ifdef _WIN32
/* in virglrenderer, see native/patch_virgl_for_angle.py */
extern volatile unsigned uwp_draws, uwp_gl_cmd;
extern struct uwp_gl_count {
    unsigned n, us, max;
} uwp_gl_made, uwp_gl_first, uwp_gl_slow;
extern unsigned uwp_present_early, uwp_present_again;    /* see native/patch_egl_for_angle.py */
#else
static volatile unsigned uwp_draws, uwp_gl_cmd;
static struct uwp_gl_count {
    unsigned n, us, max;
} uwp_gl_made, uwp_gl_first, uwp_gl_slow;
static unsigned uwp_present_early, uwp_present_again;
#endif
#ifdef _WIN32
extern char __ImageBase[];
#else
#define __ImageBase ((char *)0)
#endif

typedef struct CPUTimes {
    unsigned n[CPU_TIME_NUM], steps, main, gpu, pictures, draws, blocks;
    int64_t clock;
} CPUTimes;

static bool cpu_times_quit;
static QemuThread cpu_times;

static void cpu_times_line(const char *what, const CPUTimes *a, const CPUTimes *b)
{
    unsigned n[CPU_TIME_NUM], busy = 0, steps = b->steps - a->steps;
    double secs = (b->clock - a->clock) / 1e9;

    for (int i = 0; i < CPU_TIME_NUM; i++) {
        n[i] = b->n[i] - a->n[i];
        busy += i == CPU_TIME_IDLE ? 0 : n[i];
    }
    if (!busy || !steps || secs <= 0) {
        return;
    }
#define PART(x) (unsigned)((100ull * n[CPU_TIME_##x] + busy / 2) / busy)
    fprintf(stderr, "time, %s: %.1f of %u CPUs busy (programs %u%%, Linux %u%%, new code %u%%, page tables %u%%, "
            "devices %u%%, waiting %u%%, rest %u%%), main thread %u%%, graphics thread %u%%, %.0f new blocks/s, "
            "%.1f pictures/s, %.0f draws/s\n",
            what, (double)busy / steps, (busy + n[CPU_TIME_IDLE] + steps / 2) / steps,
            PART(GUEST), PART(KERNEL), PART(TRANSLATE), PART(PAGES), PART(DEVICE), PART(LOCK), PART(OTHER),
            (unsigned)(100ull * (b->main - a->main) / steps), (unsigned)(100ull * (b->gpu - a->gpu) / steps),
            (b->blocks - a->blocks) / secs, (b->pictures - a->pictures) / secs, (b->draws - a->draws) / secs);
#undef PART
    fflush(stderr);
}

/* What the main thread does, or who has the lock: a name with a function, a number or a line, and how often it was seen */
typedef struct CPUWhere {
    const char *name;
    const void *fn;
    unsigned line, n;
} CPUWhere;

#define CPU_WHERES  48

static void cpu_where_add(CPUWhere *w, const char *name, const void *fn, unsigned line, unsigned n)
{
    int i = 0;

    while (i < CPU_WHERES - 1 && w[i].name && (strcmp(w[i].name, name) || w[i].fn != fn || w[i].line != line)) {
        i++;
    }
    w[i].name = name;
    w[i].fn = fn;
    w[i].line = line;
    w[i].n += n;
}

/* What the graphics library works on: @c is the number of a command of Linux + 1, 100: a new program */
static void cpu_gl_add(CPUWhere *w, unsigned c)
{
    static const struct {
        uint8_t c;
        const char *name;
    } names[] = {
        { 0, "between" }, { 2, "new object" }, { 6, "framebuffer" }, { 7, "vertex buffers" }, { 8, "clear" }, { 9, "draw" },
        { 10, "data" }, { 11, "textures" }, { 13, "constants" }, { 17, "blit" }, { 18, "copy" }, { 22, "answer" },
        { 28, "uniforms" }, { 44, "upload" }, { 46, "upload" }, { 48, "clear" }, { 53, "link" }, { 59, "video" },
        { 60, "video" }, { 62, "video" }, { 100, "new program" }, { 101, "first draw" },
    };

    for (int i = 0; i < ARRAY_SIZE(names); i++) {
        if (names[i].c == c) {
            cpu_where_add(w, names[i].name, NULL, 0, 1);
            return;
        }
    }
    cpu_where_add(w, "command", (void *)(uintptr_t)(c - 1), 0, 1);
}

static unsigned cpu_where_min = 50;     /* so many looks are needed for a line */

static void cpu_where_line(const char *what, CPUWhere *w)
{
    unsigned all = 0;
    char s[400];
    int pos = 0;

    for (int i = 0; i < CPU_WHERES; i++) {
        all += w[i].n;
    }
    for (int k = 0; k < 7 && all >= cpu_where_min && pos < 300; k++) {
        int best = 0;
        const char *name;

        for (int i = 1; i < CPU_WHERES; i++) {
            best = w[i].n > w[best].n ? i : best;
        }
        if (w[best].n * 50 < all) {
            break;
        }
        name = strrchr(w[best].name, '/');
        name = name ? name + 1 : w[best].name;
        pos += snprintf(s + pos, sizeof(s) - pos, "%s %.60s", k ? "," : "", name);
        if (w[best].line) {
            pos += snprintf(s + pos, sizeof(s) - pos, ":%u", w[best].line);
        } else if (w[best].fn) {
            uintptr_t a = (uintptr_t)w[best].fn;

            pos += snprintf(s + pos, sizeof(s) - pos, " %#lx", (unsigned long)(a < 65536 ? a : a - (uintptr_t)__ImageBase));
        }
        pos += snprintf(s + pos, sizeof(s) - pos, " %u%%", (unsigned)((100ull * w[best].n + all / 2) / all));
        w[best].n = 0;
    }
    if (pos) {
        fprintf(stderr, "time, %s:%s\n", what, s);
        fflush(stderr);
    }
    memset(w, 0, CPU_WHERES * sizeof(*w));
}

/* The programs of the graphics card: pictures wait while one is made, and while it draws for the first time */
static void cpu_programs_line(void)
{
    static struct uwp_gl_count made, first, slow;
    static unsigned early, again;
    struct uwp_gl_count m = uwp_gl_made, f = uwp_gl_first, l = uwp_gl_slow;
    unsigned e = uwp_present_early, r = uwp_present_again;

    if (m.n != made.n || f.n != first.n || l.n != slow.n) {
        fprintf(stderr, "graphics: %u new programs in %u ms, the longest %u ms; %u drew for the first time in %u ms, "
                "the longest %u ms; %u other draws took more than 3 ms, together %u ms, the longest %u ms\n",
                m.n - made.n, (m.us - made.us) / 1000, m.max / 1000, f.n - first.n, (f.us - first.us) / 1000,
                f.max / 1000, l.n - slow.n, (l.us - slow.us) / 1000, l.max / 1000);
        fflush(stderr);
    }
    if (e != early) {
        fprintf(stderr, "screen: %u pictures came before it was ready for the next one, %u of them were shown a little later\n",
                e - early, r - again);
        fflush(stderr);
    }
    early = e;
    again = r;
    made = m;
    first = f;
    slow = l;
    uwp_gl_made.max = uwp_gl_first.max = uwp_gl_slow.max = 0;
}

static void *cpu_times_thread(void *opaque)
{
    static CPUWhere main_does[CPU_WHERES], gpu_does[CPU_WHERES], lock_of[CPU_WHERES], main_lock[CPU_WHERES];
    static CPUWhere gl_does[CPU_WHERES];
    CPUTimes first = { .clock = get_clock() }, last = first, now = first;
    int minute = 0;

    rcu_register_thread();
    while (!qatomic_read(&cpu_times_quit)) {
        CPUState *cs;
        unsigned waiting = 0, gpu;
        const char *in, *file;
        const void *fn;
        int line;

        g_usleep(4000);
        in = uwp_main_in;
        fn = uwp_main_fn;
        file = uwp_bql_file;
        line = uwp_bql_line;
        gpu = uwp_gpu_in;
        now.blocks = 0;
        WITH_RCU_READ_LOCK_GUARD() {
            CPU_FOREACH(cs) {
                int what = qatomic_read(&cs->time_in);

                if (what == CPU_TIME_GUEST && !(cpu_env(cs)->hflags & HF_CPL_MASK)) {
                    what = CPU_TIME_KERNEL;
                }
                now.n[what]++;
                waiting += what == CPU_TIME_LOCK;
                now.blocks += qatomic_read(&cs->time_blocks);
            }
        }
        now.steps++;
        now.main += uwp_main_busy != 0;
        if (uwp_main_busy) {
            cpu_where_add(main_does, in, fn, 0, 1);
        }
        now.gpu += gpu != 0;
        if (gpu) {
            cpu_where_add(gpu_does, gpu == 1 ? "other" : "gpu", (void *)(uintptr_t)(gpu == 1 ? 0 : gpu), 0, 1);
        }
        if (gpu == 0x207) {
            cpu_gl_add(gl_does, uwp_gl_cmd);
        }
        if (uwp_main_busy && !strcmp(in, "lock")) {
            cpu_where_add(main_lock, !file ? "nobody" : line < 0 ? "gpu" : file,
                          file && line < 0 ? (void *)(uintptr_t)gpu : NULL, file && line > 0 ? line : 0, 1);
        }
        if (waiting) {
            if (!file) {
                cpu_where_add(lock_of, "nobody", NULL, 0, waiting);
            } else if (line < 0) {
                cpu_where_add(lock_of, "gpu", (void *)(uintptr_t)gpu, 0, waiting);
            } else if (line) {
                cpu_where_add(lock_of, file, NULL, line, waiting);
            } else {
                cpu_where_add(lock_of, in, fn, 0, waiting);
            }
        }
        now.pictures = qatomic_read(&cpu_times_pictures);
        now.draws = uwp_draws;
        now.clock = get_clock();
        if (now.clock - last.clock >= 60 * NANOSECONDS_PER_SECOND) {
            char what[24];

            snprintf(what, sizeof(what), "minute %d", ++minute);
            if (minute <= 120) {
                cpu_times_line(what, &last, &now);
                cpu_where_line("the CPUs waited for", lock_of);
                cpu_where_line("the main thread waited for", main_lock);
                cpu_where_line("the main thread did", main_does);
                cpu_where_line("the graphics thread did", gpu_does);
                cpu_where_line("its drawing commands", gl_does);
                cpu_programs_line();
            }
            last = now;
        }
    }
    cpu_times_line("all together", &first, &now);
    cpu_where_line("last minute, the CPUs waited for", lock_of);
    cpu_where_line("last minute, the main thread did", main_does);
    cpu_where_line("last minute, the graphics thread did", gpu_does);
    cpu_where_line("last minute, its drawing commands", gl_does);
    cpu_programs_line();
    rcu_unregister_thread();
    return NULL;
}

static void cpu_times_exit(Notifier *n, void *data)
{
    if (!cpu_times_quit) {
        qatomic_set(&cpu_times_quit, true);
        qemu_thread_join(&cpu_times);
    }
}

void cpu_times_start(void)
{
    static Notifier notifier = { .notify = cpu_times_exit };
    static bool started;
    const char *e = getenv("UWP_TIMES");

    if (!started && !(e && *e == '0')) {
        started = true;
        qemu_register_shutdown_notifier(&notifier);
        qemu_thread_create(&cpu_times, "times", cpu_times_thread, NULL, QEMU_THREAD_JOINABLE);
    }
}
"""
open(ROOT + "target/i386/tcg/system/excp_helper.c", "w").write(s)
print("times: target/i386/tcg/system/excp_helper.c OK")
