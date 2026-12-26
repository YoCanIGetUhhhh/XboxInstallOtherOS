#!/usr/bin/env python3
"""names.py <qemu-src> (after memory.py): the log also says which programs use the virtual CPUs, what the longest single
pieces of work of the main thread were, and whether something has been waiting for the graphics card for a long time.

See names.c.inc.  The thread that measures the time does all of it.  UWP_NAMES=0 switches the names off.
"""
import os
import shutil
import sys

ROOT = sys.argv[1].rstrip("/") + "/"
HERE = os.path.dirname(os.path.abspath(__file__)) + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("names.py: %s: found %d matches for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("names: %s OK" % path)


shutil.copy(HERE + "names.c.inc", ROOT + "target/i386/tcg/system/names.c.inc")
sub("util/main-loop.c", [("""const void *volatile uwp_main_fn;
""", """const void *volatile uwp_main_fn;
/* Changes with each piece of work */
volatile unsigned uwp_main_seq;
/* Commands that wait for the graphics card, and how many were answered so far */
volatile unsigned uwp_gpu_open, uwp_gpu_done;
""")])
sub("util/qemu-timer.c", [("""extern const void *volatile uwp_main_fn;
""", """extern const void *volatile uwp_main_fn;
extern volatile unsigned uwp_main_seq;
"""), ("""            uwp_main_in = "timer";
""", """            uwp_main_in = "timer";
            uwp_main_seq++;
"""), ("""            uwp_main_in = was;
""", """            uwp_main_in = was;
            uwp_main_seq++;
""")])
sub("util/async.c", [("""extern const void *volatile uwp_main_fn;
""", """extern const void *volatile uwp_main_fn;
extern volatile unsigned uwp_main_seq;
"""), ("""        uwp_main_in = bh->name;
""", """        uwp_main_in = bh->name;
        uwp_main_seq++;
"""), ("""        uwp_main_in = was;
""", """        uwp_main_in = was;
        uwp_main_seq++;
""")])
sub("hw/display/virtio-gpu-virgl.c", [("""extern const void *volatile uwp_main_fn;
""", """extern const void *volatile uwp_main_fn;
extern volatile unsigned uwp_main_seq;
extern volatile unsigned uwp_gpu_open, uwp_gpu_done;
"""), ("""        uwp_main_in = "gpu";
""", """        uwp_main_in = "gpu";
        uwp_main_seq++;
"""), ("""        QTAILQ_REMOVE(&g->fenceq, cmd, next);
""", """        QTAILQ_REMOVE(&g->fenceq, cmd, next);
        uwp_gpu_open = g->inflight - 1;
        uwp_gpu_done++;
""")])
sub("hw/display/virtio-gpu.c", [("""            QTAILQ_INSERT_TAIL(&g->fenceq, cmd, next);
            g->inflight++;
""", """            QTAILQ_INSERT_TAIL(&g->fenceq, cmd, next);
            g->inflight++;
            uwp_gpu_open = g->inflight;
"""), ("""void virtio_gpu_process_cmdq(VirtIOGPU *g)
{
""", """extern volatile unsigned uwp_gpu_open;

void virtio_gpu_process_cmdq(VirtIOGPU *g)
{
""")])
sub("target/i386/tcg/system/excp_helper.c", [("""static void *cpu_times_thread(void *opaque)
{
""", """#include "names.c.inc"

extern volatile unsigned uwp_main_seq, uwp_gpu_open, uwp_gpu_done;

/* The longest single pieces of work of the main thread and the one of the graphics card, in steps */
static CPUWhere cpu_long_main[CPU_WHERES], cpu_long_gpu[CPU_WHERES];

static void cpu_long_add(CPUWhere *cpu_long, const char *name, const void *fn, unsigned n)
{
    int i = 0;

    while (i < CPU_WHERES - 1 && cpu_long[i].name && (strcmp(cpu_long[i].name, name) || cpu_long[i].fn != fn)) {
        i++;
    }
    if (n > cpu_long[i].n) {
        cpu_long[i] = (CPUWhere) { .name = name, .fn = fn, .n = n };
    }
}

static void cpu_long_line(CPUWhere *cpu_long, const char *who)
{
    char s[300];
    int pos = 0;

    for (int k = 0; k < 4 && pos < 240; k++) {
        int best = 0;

        for (int i = 1; i < CPU_WHERES; i++) {
            best = cpu_long[i].n > cpu_long[best].n ? i : best;
        }
        if (cpu_long[best].n < 10) {
            break;
        }
        pos += snprintf(s + pos, sizeof(s) - pos, "%s %.60s", k ? "," : "", cpu_long[best].name);
        if (cpu_long[best].fn) {
            uintptr_t a = (uintptr_t)cpu_long[best].fn;

            pos += snprintf(s + pos, sizeof(s) - pos, " %#lx", (unsigned long)(a < 65536 ? a : a - (uintptr_t)__ImageBase));
        }
        pos += snprintf(s + pos, sizeof(s) - pos, " %u ms", cpu_long[best].n * 4);
        cpu_long[best].n = 0;
    }
    if (pos) {
        fprintf(stderr, "time, the longest work of the %s thread at once:%s\\n", who, s);
        fflush(stderr);
    }
    memset(cpu_long, 0, CPU_WHERES * sizeof(*cpu_long));
}

static void *cpu_times_thread(void *opaque)
{
    static CPUWhere gl_run[CPU_WHERES], gl_long[CPU_WHERES];
    unsigned gl_long_n = 0;
    unsigned seq = 0, gpu_seq = 0, gpu_done = 0, run = 0, gpu_run = 0, names_from = 0;
    int64_t gpu_since = 0;
    const char *names_env = getenv("UWP_NAMES");
    bool names = !(names_env && *names_env == '0');
"""), ("""        WITH_RCU_READ_LOCK_GUARD() {
            CPU_FOREACH(cs) {
                int what = qatomic_read(&cs->time_in);

""", """        WITH_RCU_READ_LOCK_GUARD() {
            CPU_FOREACH(cs) {
                int what = qatomic_read(&cs->time_in);

                if (names && what == CPU_TIME_IDLE) {
                    cpu_task_search(cs, now.clock);
                } else if (names) {
                    cpu_task_look(cs);
                }
"""), ("""        if (uwp_main_busy) {
            cpu_where_add(main_does, in, fn, 0, 1);
        }
""", """        if (uwp_main_busy) {
            cpu_where_add(main_does, in, fn, 0, 1);
            run = uwp_main_seq == seq ? run + 1 : 1;
            seq = uwp_main_seq;
            cpu_long_add(cpu_long_main, in, fn, run);
        } else {
            run = 0;
        }
        if (gpu > 1) {
            gpu_run = uwp_gpu_seq == gpu_seq ? gpu_run + 1 : 1;
            gpu_seq = uwp_gpu_seq;
            cpu_long_add(cpu_long_gpu, "gpu", (void *)(uintptr_t)gpu, gpu_run);
            if (gpu_run == 1) {
                memset(gl_run, 0, sizeof(gl_run));
            }
            cpu_gl_add(gl_run, uwp_gl_cmd);
            if (gpu_run > gl_long_n) {
                gl_long_n = gpu_run;
                memcpy(gl_long, gl_run, sizeof(gl_run));
            }
        } else {
            gpu_run = 0;
        }
        if (!uwp_gpu_open || uwp_gpu_done != gpu_done) {
            gpu_done = uwp_gpu_done;
            gpu_since = now.clock;
        }
"""), ("""                cpu_programs_line();
                cpu_memory_line();
            }
""", """                cpu_programs_line();
                cpu_long_line(cpu_long_main, "main");
                cpu_long_line(cpu_long_gpu, "graphics");
                cpu_where_min = 15;
                cpu_where_line("in this longest work", gl_long);
                cpu_where_min = 50;
                gl_long_n = 0;
                cpu_task_line("the programs", now.steps - names_from);
                if (now.clock - gpu_since > 3 * NANOSECONDS_PER_SECOND) {
                    fprintf(stderr, "graphics: %u commands have waited for %d s\\n", uwp_gpu_open,
                            (int)((now.clock - gpu_since) / NANOSECONDS_PER_SECOND));
                }
                cpu_memory_line();
            }
            names_from = now.steps;
"""), ("""    cpu_programs_line();
    cpu_memory_line();
    rcu_unregister_thread();
""", """    cpu_programs_line();
    cpu_long_line(cpu_long_main, "main");
    cpu_long_line(cpu_long_gpu, "graphics");
    cpu_task_line("last minute, the programs", now.steps - names_from);
    cpu_memory_line();
    rcu_unregister_thread();
""")])
