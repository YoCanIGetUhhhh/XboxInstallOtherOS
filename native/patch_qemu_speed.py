"""Speed: QEMU's virtual CPU threads ("CPU n/TCG") run at AboveNormal priority, so the Xbox schedules them ahead of
other background work. The app sets QEMU's main loop to the same level (Highest in GPU mode), so it is never behind them.
Run from the folder that contains qemu-src."""
import sys

p = "qemu-src/util/qemu-thread-win32.c"
t = open(p, encoding="utf-8").read()
candidates = [
    # QEMU 10
    ("""    if (name_threads && name && !set_thread_description(hThread, name)) {
        fprintf(stderr, "qemu: failed to set thread description: %s\\n", name);
    }
    CloseHandle(hThread);""",
     """    if (name_threads && name && !set_thread_description(hThread, name)) {
        fprintf(stderr, "qemu: failed to set thread description: %s\\n", name);
    }
    if (name && strstr(name, "/TCG")) {
        SetThreadPriority(hThread, THREAD_PRIORITY_ABOVE_NORMAL);
    }
    CloseHandle(hThread);"""),
    # QEMU 11
    ("""    CloseHandle(hThread);

    thread->data = data;""",
     """    if (name && strstr(name, "/TCG")) {
        SetThreadPriority(hThread, THREAD_PRIORITY_ABOVE_NORMAL);
    }
    CloseHandle(hThread);

    thread->data = data;"""),
]
hits = [(a, b) for a, b in candidates if t.count(a) == 1]
if len(hits) < 1:
    sys.exit("PATCH FAILED (thread priority): no matching variant")
t = t.replace(hits[0][0], hits[0][1])
open(p, "w", encoding="utf-8", newline="\n").write(t)
print("QEMU speed patch applied (virtual CPU threads AboveNormal)")
