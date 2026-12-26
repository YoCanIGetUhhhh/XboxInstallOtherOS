"""The graphics card in a thread of its own.  Run this after patch_qemu_gpu.py, patch_egl_for_angle.py and
patch_qemu_mainloop.py (all engines).

QEMU draws for the guest in its main thread.  The same thread looks after the network, the clocks of the guest, input and
the screen of the app, and all of them wait until the picture is finished: a web page asks for many small files, one after
the other, and every answer waits for some pictures first; the timers of Linux come late.  In a test here, Firefox needed
80 instead of 13 seconds for its start when the main thread was busy for 25 ms at a time.

Now all commands for the graphics card, and everything else that uses the graphics library, run in one new thread.  It has
QEMU's big lock like the main thread, except for the calls into the graphics library (see patch_qemu_gpu.py).

Off with the environment variable UWP_GPU_THREAD=0 (switch in the app's Settings).

usage: python3 patch_qemu_gputhread.py [folder with the QEMU sources, normally qemu-src]
"""
import sys

root = (sys.argv[1] if len(sys.argv) > 1 else "qemu-src") + "/"
if not open(root + "VERSION").read().startswith("10.0"):
    print("patch_qemu_gputhread: only for QEMU 10.0, nothing changed")
    sys.exit(0)


def patch(path, old, new, what, count=1):
    s = open(root + path, encoding="utf-8").read()
    if s.count(old) != count:
        sys.exit("patch_qemu_gputhread: %s: expected %d match(es) in %s, found %d" % (what, count, path, s.count(old)))
    open(root + path, "w", encoding="utf-8", newline="\n").write(s.replace(old, new))
    print("patch_qemu_gputhread: %s OK" % what)


patch("include/hw/virtio/virtio-gpu.h", """bool gpu_smooth(void);
""", """bool gpu_smooth(void);

/* The thread of the graphics card, see gpu_thread_run() */
bool gpu_thread_on(void);
bool gpu_thread_self(void);
void gpu_thread_start(VirtIOGPU *g, void (*begin)(void), void (*look)(VirtIOGPU *g));
void gpu_thread_call(void (*fn)(void *opaque), void *opaque);   /* waits until it is done */
void gpu_thread_poll(int ms);                                   /* look for finished work after this time */
void gpu_thread_commands(void);                                 /* there may be commands */

""", "declarations")

GPU = "hw/display/virtio-gpu.c"
patch(GPU, """static void virtio_gpu_handle_ctrl_cb(VirtIODevice *vdev, VirtQueue *vq)
{
    VirtIOGPU *g = VIRTIO_GPU(vdev);
    qemu_bh_schedule(g->ctrl_bh);
}

static void virtio_gpu_handle_cursor_cb(VirtIODevice *vdev, VirtQueue *vq)
{
    VirtIOGPU *g = VIRTIO_GPU(vdev);
    qemu_bh_schedule(g->cursor_bh);
}
""", """/*
 * The thread of the graphics card (if it is one with OpenGL).  Everything that uses the graphics library runs here, with
 * the lock of all devices, which is released while the library works: see gpu_unlock().  So the main thread always has
 * time for the network, the timers of the guest and input.
 */
static struct {
    VirtIOGPU *g;
    QemuThread thread;
    QemuCond wake, done;
    void (*begin)(void);
    void (*look)(VirtIOGPU *g);
    void (*fn)(void *opaque);
    void *opaque;
    unsigned calls, calls_done;
    int64_t poll;               /* when to look for finished work, 0: there is none */
    bool on, ctrl, cursor, busy;
} gpu;

static __thread bool gpu_self;

#ifdef _WIN32
/* In ui/egl-helpers.c, see native/patch_egl_for_angle.py */
extern volatile int uwp_present_late;
void uwp_present_rest(void);
#else
#define uwp_present_late        0
#define uwp_present_rest()      do { } while (0)
#endif

/* What it does, for the log: the number of the command, 0: it waits, 1: something else; and a count of the commands */
volatile unsigned uwp_gpu_in, uwp_gpu_seq;

bool gpu_thread_on(void)
{
    return gpu.on;
}

bool gpu_thread_self(void)
{
    return gpu_self;
}

static void virtio_gpu_handle_cursor(VirtIODevice *vdev, VirtQueue *vq);

static void *gpu_thread_run(void *opaque)
{
    VirtIOGPU *g = opaque;
    VirtIODevice *vdev = VIRTIO_DEVICE(g);
    VirtIOGPUClass *vgc = VIRTIO_GPU_GET_CLASS(g);
    bool begun = false;
    unsigned late = 0;

    gpu_self = true;
    rcu_register_thread();
#ifdef _WIN32
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
#endif
    bql_lock();
    for (;;) {
        int64_t now = gpu.poll ? get_clock() : 0;

        if (!gpu.fn && !gpu.ctrl && !gpu.cursor && (!gpu.poll || now < gpu.poll)) {
            int ms = gpu.poll ? MAX(1, (gpu.poll - now) / SCALE_MS) : 0;

            gpu.busy = false;
            uwp_gpu_in = 0;
            qemu_cond_broadcast(&gpu.done);
            /* A picture that the screen was not ready for */
            if (uwp_present_late) {
                int soon = late++ < 250 ? 4 : 50;

                ms = ms ? MIN(ms, soon) : soon;
            } else {
                late = 0;
            }
            if (ms) {
                qemu_cond_timedwait_bql(&gpu.wake, ms);
            } else {
                qemu_cond_wait_bql(&gpu.wake);
            }
            if (uwp_present_late && !gpu.fn && !gpu.ctrl) {
                uwp_present_rest();
            }
            continue;
        }
        gpu.busy = true;
        uwp_gpu_in = 1;
        if (!begun) {
            begun = true;
            gpu.begin();
        }
        if (gpu.fn) {
            gpu.fn(gpu.opaque);
            gpu.fn = NULL;
            gpu.calls_done++;
            qemu_cond_broadcast(&gpu.done);
        } else if (gpu.cursor) {
            gpu.cursor = false;
            virtio_gpu_handle_cursor(vdev, g->cursor_vq);
        } else if (gpu.ctrl) {
            gpu.ctrl = false;
            vgc->handle_ctrl(vdev, g->ctrl_vq);
        } else {
            gpu.poll = 0;
            gpu.look(g);
        }
    }
    return NULL;
}

void gpu_thread_call(void (*fn)(void *opaque), void *opaque)
{
    unsigned number;

    if (!gpu.on || gpu_self) {
        fn(opaque);
        return;
    }
    while (gpu.fn) {
        qemu_cond_wait_bql(&gpu.done);
    }
    gpu.fn = fn;
    gpu.opaque = opaque;
    number = ++gpu.calls;
    qemu_cond_signal(&gpu.wake);
    while ((int)(gpu.calls_done - number) < 0) {
        qemu_cond_wait_bql(&gpu.done);
    }
}

void gpu_thread_poll(int ms)
{
    gpu.poll = get_clock() + ms * SCALE_MS;
}

void gpu_thread_commands(void)
{
    gpu.ctrl = true;
    qemu_cond_signal(&gpu.wake);
}

/* The virtual machine stops when everything is drawn */
static void gpu_thread_state(void *opaque, bool running, RunState state)
{
    while (!running && !gpu_self && (gpu.busy || gpu.ctrl || gpu.cursor)) {
        qemu_cond_wait_bql(&gpu.done);
    }
}

void gpu_thread_start(VirtIOGPU *g, void (*begin)(void), void (*look)(VirtIOGPU *g))
{
    if (gpu.on) {
        return;
    }
    gpu.g = g;
    gpu.begin = begin;
    gpu.look = look;
    gpu.on = true;
    qemu_cond_init(&gpu.wake);
    qemu_cond_init(&gpu.done);
    qemu_add_vm_change_state_handler(gpu_thread_state, g);
    qemu_thread_create(&gpu.thread, "graphics", gpu_thread_run, g, QEMU_THREAD_DETACHED);
}

static void virtio_gpu_handle_ctrl_cb(VirtIODevice *vdev, VirtQueue *vq)
{
    VirtIOGPU *g = VIRTIO_GPU(vdev);

    if (gpu.on) {
        gpu_thread_commands();
        return;
    }
    qemu_bh_schedule(g->ctrl_bh);
}

static void virtio_gpu_handle_cursor_cb(VirtIODevice *vdev, VirtQueue *vq)
{
    VirtIOGPU *g = VIRTIO_GPU(vdev);

    if (gpu.on) {
        gpu.cursor = true;
        qemu_cond_signal(&gpu.wake);
        return;
    }
    qemu_bh_schedule(g->cursor_bh);
}
""", "the thread")
patch(GPU, """    if (g->processing_cmdq) {
        return;
    }
    g->processing_cmdq = true;
""", """    if (g->processing_cmdq) {
        return;
    }
    if (gpu.on && !gpu_self) {
        gpu_thread_commands();
        return;
    }
    g->processing_cmdq = true;
""", "commands only in this thread")
patch(GPU, """    if (qemu_in_vcpu_thread()) {
        g->reset_finished = false;
""", """    if (gpu.on) {
        gpu.ctrl = gpu.cursor = false;
        gpu.poll = 0;
        gpu_thread_call(virtio_gpu_reset_bh, g);
    } else if (qemu_in_vcpu_thread()) {
        g->reset_finished = false;
""", "reset")
s = open(root + GPU, encoding="utf-8").read()
for inc in ('#include "qemu/main-loop.h"\n', '#include "qemu/rcu.h"\n', '#include "qemu/timer.h"\n', '#include "system/cpus.h"\n', '#include "system/runstate.h"\n'):
    if inc not in s:
        s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n' + inc, 1)
if "#include <windows.h>\n" not in s:
    s = s.replace('#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n#ifdef _WIN32\n#include <windows.h>\n#endif\n', 1)
open(root + GPU, "w", encoding="utf-8", newline="\n").write(s)

GL = "hw/display/virtio-gpu-gl.c"
patch(GL, """static void virtio_gpu_gl_reset(VirtIODevice *vdev)
{
    VirtIOGPU *g = VIRTIO_GPU(vdev);
""", """static void gl_reset(void *opaque)
{
    VirtIODevice *vdev = opaque;
    VirtIOGPU *g = VIRTIO_GPU(vdev);
""", "reset, 1")
patch(GL, """static void virtio_gpu_gl_device_realize(DeviceState *qdev, Error **errp)
{
""", """static void virtio_gpu_gl_reset(VirtIODevice *vdev)
{
    gpu_thread_call(gl_reset, vdev);
}

/* UWP_GPU_THREAD=0: all graphics in the main thread, as before */
static bool gpu_thread_wanted(void)
{
#ifdef _WIN32
    char v[8];
    DWORD n = GetEnvironmentVariableA("UWP_GPU_THREAD", v, sizeof(v));
    bool on = !(n == 1 && v[0] == '0');
#else
    const char *v = getenv("UWP_GPU_THREAD");
    bool on = !(v && !strcmp(v, "0"));
#endif
    info_report("graphics in a thread of its own: %s", on ? "yes" : "no");
    return on;
}

void egl_headless_begin(void);

static void virtio_gpu_gl_device_realize(DeviceState *qdev, Error **errp)
{
""", "reset, 2")
patch(GL, """    virtio_gpu_device_realize(qdev, errp);
}
""", """    virtio_gpu_device_realize(qdev, errp);
    if (!*errp && qemu_egl_rn_ctx && gpu_thread_wanted()) {
        /* From now on only that thread uses the graphics library */
        eglMakeCurrent(qemu_egl_display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        gpu_thread_start(g, egl_headless_begin, virtio_gpu_virgl_fence_poll);
    }
}
""", "start")
patch(GL, "#include <virglrenderer.h>\n", """#include "qemu/error-report.h"
#include "ui/egl-helpers.h"
#ifdef _WIN32
#include <windows.h>
#endif

#include <virglrenderer.h>
""", "headers")

VIRGL = "hw/display/virtio-gpu-virgl.c"
patch(VIRGL, """    virtio_gpu_process_cmdq(g);
    if (!QTAILQ_EMPTY(&g->cmdq) || !QTAILQ_EMPTY(&g->fenceq)) {
""", """    virtio_gpu_process_cmdq(g);
    if (gpu_thread_on()) {
        if (!QTAILQ_EMPTY(&g->cmdq) || !QTAILQ_EMPTY(&g->fenceq)) {
            gpu_thread_poll(1);
        } else if (open_fence_count) {
            gpu_thread_poll(10);
        }
        return;
    }
    if (!QTAILQ_EMPTY(&g->cmdq) || !QTAILQ_EMPTY(&g->fenceq)) {
""", "finished work")
patch(VIRGL, """ * The virtual CPUs can go on while the main thread draws.  Everything that
 * uses the graphics library runs in the main thread, also a reset of this
 * device, see virtio_gpu_reset().
""", """ * The virtual CPUs can go on while the graphics library draws.  Everything
 * that uses it runs in one thread, also a reset of this device, see
 * gpu_thread_run() (or the main thread) and virtio_gpu_reset().
""", "comment")

patch(VIRGL, """    VIRTIO_GPU_FILL_CMD(cmd->cmd_hdr);

""", """    VIRTIO_GPU_FILL_CMD(cmd->cmd_hdr);

    if (gpu_thread_self()) {
        uwp_gpu_in = cmd->cmd_hdr.type;     /* for the log */
        uwp_gpu_seq++;
    }
""", "number of the command")
patch(VIRGL, "void virtio_gpu_virgl_process_cmd(VirtIOGPU *g,\n", "extern volatile unsigned uwp_gpu_in, uwp_gpu_seq;\n\nvoid virtio_gpu_virgl_process_cmd(VirtIOGPU *g,\n", "its declaration")

HEAD = "ui/egl-headless.c"
s = open(root + HEAD, encoding="utf-8").read()
i = s.index("static void egl_refresh(DisplayChangeListener *dcl)\n{\n")
a = "        uwp_snap_req = 0;\n"
if a in s:      # patch_egl_for_angle.py was here: a screenshot uses the graphics library too
    j = s.index("    /* GPU direct: the app asked for a screenshot.", i)
    k = s.index("\n}\n", j)
    body = s[j:k]
    s = (s[:i] + "static void egl_snapshot(void *opaque)\n{\n    DisplayChangeListener *dcl = opaque;\n\n" + body + "\n}\n\n" +
         s[i:j] + "    if (uwp_snap_req) {\n        gpu_thread_call(egl_snapshot, dcl);\n    }" + s[k:])
    print("patch_qemu_gputhread: screenshot OK")
open(root + HEAD, "w", encoding="utf-8", newline="\n").write(s)
patch(HEAD, "        edpy->gls = qemu_gl_init_shader();\n", "        gpu_thread_call(egl_make_shader, edpy);\n", "shaders of the screen, 1")
patch(HEAD, "static void egl_headless_init(DisplayState *ds, DisplayOptions *opts)\n{\n", """/* The start of the thread of the graphics card */
void egl_headless_begin(void)
{
    eglBindAPI(qemu_egl_mode == DISPLAY_GL_MODE_ES ? EGL_OPENGL_ES_API : EGL_OPENGL_API);
    qemu_egl_make_context_current(NULL, qemu_egl_rn_ctx);
}

static void egl_make_shader(void *opaque)
{
    egl_dpy *edpy = opaque;

    edpy->gls = qemu_gl_init_shader();
}

static void egl_headless_init(DisplayState *ds, DisplayOptions *opts)
{
""", "shaders of the screen, 2")
patch(HEAD, "static void egl_refresh(DisplayChangeListener *dcl)\n{\n", "void egl_headless_begin(void);\n\nstatic void egl_refresh(DisplayChangeListener *dcl)\n{\n", "declaration")
print("patch_qemu_gputhread: done")
