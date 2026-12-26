/* Memory for QEMU's code generator (the JIT buffer), done the way UWP/Xbox apps are allowed to.
   QEMU normally calls VirtualAlloc(... PAGE_EXECUTE_READWRITE), which an Xbox app may not do.
   Here we ask for read/write memory first, then switch it to read+write+execute.
   No windows.h on purpose (it would declare the blocked versions). */
#include <stdio.h>
#include <stddef.h>

__declspec(dllimport) void *__stdcall VirtualAllocFromApp(void *, size_t, unsigned long, unsigned long);
__declspec(dllimport) int __stdcall VirtualProtectFromApp(void *, size_t, unsigned long, unsigned long *);
__declspec(dllimport) unsigned long __stdcall GetLastError(void);
__declspec(dllimport) void __stdcall SetLastError(unsigned long);

#define MEM_COMMIT_RESERVE 0x3000
#define PAGE_READWRITE 0x04
#define PAGE_EXECUTE_READWRITE 0x40

void *uwp_jit_alloc(size_t size)
{
    unsigned long old = 0, err;
    void *p = VirtualAllocFromApp(NULL, size, MEM_COMMIT_RESERVE, PAGE_READWRITE);
    if (!p) {
        err = GetLastError();
        fprintf(stderr, "uwp_jit: VirtualAllocFromApp(%zu bytes) failed, error %lu\n", size, err);
        SetLastError(err);
        return NULL;
    }
    if (!VirtualProtectFromApp(p, size, PAGE_EXECUTE_READWRITE, &old)) {
        err = GetLastError();
        fprintf(stderr, "uwp_jit: making the %zu byte code buffer read+write+execute failed, error %lu\n", size, err);
        SetLastError(err);
        return NULL;
    }
    fprintf(stderr, "uwp_jit: code buffer of %zu bytes is ready (read+write+execute)\n", size);
    return p;
}

/* ---- Memory test (Settings > Memory test) ------------------------------------------------------------------
   Maps a big file from the app's storage into memory and touches it page by page, so the app can compare
   "app memory used" before and after. Only calls an Xbox app is allowed to make (CreateFile2,
   CreateFileMappingFromApp, MapViewOfFileFromApp). Three steps from C#: map, touch (in slices), close. */
__declspec(dllimport) void *__stdcall CreateFile2(const unsigned short *, unsigned long, unsigned long, unsigned long, void *);
__declspec(dllimport) void *__stdcall CreateFileMappingFromApp(void *, void *, unsigned long, unsigned long long, const unsigned short *);
__declspec(dllimport) void *__stdcall MapViewOfFileFromApp(void *, unsigned long, unsigned long long, size_t);
__declspec(dllimport) int __stdcall UnmapViewOfFile(const void *);
__declspec(dllimport) int __stdcall CloseHandle(void *);

static void *mt_file = (void *)-1;
static void *mt_map = NULL;
static unsigned long mt_err = 0;

__declspec(dllexport) unsigned long qemu_dll_memtest_error(void) { return mt_err; }

/* Returns the start of the mapped view, or NULL (then qemu_dll_memtest_error() says why). */
__declspec(dllexport) void *qemu_dll_memtest_map(const unsigned short *path, unsigned long long bytes)
{
    void *view;
    mt_err = 0;
    mt_file = CreateFile2(path, 0xC0000000 /* read+write */, 0, 3 /* OPEN_EXISTING */, NULL);
    if (mt_file == (void *)-1) { mt_err = GetLastError(); mt_file = (void *)-1; return NULL; }
    mt_map = CreateFileMappingFromApp(mt_file, NULL, 0x04 /* PAGE_READWRITE */, bytes, NULL);
    if (!mt_map) { mt_err = GetLastError(); CloseHandle(mt_file); mt_file = (void *)-1; return NULL; }
    view = MapViewOfFileFromApp(mt_map, 0x02 /* FILE_MAP_WRITE */, 0, (size_t)bytes);
    if (!view) { mt_err = GetLastError(); CloseHandle(mt_map); CloseHandle(mt_file); mt_map = NULL; mt_file = (void *)-1; return NULL; }
    return view;
}

/* Writes one byte in every 4 KB page from from_mb to to_mb, so Windows really has to back them. */
__declspec(dllexport) void qemu_dll_memtest_touch(void *base, unsigned long long from_mb, unsigned long long to_mb)
{
    volatile unsigned char *p = (volatile unsigned char *)base;
    unsigned long long off = from_mb << 20, end = to_mb << 20;
    for (; off < end; off += 4096) {
        p[off] = (unsigned char)(off >> 12);
    }
}

__declspec(dllexport) void qemu_dll_memtest_close(void *base)
{
    if (base) UnmapViewOfFile(base);
    if (mt_map) CloseHandle(mt_map);
    if (mt_file != (void *)-1) CloseHandle(mt_file);
    mt_map = NULL;
    mt_file = (void *)-1;
}

/* ---- Crash logger (Settings > Capture everything) ---------------------------------------------------------
   Writes a line to a text file the moment something fatal happens inside the app (bad memory access, illegal
   instruction, stack overflow, abort), before Windows closes it. Looks at the problem only; it never changes
   what happens next (the handler returns "keep looking"). Calls used: AddVectoredExceptionHandler, CreateFile2,
   WriteFile, GetCurrentThreadId, GetTickCount64 - all allowed in an Xbox app. */
#include <signal.h>
#include <string.h>
extern char __ImageBase;
__declspec(dllimport) void *__stdcall AddVectoredExceptionHandler(unsigned long, long (__stdcall *)(void *));
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, unsigned long, unsigned long *, void *);
__declspec(dllimport) unsigned long __stdcall GetCurrentThreadId(void);
__declspec(dllimport) unsigned long long __stdcall GetTickCount64(void);

static void *cl_file = (void *)-1;
static int cl_count = 0;

static void cl_write(const char *s)
{
    unsigned long n = 0;
    if (cl_file != (void *)-1) WriteFile(cl_file, s, (unsigned long)strlen(s), &n, NULL);
}

static long __stdcall cl_handler(void *info)
{
    struct rec { unsigned long code, flags; struct rec *next; void *addr; unsigned long nparams; unsigned long long p[15]; };
    struct rec *r = *(struct rec **)info;
    char buf[400];
    unsigned long c = r->code;
    if (c != 0xC0000005UL && c != 0xC000001DUL && c != 0xC0000094UL && c != 0xC00000FDUL && c != 0xC0000374UL &&
        c != 0xC0000096UL && c != 0xC000008CUL && c != 0x80000003UL && c != 0xC0000025UL && c != 0xC0000420UL)
        return 0;   /* ordinary exceptions many programs use on purpose: ignore */
    if (cl_count++ >= 40) return 0;
    snprintf(buf, sizeof buf, "[crash logger] +%llu ms  thread %lu  exception 0x%08lX at %p (qemu.dll+0x%llX)",
             GetTickCount64(), GetCurrentThreadId(), c, r->addr,
             (unsigned long long)((char *)r->addr - &__ImageBase));
    cl_write(buf);
    if (c == 0xC0000005UL && r->nparams >= 2)
        snprintf(buf, sizeof buf, "  %s address 0x%llX", r->p[0] == 0 ? "read of" : (r->p[0] == 1 ? "write to" : "execute at"), r->p[1]);
    else buf[0] = 0;
    cl_write(buf);
    cl_write("\r\n");
    return 0;   /* EXCEPTION_CONTINUE_SEARCH */
}

static void cl_abort(int sig)
{
    char buf[120];
    snprintf(buf, sizeof buf, "[crash logger] +%llu ms  thread %lu  signal %d (abort or illegal operation in the C runtime)\r\n",
             GetTickCount64(), GetCurrentThreadId(), sig);
    cl_write(buf);
}

/* Returns 1 when the logger is on. Safe to call more than once. */
__declspec(dllexport) int qemu_dll_crashlog_install(const unsigned short *path)
{
    if (cl_file != (void *)-1) return 1;
    cl_file = CreateFile2(path, 0x00100004 /* SYNCHRONIZE + append data */, 3 /* share read+write */, 4 /* OPEN_ALWAYS */, NULL);
    if (cl_file == (void *)-1) return 0;
    AddVectoredExceptionHandler(1, cl_handler);
    signal(SIGABRT, cl_abort);
    cl_write("[crash logger] on\r\n");
    return 1;
}

/* ---- CPU pinning (Settings > Pin CPUs to cores) -----------------------------------------------------------
   With UWP_PIN_CPUS=1 each emulated CPU thread is kept on its own core (one logical CPU per physical core first),
   using CPU Sets, the API games use on Xbox. The list Windows reports is printed once, for the log. */
__declspec(dllimport) int __stdcall GetSystemCpuSetInformation(void *, unsigned long, unsigned long *, void *, unsigned long);
__declspec(dllimport) int __stdcall SetThreadSelectedCpuSets(void *, const unsigned long *, unsigned long);
__declspec(dllimport) void *__stdcall GetCurrentThread(void);
__declspec(dllimport) void *__stdcall GetCurrentProcess(void);
#include <stdlib.h>

static volatile int pin_state;          /* 0 = not read, 1 = reading, 2 = ready */
static unsigned long pin_ids[64];
static int pin_count;

static void pin_read_sets(void)
{
    static unsigned char buf[16384];
    unsigned long len = 0, ids_core[64], ids_rest[64];
    unsigned char seen[256] = {0};
    int nc = 0, nr = 0;
    char line[1600];
    int pos = 0;
    if (!GetSystemCpuSetInformation(buf, sizeof buf, &len, GetCurrentProcess(), 0)) {
        fprintf(stderr, "uwp_pin: Windows did not give the CPU list (error %lu)\n", GetLastError());
        return;
    }
    pos += snprintf(line + pos, sizeof line - pos, "uwp_pin: CPU sets (id/core/flags):");
    for (unsigned long off = 0; off + 20 <= len; ) {
        unsigned long size = *(unsigned long *)(buf + off), type = *(unsigned long *)(buf + off + 4);
        if (size < 20) break;
        if (type == 0) {
            unsigned long id = *(unsigned long *)(buf + off + 8);
            unsigned char core = buf[off + 15], flags = buf[off + 19];
            if (pos < (int)sizeof line - 24) pos += snprintf(line + pos, sizeof line - pos, " %lu/%u/%u", id, core, flags);
            int parked = flags & 1, taken = (flags & 2) && !(flags & 4);
            if (!parked && !taken) {
                if (!seen[core] && nc < 64) { seen[core] = 1; ids_core[nc++] = id; }
                else if (nr < 64) ids_rest[nr++] = id;
            }
        }
        off += size;
    }
    fprintf(stderr, "%s\n", line);
    for (int i = 0; i < nc && pin_count < 64; i++) pin_ids[pin_count++] = ids_core[i];
    for (int i = 0; i < nr && pin_count < 64; i++) pin_ids[pin_count++] = ids_rest[i];
}

/* Reads a setting the app put in the environment (SetEnvironmentVariable; the C runtime's getenv may not see it). */
__declspec(dllimport) unsigned long __stdcall GetEnvironmentVariableW(const unsigned short *, unsigned short *, unsigned long);
int uwp_env(const char *name, char *out, int cap)
{
    unsigned short wname[64], wval[600];
    int i;
    for (i = 0; name[i] && i < 63; i++) wname[i] = (unsigned char)name[i];
    wname[i] = 0;
    unsigned long n = GetEnvironmentVariableW(wname, wval, 600);
    if (n == 0 || n >= 600 || cap <= 0) { if (cap > 0) out[0] = 0; return 0; }
    for (i = 0; i < (int)n && i < cap - 1; i++) out[i] = wval[i] < 128 ? (char)wval[i] : '_';
    out[i] = 0;
    return i;
}

void uwp_pin_vcpu(int index)
{
    char e[8];
    if (!uwp_env("UWP_PIN_CPUS", e, sizeof e) || e[0] != '1') return;
    if (__sync_bool_compare_and_swap(&pin_state, 0, 1)) { pin_read_sets(); __sync_synchronize(); pin_state = 2; }
    while (pin_state != 2) { }
    if (pin_count <= 0) { fprintf(stderr, "uwp_pin: no CPU sets to pin to, vCPU %d left to Windows\n", index); return; }
    unsigned long id = pin_ids[index % pin_count];
    int ok = SetThreadSelectedCpuSets(GetCurrentThread(), &id, 1);
    fprintf(stderr, "uwp_pin: vCPU %d -> CPU set %lu: %s\n", index, id, ok ? "pinned" : "refused");
}

/* Which engine this DLL is (normal or PGO), for the log. */
#ifndef UWP_FLAVOR
#define UWP_FLAVOR "normal"
#endif
__declspec(dllexport) const char *qemu_dll_build_info(void) { return "QEMU engine: " UWP_FLAVOR; }

/* ---- GPU timing (Settings > Capture everything) ----------------------------------------------------------
   With UWP_GPU_TIMING=1, QEMU's graphics steps are timed and summed; every 5 seconds one line goes to QEMU's
   messages. Kinds: 0 command submit, 1 fence wait (guest asks "is this drawing done?" until the answer),
   2 fence poll, 3 screen copy (GPU picture copied to memory), 4 direct present, 5 main loop busy, 6 main loop idle. */
__declspec(dllimport) int __stdcall QueryPerformanceCounter(long long *);
__declspec(dllimport) int __stdcall QueryPerformanceFrequency(long long *);
static int gt_on = -1;
static long long gt_freq = 1;
static volatile long long gt_cnt[7], gt_tot[7], gt_max[7], gt_last;
static long long gt_fence_t[256];
static long long gt_loop_before, gt_loop_after;

static long long gt_qpc(void) { long long t; QueryPerformanceCounter(&t); return t; }

long long uwp_gt_now(void)
{
    if (gt_on < 0) {
        char e[8];
        QueryPerformanceFrequency(&gt_freq);
        gt_on = uwp_env("UWP_GPU_TIMING", e, sizeof e) && e[0] == '1';
        if (gt_on) fprintf(stderr, "gputime: GPU timing on (one summary line every 5 s)\n");
    }
    return gt_on ? gt_qpc() : 0;
}

static void gt_report(long long now)
{
    long long last = gt_last;
    if (last == 0) { __sync_bool_compare_and_swap(&gt_last, 0, now); return; }
    if (now - last < 5 * gt_freq || !__sync_bool_compare_and_swap(&gt_last, last, now)) return;
    long long c[7], t[7], m[7];
    for (int k = 0; k < 7; k++) {
        c[k] = __sync_lock_test_and_set(&gt_cnt[k], 0);
        t[k] = __sync_lock_test_and_set(&gt_tot[k], 0) / 1000;   /* ms */
        m[k] = __sync_lock_test_and_set(&gt_max[k], 0) / 1000;
    }
    long long busy = t[5], idle = t[6];
    if (c[0] + c[1] + c[3] + c[4] == 0 && m[5] < 100) return;   /* nothing graphical and no long stall: skip */
    fprintf(stderr, "gputime: submit %lldx %lldms max %lld | fence %lldx avg %lldms max %lld | poll %lldx %lldms max %lld"
                    " | copy %lldx %lldms max %lld | present %lldx %lldms max %lld | main loop busy %lld%% longest %lldms\n",
            c[0], t[0], m[0], c[1], c[1] ? t[1] / c[1] : 0, m[1], c[2], t[2], m[2],
            c[3], t[3], m[3], c[4], t[4], m[4], busy + idle > 0 ? busy * 100 / (busy + idle) : 0, m[5]);
}

static void gt_record(int kind, long long us)
{
    __sync_add_and_fetch(&gt_cnt[kind], 1);
    __sync_add_and_fetch(&gt_tot[kind], us);
    for (long long old = gt_max[kind]; us > old; old = gt_max[kind])
        if (__sync_bool_compare_and_swap(&gt_max[kind], old, us)) break;
}

void uwp_gt_add(int kind, long long t0)
{
    if (!t0 || kind < 0 || kind > 6) return;
    long long now = gt_qpc();
    gt_record(kind, (now - t0) * 1000000 / gt_freq);
    gt_report(now);
}

void uwp_gt_fence_create(unsigned int id) { if (uwp_gt_now()) gt_fence_t[id & 255] = gt_qpc(); }

void uwp_gt_fence_done(unsigned int id)
{
    long long t0 = gt_fence_t[id & 255];
    if (!t0 || !gt_on) return;
    gt_fence_t[id & 255] = 0;
    uwp_gt_add(1, t0);
}

void uwp_gt_loop(int after)
{
    if (!uwp_gt_now()) return;
    long long now = gt_qpc();
    if (after) { if (gt_loop_before) gt_record(6, (now - gt_loop_before) * 1000000 / gt_freq); gt_loop_after = now; }
    else { if (gt_loop_after) gt_record(5, (now - gt_loop_after) * 1000000 / gt_freq); gt_loop_before = now; gt_report(now); }
}
