"""Smoother graphics in the GPU screen modes.  Run this before the other changes to QEMU's graphics code.

QEMU 10.0 does all drawing for the guest in its main thread, with its big lock held, and the guest's virtual
CPUs need that lock for every interrupt and every access to a device. So they stand still while the graphics
library works. Measured with a desktop and Firefox: the virtual CPUs lost up to a quarter of their time that way.

  1. The lock is released during the calls into the graphics library. Only the main thread uses that library
     (virtio_gpu_ctrl_bh, the timers and the display refresh all run there), so nothing else changes.
  2. The guest waits for "fences" to know when its work is finished. It gets results only through this device,
     which takes the commands one after the other, so for the guest the work is finished as soon as the commands
     are handed over to the graphics library. QEMU waited for the graphics card, and looked only every 10 ms.
     Now the answer comes at once, unless the graphics card is behind: then the guest waits, so the queue stays
     short.

Off with the environment variable UWP_GPU_SMOOTH=0 (switch in the app's Settings).

It also switches on the video decoders of the graphics library (native/video), unless UWP_GPU_VIDEO=0.

usage: python3 patch_qemu_gpu.py [folder with the QEMU sources, normally qemu-src]
"""
import sys

root = (sys.argv[1] if len(sys.argv) > 1 else "qemu-src") + "/"
if not open(root + "VERSION").read().startswith("10.0"):
    print("patch_qemu_gpu: only for QEMU 10.0, nothing changed")
    sys.exit(0)


def patch(path, old, new, what, count=1):
    s = open(root + path, encoding="utf-8").read()
    if s.count(old) != count:
        sys.exit("patch_qemu_gpu: %s: expected %d match(es) in %s, found %d" % (what, count, path, s.count(old)))
    open(root + path, "w", encoding="utf-8", newline="\n").write(s.replace(old, new))
    print("patch_qemu_gpu: %s OK" % what)


# ---------- switch and lock, used by both files ----------
patch("include/hw/virtio/virtio-gpu.h", "#endif\n", '''/*
 * "Smooth" graphics: release the big lock while the graphics library works,
 * see gpu_unlock().  Only for the main thread.
 */
bool gpu_smooth(void);
bool gpu_unlock(void);
void gpu_lock(bool unlocked);

#endif
''', "declarations")

VIRGL = "hw/display/virtio-gpu-virgl.c"
patch(VIRGL, "#include <virglrenderer.h>\n", '''#include <virglrenderer.h>
#include "qemu/main-loop.h"
#include "qemu/timer.h"
#include "hw/core/cpu.h"
#ifdef _WIN32
#include <windows.h>
#endif

bool gpu_smooth(void)
{
    static int on = -1;

    if (on < 0) {
#ifdef _WIN32
        char v[8];
        DWORD n = GetEnvironmentVariableA("UWP_GPU_SMOOTH", v, sizeof(v));
        on = !(n == 1 && v[0] == '0');
#else
        const char *v = getenv("UWP_GPU_SMOOTH");
        on = !(v && !strcmp(v, "0"));
#endif
        info_report("smooth graphics %s", on ? "on" : "off");
    }
    return on;
}

/* Decoders of the host for the videos of the guest (UWP_GPU_VIDEO=0: no) */
static bool gpu_video(void)
{
#ifdef _WIN32
    char v[8];
    DWORD n = GetEnvironmentVariableA("UWP_GPU_VIDEO", v, sizeof(v));
    bool on = !(n == 1 && v[0] == '0');
#else
    const char *v = getenv("UWP_GPU_VIDEO");
    bool on = !(v && !strcmp(v, "0"));
#endif
    info_report("video decoders for the guest: %s", on ? "yes" : "no");
    return on;
}

/*
 * The virtual CPUs can go on while the main thread draws.  Everything that
 * uses the graphics library runs in the main thread, also a reset of this
 * device, see virtio_gpu_reset().
 *
 * The guard of the device is there against a device that starts itself again
 * by its own accesses to memory.  An access of a virtual CPU is no such case.
 */
static MemReentrancyGuard *gpu_guard;
static bool gpu_guard_was;

bool gpu_unlock(void)
{
    if (!gpu_smooth() || !gpu_guard || !bql_locked() || current_cpu) {
        return false;
    }
    gpu_guard_was = gpu_guard->engaged_in_io;
    gpu_guard->engaged_in_io = false;
    bql_unlock();
    return true;
}

void gpu_lock(bool unlocked)
{
    if (unlocked) {
        bql_lock();
        gpu_guard->engaged_in_io = gpu_guard_was;
    }
}

#define UNLOCKED(call) \\
    ({ bool u_ = gpu_unlock(); __auto_type r_ = (call); gpu_lock(u_); r_; })
#define UNLOCKED_VOID(call) \\
    do { bool u_ = gpu_unlock(); call; gpu_lock(u_); } while (0)

/* The start takes a second or more: the first programs for the graphics card are made then */
#define virgl_renderer_init(a, b, c) \\
    UNLOCKED(virgl_renderer_init(a, b, c))
#define virgl_renderer_resource_create(a, b, c) \\
    UNLOCKED(virgl_renderer_resource_create(a, b, c))
#define virgl_renderer_resource_unref(a) \\
    UNLOCKED_VOID(virgl_renderer_resource_unref(a))
#define virgl_renderer_context_create(a, b, c) \\
    UNLOCKED(virgl_renderer_context_create(a, b, c))
#define virgl_renderer_context_create_with_flags(a, b, c, d) \\
    UNLOCKED(virgl_renderer_context_create_with_flags(a, b, c, d))
#define virgl_renderer_context_destroy(a) \\
    UNLOCKED_VOID(virgl_renderer_context_destroy(a))
#define virgl_renderer_submit_cmd(a, b, c) \\
    UNLOCKED(virgl_renderer_submit_cmd(a, b, c))
#define virgl_renderer_transfer_write_iov(a, b, c, d, e, f, g, h, i) \\
    UNLOCKED(virgl_renderer_transfer_write_iov(a, b, c, d, e, f, g, h, i))
#define virgl_renderer_transfer_read_iov(a, b, c, d, e, f, g, h, i) \\
    UNLOCKED(virgl_renderer_transfer_read_iov(a, b, c, d, e, f, g, h, i))
#define virgl_renderer_force_ctx_0() \\
    UNLOCKED_VOID(virgl_renderer_force_ctx_0())

/*
 * The fences of the graphics library which are not finished yet.  They tell
 * how far behind the graphics card is, see virgl_fence_now().
 */
#define FENCES_MAX      16
#define FENCE_NS_MAX    (25 * SCALE_MS)     /* no more answers in advance */
#define FENCE_NS_NEXT   (2 * SCALE_MS)      /* one fence for all in this time */

static struct {
    uint32_t id;
    int64_t time;
} open_fences[FENCES_MAX];
static unsigned open_fence_first, open_fence_count;
static bool submit_reads_query;
''', "lock and fence helpers")

patch(VIRGL, '''    if (virtio_gpu_stats_enabled(g->parent_obj.conf)) {
        g->stats.req_3d++;
        g->stats.bytes_3d += cs.size;
    }
''', '''    if (virtio_gpu_stats_enabled(g->parent_obj.conf)) {
        g->stats.req_3d++;
        g->stats.bytes_3d += cs.size;
    }

    /*
     * The answer to a question (such as: how many pixels were visible?) only
     * gets to the guest when the graphics card has finished.
     */
    for (size_t i = 0; i < cs.size / 4; i += 1 + (((uint32_t *)buf)[i] >> 16)) {
        uint8_t op = ((uint32_t *)buf)[i];

        if (op == 21 /* GET_QUERY_RESULT */ || op == 42 /* .._QBO */) {
            submit_reads_query = true;
            break;
        }
    }
''', "commands with a question")

patch(VIRGL, '''void virtio_gpu_virgl_process_cmd(VirtIOGPU *g,
                                      struct virtio_gpu_ctrl_command *cmd)
{
    bool cmd_suspended = false;
''', '''/*
 * All results which the guest can get from the commands up to here come
 * through this device, after these commands.  So they are finished for the
 * guest, although the graphics card may still work on them.  Returns false if
 * the guest should wait for the graphics card.
 */
static bool virgl_fence_now(VirtIOGPU *g, struct virtio_gpu_ctrl_command *cmd)
{
    int64_t now;

    if (!gpu_smooth()) {
        return false;
    }
    if (submit_reads_query) {
        submit_reads_query = false;
        return false;
    }
    if (!QTAILQ_EMPTY(&g->fenceq)) {
        return false;
    }

    now = get_clock();
    if (open_fence_count) {
        int64_t oldest = open_fences[open_fence_first].time;

        if (open_fence_count == FENCES_MAX || now - oldest > FENCE_NS_MAX) {
            virgl_renderer_poll();
            if (open_fence_count == FENCES_MAX ||
                (open_fence_count &&
                 now - open_fences[open_fence_first].time > FENCE_NS_MAX)) {
                return false;
            }
        }
    }
    if (!open_fence_count ||
        now - open_fences[(open_fence_first + open_fence_count - 1)
                          % FENCES_MAX].time > FENCE_NS_NEXT) {
        unsigned i = (open_fence_first + open_fence_count++) % FENCES_MAX;

        open_fences[i].id = cmd->cmd_hdr.fence_id;
        open_fences[i].time = now;
        if (virgl_renderer_create_fence(open_fences[i].id,
                                        cmd->cmd_hdr.type)) {
            open_fence_count--;
        }
    }
    trace_virtio_gpu_fence_resp(cmd->cmd_hdr.fence_id);
    virtio_gpu_ctrl_response_nodata(g, cmd, VIRTIO_GPU_RESP_OK_NODATA);
    return true;
}

void virtio_gpu_virgl_process_cmd(VirtIOGPU *g,
                                      struct virtio_gpu_ctrl_command *cmd)
{
    bool cmd_suspended = false;
''', "answer to a fence")

patch(VIRGL, '''    trace_virtio_gpu_fence_ctrl(cmd->cmd_hdr.fence_id, cmd->cmd_hdr.type);
''', '''    trace_virtio_gpu_fence_ctrl(cmd->cmd_hdr.fence_id, cmd->cmd_hdr.type);
    if (virgl_fence_now(g, cmd)) {
        return;
    }
''', "answer at once")

patch(VIRGL, '''    struct virtio_gpu_ctrl_command *cmd, *tmp;

    QTAILQ_FOREACH_SAFE(cmd, &g->fenceq, next, tmp) {''', '''    struct virtio_gpu_ctrl_command *cmd, *tmp;

    while (open_fence_count &&
           (int32_t)(fence - open_fences[open_fence_first].id) >= 0) {
        open_fence_first = (open_fence_first + 1) % FENCES_MAX;
        open_fence_count--;
    }

    QTAILQ_FOREACH_SAFE(cmd, &g->fenceq, next, tmp) {''', "finished fences")

patch(VIRGL, '''    if (!QTAILQ_EMPTY(&g->cmdq) || !QTAILQ_EMPTY(&g->fenceq)) {
        timer_mod(gl->fence_poll, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + 10);
    }''', '''    if (!QTAILQ_EMPTY(&g->cmdq) || !QTAILQ_EMPTY(&g->fenceq)) {
        timer_mod(gl->fence_poll, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) +
                                  (gpu_smooth() ? 1 : 10));
    } else if (open_fence_count) {
        timer_mod(gl->fence_poll, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + 10);
    }''', "look again sooner")

patch(VIRGL, '''    uint32_t flags = 0;
    VirtIOGPUGL *gl = VIRTIO_GPU_GL(g);

#if VIRGL_RENDERER_CALLBACKS_VERSION >= 4
''', '''    uint32_t flags = 0;
    VirtIOGPUGL *gl = VIRTIO_GPU_GL(g);

    gpu_guard = &qdev_get_parent_bus(DEVICE(g))->parent->mem_reentrancy_guard;

#if VIRGL_RENDERER_CALLBACKS_VERSION >= 4
''', "guard of the device")

# Video decoders for the programs in the guest (native/video): offered unless the app says no
patch(VIRGL, '''    ret = virgl_renderer_init(g, flags, &virtio_gpu_3d_cbs);
''', '''    if (gpu_video()) {
        flags |= 1 << 11; /* VIRGL_RENDERER_USE_VIDEO */
    }
    ret = virgl_renderer_init(g, flags, &virtio_gpu_3d_cbs);
''', "video decoders")

patch(VIRGL, '''    virgl_renderer_reset();
}''', '''    virgl_renderer_reset();
    open_fence_first = open_fence_count = 0;
    submit_reads_query = false;
}''', "reset")

# ---------- hw/display/virtio-gpu.c ----------
# The guest resets the card when it shuts down or restarts, from a virtual CPU. That deletes the list of commands. The main
# thread may be in the middle of one of them, without the lock (it can start with new ones as soon as reset_bh is done).
patch("hw/display/virtio-gpu.c", '''        while (!g->reset_finished) {
            qemu_cond_wait_bql(&g->reset_cond);
        }
''', '''        while (!g->reset_finished) {
            qemu_cond_wait_bql(&g->reset_cond);
        }
        while (g->processing_cmdq) {
            bql_unlock();
            g_usleep(200);
            bql_lock();
        }
''', "reset while a command runs")

# ---------- ui/egl-headless.c ----------
HEAD = "ui/egl-headless.c"
patch(HEAD, '#include "ui/shader.h"\n', '#include "ui/shader.h"\n#include "hw/virtio/virtio-gpu.h"\n', "header for the screen")
patch(HEAD, '''    assert(surface_format(edpy->ds) == PIXMAN_x8r8g8b8);

    if (edpy->cursor_fb.texture) {''', '''    assert(surface_format(edpy->ds) == PIXMAN_x8r8g8b8);

    bool unlocked = gpu_unlock();
    if (edpy->cursor_fb.texture) {''', "screen: release the lock")
patch(HEAD, '''    egl_fb_read(edpy->ds, &edpy->blit_fb);
    dpy_gfx_update(edpy->dcl.con, x, y, w, h);
}''', '''    egl_fb_read(edpy->ds, &edpy->blit_fb);
    gpu_lock(unlocked);
    dpy_gfx_update(edpy->dcl.con, x, y, w, h);
}''', "screen: take the lock")
