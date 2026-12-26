"""Build #49 engine extras, applied to qemu-src after the other patches:
   1. Shader cache: ANGLE's compiled shaders/programs are kept in files (EGL_ANDROID_blob_cache), so the slow
      translation to Direct3D happens once instead of on every Linux start. Folder comes from UWP_SHADER_CACHE.
   2. CPU pinning: each emulated CPU thread can be kept on its own Xbox core (UWP_PIN_CPUS=1, see uwp_jit.c)."""
import sys

def patch(path, old, new, what):
    s = open(path).read()
    if s.count(old) != 1:
        raise SystemExit("patch_qemu_extras: could not find %s in %s (found %d)" % (what, path, s.count(old)))
    open(path, "w").write(s.replace(old, new, 1))
    print("patch_qemu_extras: %s OK" % what)

BLOB = r'''
/* ---- UWP: shader cache (EGL_ANDROID_blob_cache) --------------------------------------------------------
   ANGLE hands us compiled shaders/programs as key -> value blobs; we keep each in one small file. */
static char uwp_bc_dir[512];
static volatile long uwp_bc_hits, uwp_bc_misses, uwp_bc_stores, uwp_bc_tmp;

static unsigned long long uwp_bc_hash(const void *key, ptrdiff_t n)
{
    const unsigned char *p = key;
    unsigned long long h = 1469598103934665603ULL;
    for (ptrdiff_t i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ULL; }
    return h;
}

static void uwp_bc_path(char *out, size_t cap, const void *key, ptrdiff_t n)
{
    snprintf(out, cap, "%s/%016llx_%lld.bin", uwp_bc_dir, uwp_bc_hash(key, n), (long long)n);
}

static void uwp_bc_set(const void *key, ptrdiff_t ks, const void *val, ptrdiff_t vs)
{
    char p[640], t[680];
    long long k64 = ks, v64 = vs;
    FILE *f;
    if (ks <= 0 || vs <= 0) return;
    uwp_bc_path(p, sizeof p, key, ks);
    snprintf(t, sizeof t, "%s.tmp%ld", p, __sync_add_and_fetch(&uwp_bc_tmp, 1));
    f = fopen(t, "wb");
    if (!f) return;
    if (fwrite(&k64, 8, 1, f) != 1 || fwrite(key, 1, ks, f) != (size_t)ks ||
        fwrite(&v64, 8, 1, f) != 1 || fwrite(val, 1, vs, f) != (size_t)vs) {
        fclose(f); remove(t); return;
    }
    fclose(f);
    remove(p);
    if (rename(t, p) != 0) { remove(t); return; }
    long n = __sync_add_and_fetch(&uwp_bc_stores, 1);
    if (n == 1 || n % 100 == 0) fprintf(stderr, "egl: shader cache: %ld new shaders saved this run\n", n);
}

static ptrdiff_t uwp_bc_get(const void *key, ptrdiff_t ks, void *val, ptrdiff_t vs)
{
    char p[640];
    long long k64 = 0, v64 = 0;
    unsigned char *kb;
    FILE *f;
    if (ks <= 0) return 0;
    uwp_bc_path(p, sizeof p, key, ks);
    f = fopen(p, "rb");
    if (!f) { __sync_add_and_fetch(&uwp_bc_misses, 1); return 0; }
    kb = malloc(ks);
    if (!kb || fread(&k64, 8, 1, f) != 1 || k64 != ks || fread(kb, 1, ks, f) != (size_t)ks ||
        memcmp(kb, key, ks) != 0 || fread(&v64, 8, 1, f) != 1 || v64 <= 0) {
        free(kb); fclose(f); __sync_add_and_fetch(&uwp_bc_misses, 1); return 0;
    }
    free(kb);
    if (val && vs >= v64) {
        if (fread(val, 1, v64, f) != (size_t)v64) { fclose(f); return 0; }
        long n = __sync_add_and_fetch(&uwp_bc_hits, 1);
        if (n == 1 || n % 100 == 0) fprintf(stderr, "egl: shader cache: %ld shaders reused this run\n", n);
    }
    fclose(f);
    return (ptrdiff_t)v64;
}

int uwp_env(const char *name, char *out, int cap);
static void uwp_egl_blob_cache(EGLDisplay d)
{
    static char dirbuf[512];
    const char *dir = uwp_env("UWP_SHADER_CACHE", dirbuf, sizeof dirbuf) ? dirbuf : NULL;
    const char *ext;
    void (*setfuncs)(EGLDisplay, void *, void *);
    if (!dir || !*dir) { fprintf(stderr, "egl: shader cache off\n"); return; }
    ext = eglQueryString(d, EGL_EXTENSIONS);
    if (!ext || !strstr(ext, "EGL_ANDROID_blob_cache")) {
        fprintf(stderr, "egl: shader cache not supported by this ANGLE\n");
        return;
    }
    setfuncs = (void (*)(EGLDisplay, void *, void *))eglGetProcAddress("eglSetBlobCacheFuncsANDROID");
    if (!setfuncs) { fprintf(stderr, "egl: shader cache: eglSetBlobCacheFuncsANDROID missing\n"); return; }
    snprintf(uwp_bc_dir, sizeof uwp_bc_dir, "%s", dir);
    setfuncs(d, (void *)uwp_bc_set, (void *)uwp_bc_get);
    fprintf(stderr, "egl: shader cache on (%s)\n", dir);
}

static int qemu_egl_init_dpy('''

patch("qemu-src/ui/egl-helpers.c", "\nstatic int qemu_egl_init_dpy(", BLOB, "shader cache functions")
patch("qemu-src/ui/egl-helpers.c",
      '''        error_report("egl: eglInitialize failed: %s", qemu_egl_get_error_string());
        return -1;
    }
''',
      '''        error_report("egl: eglInitialize failed: %s", qemu_egl_get_error_string());
        return -1;
    }
    uwp_egl_blob_cache(qemu_egl_display);
''', "shader cache hook after eglInitialize")

patch("qemu-src/accel/tcg/tcg-accel-ops-mttcg.c",
      "static void *mttcg_cpu_thread_fn(void *arg)\n{",
      "void uwp_pin_vcpu(int index);\nstatic void *mttcg_cpu_thread_fn(void *arg)\n{", "pinning declaration")
patch("qemu-src/accel/tcg/tcg-accel-ops-mttcg.c",
      "    rcu_register_thread();\n    force_rcu.notifier.notify = mttcg_force_rcu;",
      "    rcu_register_thread();\n    uwp_pin_vcpu(cpu->cpu_index);\n    force_rcu.notifier.notify = mttcg_force_rcu;", "pinning call in the vCPU thread")

# 3. util/oslib-win32.c uses mingw's __try1/__except1, an inline-asm block with a fixed label (.l_endw). The PGO
#    rebuild may copy that block (tail duplication), which defines the label twice and fails the build. Move it
#    into its own small function that the optimiser is told not to copy or inline.
patch("qemu-src/util/oslib-win32.c",
      '''    __try1(win32_close_exception_handler) {
        /*
         * close() returns EBADF since we PROTECT_FROM_CLOSE the underlying
         * handle, but the FD is actually freed
         */
        if (close(fd) < 0 && errno != EBADF) {
            return -1;
        }
    }
    __except1 {
    }
''',
      '''    if (uwp_protected_close(fd) < 0) {
        return -1;
    }
''', "protected close moved out (PGO-safe)")
patch("qemu-src/util/oslib-win32.c",
      "\nint qemu_close_socket_osfhandle(int fd)\n",
      '''
static int __attribute__((noinline, noclone, optimize("no-tracer", "no-unroll-loops", "no-peel-loops", "no-reorder-blocks-and-partition")))
uwp_protected_close(int fd)
{
    int r = 0;
    __try1(win32_close_exception_handler) {
        /* close() returns EBADF since we PROTECT_FROM_CLOSE the underlying handle, but the FD is actually freed */
        if (close(fd) < 0 && errno != EBADF) {
            r = -1;
        }
    }
    __except1 {
    }
    return r;
}

int qemu_close_socket_osfhandle(int fd)
''', "protected close helper")

# 4. GPU timing (only active when the app sets UWP_GPU_TIMING=1, i.e. Capture everything is on): how long the
#    graphics steps take, summed every 5 seconds into one line of QEMU's messages. See uwp_gt_* in uwp_jit.c.
GT_DECL = "\nlong long uwp_gt_now(void);\nvoid uwp_gt_add(int kind, long long t0);\nvoid uwp_gt_fence_create(unsigned int id);\nvoid uwp_gt_fence_done(unsigned int id);\n"
patch("qemu-src/hw/display/virtio-gpu-virgl.c", "#include <virglrenderer.h>\n", "#include <virglrenderer.h>\n" + GT_DECL, "GPU timing declarations (virgl)")
patch("qemu-src/hw/display/virtio-gpu-virgl.c",
      "    virgl_renderer_submit_cmd(buf, cs.hdr.ctx_id, cs.size / 4);\n",
      "    { long long _gt = uwp_gt_now(); virgl_renderer_submit_cmd(buf, cs.hdr.ctx_id, cs.size / 4); uwp_gt_add(0, _gt); }\n",
      "GPU timing: command submit")
def patch_any(path, variants, what):
    """Like patch(), for code that differs between QEMU versions: uses the first variant found exactly once."""
    s = open(path).read()
    for old, new in variants:
        if s.count(old) == 1:
            open(path, "w").write(s.replace(old, new, 1))
            print("patch_qemu_extras: %s OK" % what)
            return
    raise SystemExit("patch_qemu_extras: could not find %s in %s (no variant matched)" % (what, path))

patch_any("qemu-src/hw/display/virtio-gpu-virgl.c", [
      ("    virgl_renderer_create_fence(cmd->cmd_hdr.fence_id, cmd->cmd_hdr.type);\n}",      # QEMU 10.x
       "    uwp_gt_fence_create((unsigned int)cmd->cmd_hdr.fence_id);\n    virgl_renderer_create_fence(cmd->cmd_hdr.fence_id, cmd->cmd_hdr.type);\n}"),
      ("    ret = virgl_renderer_create_fence(cmd->cmd_hdr.fence_id, 0);\n",                   # QEMU 11.x
       "    uwp_gt_fence_create((unsigned int)cmd->cmd_hdr.fence_id);\n    ret = virgl_renderer_create_fence(cmd->cmd_hdr.fence_id, 0);\n"),
  ], "GPU timing: fence start")
patch("qemu-src/hw/display/virtio-gpu-virgl.c",
      "static void virgl_write_fence(void *opaque, uint32_t fence)\n{\n    VirtIOGPU *g = opaque;\n    struct virtio_gpu_ctrl_command *cmd, *tmp;\n",
      "static void virgl_write_fence(void *opaque, uint32_t fence)\n{\n    VirtIOGPU *g = opaque;\n    struct virtio_gpu_ctrl_command *cmd, *tmp;\n    uwp_gt_fence_done(fence);\n",
      "GPU timing: fence done")
patch("qemu-src/hw/display/virtio-gpu-virgl.c",
      "    virgl_renderer_poll();\n    virtio_gpu_process_cmdq(g);",
      "    { long long _gt = uwp_gt_now(); virgl_renderer_poll(); uwp_gt_add(2, _gt); }\n    virtio_gpu_process_cmdq(g);",
      "GPU timing: fence poll")
patch("qemu-src/ui/egl-headless.c", "\nstatic void egl_refresh(DisplayChangeListener *dcl)\n", GT_DECL + "\nstatic void egl_refresh(DisplayChangeListener *dcl)\n", "GPU timing declarations (screen)")
patch_any("qemu-src/ui/egl-headless.c", [
      ("    if (uwp_present(&edpy->blit_fb)) {\n        gpu_lock(unlocked);\n        return;\n    }\n    egl_fb_read(edpy->ds, &edpy->blit_fb);\n",
       "    { long long _gt = uwp_gt_now(); bool _p = uwp_present(&edpy->blit_fb); if (_p) { uwp_gt_add(4, _gt); gpu_lock(unlocked); return; } }\n"
       "    { long long _gt = uwp_gt_now(); egl_fb_read(edpy->ds, &edpy->blit_fb); uwp_gt_add(3, _gt); }\n"),
      ("    if (uwp_present(&edpy->blit_fb)) {\n        return;\n    }\n    egl_fb_read(edpy->ds, &edpy->blit_fb);\n",
       "    { long long _gt = uwp_gt_now(); bool _p = uwp_present(&edpy->blit_fb); if (_p) { uwp_gt_add(4, _gt); return; } }\n"
       "    { long long _gt = uwp_gt_now(); egl_fb_read(edpy->ds, &edpy->blit_fb); uwp_gt_add(3, _gt); }\n"),
  ], "GPU timing: screen copy / direct present")
patch("qemu-src/util/main-loop.c", "\nvoid main_loop_wait(int nonblocking)\n", "\nvoid uwp_gt_loop(int after);\nvoid main_loop_wait(int nonblocking)\n", "GPU timing declaration (main loop)")
patch("qemu-src/util/main-loop.c",
      "    ret = os_host_main_loop_wait(timeout_ns);\n    mlpoll.state",
      "    uwp_gt_loop(0);\n    ret = os_host_main_loop_wait(timeout_ns);\n    uwp_gt_loop(1);\n    mlpoll.state",
      "GPU timing: main loop busy time")

# 5. The virtual monitor asks for 60 pictures per second instead of 75: a TV shows no more, and Linux draws fewer in vain.
patch("qemu-src/hw/display/edid-generate.c",
      "info->refresh_rate ? info->refresh_rate : 75000;",
      "info->refresh_rate ? info->refresh_rate : 60000;",
      "60 Hz monitor")
