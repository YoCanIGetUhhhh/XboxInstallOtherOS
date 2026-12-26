/* qemu.dll "router": the package carries two engines, qemu_normal.dll and qemu_pgo.dll (built with profile-guided
   optimisation). The app talks to qemu.dll as always; on the first call this file loads the engine chosen in
   Settings (UWP_ENGINE=pgo or normal, set by the app before its first call) and passes every call on to it.
   No windows.h on purpose: only calls an Xbox app may use (LoadPackagedLibrary, GetProcAddress, GetEnvironmentVariableW). */
typedef unsigned short wchar16;
__declspec(dllimport) void *__stdcall LoadPackagedLibrary(const wchar16 *, unsigned long);
__declspec(dllimport) void *__stdcall GetProcAddress(void *, const char *);
__declspec(dllimport) unsigned long __stdcall GetEnvironmentVariableW(const wchar16 *, wchar16 *, unsigned long);

static void *eng;
static char eng_name[96] = "not loaded yet";

/* UWP_ENGINE = the engine file name without ".dll", e.g. qemu_pgo, qemu_1024, qemu_1120, qemu_normal. */
static void *try_load(const wchar16 *name, const char *label)
{
    wchar16 file[48];
    int i = 0;
    for (; name[i] && i < 40; i++) file[i] = name[i];
    file[i++] = '.'; file[i++] = 'd'; file[i++] = 'l'; file[i++] = 'l'; file[i] = 0;
    void *h = LoadPackagedLibrary(file, 0);
    if (h) {
        int k = 0;
        for (int n = 0; name[n] && k < 60; n++) eng_name[k++] = (char)name[n];
        eng_name[k++] = '.'; eng_name[k++] = 'd'; eng_name[k++] = 'l'; eng_name[k++] = 'l';
        for (int n = 0; label[n] && k < 94; n++) eng_name[k++] = label[n];
        eng_name[k] = 0;
    }
    return h;
}

static void *load(void)
{
    wchar16 v[40];
    if (eng) return eng;
    unsigned long n = GetEnvironmentVariableW((const wchar16 *)L"UWP_ENGINE", v, 40);
    int ok = n > 0 && n < 40;
    for (unsigned long i = 0; ok && i < n; i++)
        ok = (v[i] >= 'a' && v[i] <= 'z') || (v[i] >= '0' && v[i] <= '9') || v[i] == '_';
    if (ok) { v[n] = 0; if ((eng = try_load(v, ""))) return eng; }
    if ((eng = try_load((const wchar16 *)L"qemu_pgo", ok ? " (the chosen engine failed to load)" : ""))) return eng;
    if ((eng = try_load((const wchar16 *)L"qemu_normal", " (fallback)"))) return eng;
    { const char *m = "NONE (no engine could be loaded)"; int k = 0; while (m[k]) { eng_name[k] = m[k]; k++; } eng_name[k] = 0; }
    return (void *)0;
}

#define FWD(ret, name, params, args)                                         \
    __declspec(dllexport) ret name params                                    \
    {                                                                        \
        static ret (*f) params;                                              \
        if (!f) { void *e = load(); if (e) f = (ret (*) params)GetProcAddress(e, #name); } \
        return f ? f args : (ret)0;                                          \
    }
#define FWDV(name, params, args)                                             \
    __declspec(dllexport) void name params                                   \
    {                                                                        \
        static void (*f) params;                                             \
        if (!f) { void *e = load(); if (e) f = (void (*) params)GetProcAddress(e, #name); } \
        if (f) f args;                                                       \
    }

FWD(int, qemu_dll_ping, (void), ())
FWDV(qemu_dll_set_panel, (void *p), (p))
FWDV(qemu_dll_request_snapshot, (void), ())
FWD(int, qemu_dll_direct_info, (int *w, int *h), (w, h))
FWDV(qemu_dll_stop, (void), ())
FWD(int, qemu_dll_main, (const char *o, int c, char **v), (o, c, v))
FWD(int, qemu_dll_hmp, (const char *c, char *o, int cap, int t), (c, o, cap, t))
FWDV(qemu_dll_set_panel_size, (int w, int h, float sx, float sy), (w, h, sx, sy))
FWD(int, qemu_dll_attach_panel, (void), ())
FWD(int, qemu_dll_get_frame, (unsigned char *d, int cap, int *w, int *h, int *seq), (d, cap, w, h, seq))
FWDV(qemu_dll_key, (int k, int d), (k, d))
FWDV(qemu_dll_mouse, (int dx, int dy, int wh, int b), (dx, dy, wh, b))
FWDV(qemu_dll_abs, (int x, int y, int wh, int b), (x, y, wh, b))
FWDV(qemu_dll_pad, (int b, int lx, int ly, int rx, int ry, int lt, int rt, int hx, int hy), (b, lx, ly, rx, ry, lt, rt, hx, hy))
FWDV(qemu_dll_draw_pointer, (int on), (on))
FWD(unsigned long, qemu_dll_memtest_error, (void), ())
FWD(void *, qemu_dll_memtest_map, (const wchar16 *p, unsigned long long b), (p, b))
FWDV(qemu_dll_memtest_touch, (void *b, unsigned long long f0, unsigned long long t0), (b, f0, t0))
FWDV(qemu_dll_memtest_close, (void *b), (b))
FWDV(qemu_dll_sound_test, (void), ())
FWD(int, qemu_dll_crashlog_install, (const wchar16 *p), (p))
FWD(const char *, qemu_dll_build_info, (void), ())

__declspec(dllexport) const char *qemu_router_engine(void) { load(); return eng_name; }
