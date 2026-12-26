"""Less waiting for the main thread.  Run this after patch_qemu_gpu.py and patch_qemu_timer.py (all engines).

The virtual CPUs need QEMU's big lock for every interrupt, every timer and every access to a device.  In a log from the
Xbox half of the time that they waited for this lock, the main thread had it while it looked for something to do.

  1. Windows: the main thread asked for news on all network connections with the lock held.  Now it does that without it.
     It has to happen after the preparation of the wait: from then on, everything that changes meanwhile wakes the main
     thread again.
  2. Windows: the two event loops asked the same with an empty list, each time.
  3. Graphics: a browser has thousands of textures and buffers, and for each command QEMU went through the list of all of
     them.  Now there is a table.
  4. Graphics: the commands of a program are copied without the lock.

usage: python3 patch_qemu_mainloop.py [folder with the QEMU sources, normally qemu-src]
"""
import re
import sys

root = (sys.argv[1] if len(sys.argv) > 1 else "qemu-src") + "/"
if not open(root + "VERSION").read().startswith("10.0"):
    print("patch_qemu_mainloop: only for QEMU 10.0, nothing changed")
    sys.exit(0)


def patch(path, old, new, what):
    s = open(root + path, encoding="utf-8").read()
    if s.count(old) != 1:
        raise SystemExit("patch_qemu_mainloop: found %d matches in %s for %s" % (s.count(old), path, what))
    open(root + path, "w", encoding="utf-8", newline="\n").write(s.replace(old, new))
    print("patch_qemu_mainloop: %s OK" % what)


LOOP = "util/main-loop.c"
patch(LOOP, """    if (nfds >= 0) {
        select_ret = select(nfds + 1, &rfds, &wfds, &xfds, &tv0);
        if (select_ret != 0) {
            timeout = 0;
        }
        if (select_ret > 0) {
            pollfds_poll(gpollfds, nfds, &rfds, &wfds, &xfds);
        }
    }

    g_main_context_prepare(context, &max_priority);
""", """
    g_main_context_prepare(context, &max_priority);
""", "network connections, before")
s = open(root + LOOP, encoding="utf-8").read()
i = s.index("    poll_timeout_ns = qemu_soonest_timeout(poll_timeout_ns, timeout);\n")
a = """    replay_mutex_unlock();

"""
b = """    replay_mutex_lock();

    bql_lock();
"""
j = s.index(a, i)
k = s.index(b, j)
s = s[:j] + a + """    /* Without the lock: see native/patch_qemu_mainloop.py */
    if (nfds >= 0) {
        select_ret = select(nfds + 1, &rfds, &wfds, &xfds, &tv0);
        if (select_ret != 0) {
            poll_timeout_ns = 0;
        }
    }

""" + s[j + len(a):k] + b + """    if (select_ret > 0) {
        pollfds_poll(gpollfds, nfds, &rfds, &wfds, &xfds);
    }
""" + s[k + len(b):]
open(root + LOOP, "w", encoding="utf-8", newline="\n").write(s)
print("patch_qemu_mainloop: network connections OK")

AIO = "util/aio-win32.c"
patch(AIO, """    bool have_select_revents = false;
    fd_set rfds, wfds;

    /*
     * We have to walk""", """    bool have_select_revents = false, any = false;
    fd_set rfds, wfds;

    /*
     * We have to walk""", "event loops, variable")
patch(AIO, """        if (node->io_read) {
            FD_SET ((SOCKET)node->pfd.fd, &rfds);
        }
        if (node->io_write) {
            FD_SET ((SOCKET)node->pfd.fd, &wfds);
        }
    }

    if (select(0, &rfds, &wfds, NULL, &tv0) > 0) {
""", """        if (node->io_read) {
            FD_SET ((SOCKET)node->pfd.fd, &rfds);
            any = true;
        }
        if (node->io_write) {
            FD_SET ((SOCKET)node->pfd.fd, &wfds);
            any = true;
        }
    }

    if (any && select(0, &rfds, &wfds, NULL, &tv0) > 0) {
""", "event loops")

HEAD = "include/hw/virtio/virtio-gpu.h"
patch(HEAD, """    QTAILQ_ENTRY(virtio_gpu_simple_resource) next;
};
""", """    QTAILQ_ENTRY(virtio_gpu_simple_resource) next;
    struct virtio_gpu_simple_resource *table_next;
};
""", "link in the table")
patch(HEAD, """    QTAILQ_HEAD(, virtio_gpu_simple_resource) reslist;
""", """    QTAILQ_HEAD(, virtio_gpu_simple_resource) reslist;
#define VIRTIO_GPU_TABLE 4096
    struct virtio_gpu_simple_resource *restable[VIRTIO_GPU_TABLE];
""", "table of graphics resources")
patch(HEAD, """/* virtio-gpu.c */
""", """/* All changes of the list go through these two, for the table: see native/patch_qemu_mainloop.py */
static inline void virtio_gpu_reslist_add(VirtIOGPU *g, struct virtio_gpu_simple_resource *res)
{
    struct virtio_gpu_simple_resource **p = &g->restable[res->resource_id % VIRTIO_GPU_TABLE];

    QTAILQ_INSERT_HEAD(&g->reslist, res, next);
    res->table_next = *p;
    *p = res;
}

static inline void virtio_gpu_reslist_remove(VirtIOGPU *g, struct virtio_gpu_simple_resource *res)
{
    struct virtio_gpu_simple_resource **p = &g->restable[res->resource_id % VIRTIO_GPU_TABLE];

    QTAILQ_REMOVE(&g->reslist, res, next);
    while (*p != res) {
        p = &(*p)->table_next;
    }
    *p = res->table_next;
}

/* virtio-gpu.c */
""", "changes of the table")
patch("hw/display/virtio-gpu.c", """    QTAILQ_FOREACH(res, &g->reslist, next) {
        if (res->resource_id == resource_id) {
            return res;
        }
    }
    return NULL;
""", """    for (res = g->restable[resource_id % VIRTIO_GPU_TABLE]; res; res = res->table_next) {
        if (res->resource_id == resource_id) {
            return res;
        }
    }
    return NULL;
""", "search in the table")
for f, adds, removes in (("virtio-gpu.c", 3, 1), ("virtio-gpu-virgl.c", 3, 1), ("virtio-gpu-rutabaga.c", 3, 1)):
    p = root + "hw/display/" + f
    s = open(p, encoding="utf-8").read()
    s, n = re.subn(r"QTAILQ_INSERT_HEAD\(&g->reslist, ([^,]+), next\);", r"virtio_gpu_reslist_add(g, \1);", s)
    s, m = re.subn(r"QTAILQ_REMOVE\(&g->reslist, ([^,]+), next\);", r"virtio_gpu_reslist_remove(g, \1);", s)
    if (n, m) != (adds, removes):
        raise SystemExit("patch_qemu_mainloop: %s: found %d and %d changes of the list" % (f, n, m))
    open(p, "w", encoding="utf-8", newline="\n").write(s)
    print("patch_qemu_mainloop: %s OK" % f)

VIRGL = "hw/display/virtio-gpu-virgl.c"
s = open(root + VIRGL, encoding="utf-8").read()
i = s.index("static void virgl_cmd_submit_3d(")
j = s.index("\n}\n", i)
f = s[i:j]
for old, new in (("""    void *buf;
    size_t s;
""", """    void *buf;
    size_t s;
    bool unlocked;
"""), ("""    buf = g_malloc(cs.size);
    s = iov_to_buf(cmd->elem.out_sg, cmd->elem.out_num,
                   sizeof(cs), buf, cs.size);
    if (s != cs.size) {
""", """    unlocked = gpu_unlock();
    buf = g_malloc(cs.size);
    s = iov_to_buf(cmd->elem.out_sg, cmd->elem.out_num,
                   sizeof(cs), buf, cs.size);
    if (s != cs.size) {
"""), ("""out:
    g_free(buf);
""", """out:
    g_free(buf);
    gpu_lock(unlocked);
""")):
    if f.count(old.rstrip("\n")) != 1:
        raise SystemExit("patch_qemu_mainloop: virgl_cmd_submit_3d: found %d matches for:\n%s" % (f.count(old), old))
    f = f.replace(old.rstrip("\n"), new.rstrip("\n"))
s = s[:i] + f + s[j:]
open(root + VIRGL, "w", encoding="utf-8", newline="\n").write(s)
print("patch_qemu_mainloop: commands of a program OK")
