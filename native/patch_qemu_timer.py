"""Exact timers on Windows, applied to qemu-src after patch_qemu_extras.py (all engines).

A wait with a time limit ends with one of the ticks of Windows' clock: that is 1 ms if the system grants it, and 15.6 ms if
not, and QEMU rounds the limit up to a whole millisecond first. Every timer of the virtual machine depends on this: the
programs that show 30 or 60 pictures per second, sound, and the clock tick of Linux itself.
Now a high resolution timer (Windows 10 1803 and later) is one more thing that the main loop waits for. The first wait also
measures both ways and writes one line to the log."""

def patch(path, old, new, what):
    s = open(path).read()
    if s.count(old) != 1:
        raise SystemExit("patch_qemu_timer: could not find %s in %s (found %d)" % (what, path, s.count(old)))
    open(path, "w").write(s.replace(old, new, 1))
    print("patch_qemu_timer: %s OK" % what)

p = "qemu-src/util/main-loop.c"
patch(p, "/***********************************************************/\n/* Wait objects support */\n", r'''/***********************************************************/
/* UWP: exact timers, see native/patch_qemu_timer.py */
static HANDLE uwp_timer;

static void uwp_timer_init(void)
{
    LARGE_INTEGER freq, a, b, due = { .QuadPart = -10000 };
    int64_t tick = 0, exact = 0;
    const int n = 4;
    wchar_t off[8];

    /* UWP_TIMER=0: as before.  getenv() does not see what the program has set after its start. */
    if (GetEnvironmentVariableW(L"UWP_TIMER", off, ARRAY_SIZE(off)) != 1 || off[0] != L'0') {
        /* CREATE_WAITABLE_TIMER_HIGH_RESOLUTION */
        uwp_timer = CreateWaitableTimerExW(NULL, NULL, 2, TIMER_ALL_ACCESS);
    }
    QueryPerformanceFrequency(&freq);
    for (int i = 0; i < n; i++) {
        QueryPerformanceCounter(&a);
        Sleep(1);
        QueryPerformanceCounter(&b);
        tick += b.QuadPart - a.QuadPart;
        if (uwp_timer) {
            QueryPerformanceCounter(&a);
            if (!SetWaitableTimer(uwp_timer, &due, 0, NULL, NULL, FALSE) ||
                WaitForSingleObject(uwp_timer, 100) != WAIT_OBJECT_0) {
                CloseHandle(uwp_timer);
                uwp_timer = NULL;
            }
            QueryPerformanceCounter(&b);
            exact += b.QuadPart - a.QuadPart;
        }
    }
    if (uwp_timer) {
        fprintf(stderr, "timers: 1 ms takes %.2f ms with the exact timer, %.2f ms without it\n",
                1000.0 * exact / freq.QuadPart / n, 1000.0 * tick / freq.QuadPart / n);
    } else {
        fprintf(stderr, "timers: 1 ms takes %.2f ms, there is no exact timer\n", 1000.0 * tick / freq.QuadPart / n);
    }
    fflush(stderr);
}

/* Wait for the timer as well.  Returns the time limit for the normal way, which only matters if the timer does not come. */
static int64_t uwp_timer_add(GPollFD *fds, int *n, int64_t timeout)
{
    static bool started;
    LARGE_INTEGER due;

    if (!started) {
        started = true;
        uwp_timer_init();
    }
    if (!uwp_timer || timeout <= 0 || timeout > NANOSECONDS_PER_SECOND || *n >= MAXIMUM_WAIT_OBJECTS - 1) {
        return timeout;
    }
    due.QuadPart = -MAX(timeout / 100, 1);
    if (!SetWaitableTimer(uwp_timer, &due, 0, NULL, NULL, FALSE)) {
        return timeout;
    }
    fds[*n].fd = (DWORD_PTR)uwp_timer;
    fds[*n].events = G_IO_IN;
    fds[*n].revents = 0;
    ++*n;
    return timeout + 20 * SCALE_MS;
}

/***********************************************************/
/* Wait objects support */
''', "exact timers")
patch(p, "    g_poll_ret = qemu_poll_ns(poll_fds, n_poll_fds + w->num, poll_timeout_ns);\n",
      "    n_all = n_poll_fds + w->num;\n    poll_timeout_ns = uwp_timer_add(poll_fds, &n_all, poll_timeout_ns);\n"
      "    g_poll_ret = qemu_poll_ns(poll_fds, n_all, poll_timeout_ns);\n", "the wait of the main loop")
patch(p, "    int g_poll_ret, ret, i, n_poll_fds;\n    PollingEntry *pe;\n    WaitObjects *w = &wait_objects;\n",
      "    int g_poll_ret, ret, i, n_poll_fds, n_all;\n    PollingEntry *pe;\n    WaitObjects *w = &wait_objects;\n", "its variables")
