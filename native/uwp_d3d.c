/* The screen buffer (a DXGI swap chain) that the app shows in its SwapChainPanel. Two users:

   GPU direct (uwp_d3d_*): made with the Direct3D 11 device that the graphics library (ANGLE) already uses. QEMU draws
   into its back buffer through ANGLE.

   Fast screen (uwp_soft_*): for the screen modes without the virtual graphics chip. The picture comes from memory, with a
   Direct3D 11 device of its own. The buffer has the size of the virtual screen, and Windows scales it to the TV.

   The app attaches the swap chain to the panel from its own screen thread (qemu_dll_attach_panel). */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11_1.h>
#include <dxgi1_4.h>
#include <stdio.h>

static const IID UWP_IID_IDXGIDevice    = {0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}};
static const IID UWP_IID_IDXGIDevice1   = {0x77db970f, 0x6276, 0x48ba, {0xba, 0x28, 0x07, 0x01, 0x43, 0xb4, 0x39, 0x2c}};
static const IID UWP_IID_IDXGIFactory2  = {0x50c83a1c, 0xe072, 0x4c48, {0x87, 0xb0, 0x36, 0x30, 0xfa, 0x36, 0xa6, 0xd0}};
static const IID UWP_IID_ID3D11Texture2D = {0x6f15aaf2, 0xd208, 0x4e89, {0x9a, 0xb4, 0x48, 0x95, 0x35, 0xd3, 0x4f, 0x9c}};
static const IID UWP_IID_IDXGIResource1 = {0x30961379, 0x4609, 0x4a41, {0x99, 0x8e, 0x54, 0xfe, 0x56, 0x7e, 0xe0, 0xc1}};
static const IID UWP_IID_IDXGIKeyedMutex = {0x9d8e1289, 0xd7b3, 0x465f, {0x81, 0x26, 0x25, 0x0e, 0x34, 0x9a, 0xf8, 0x5d}};
static const IID UWP_IID_ID3D11Device1  = {0xa04bfb29, 0x08ef, 0x43d6, {0xa4, 0x9c, 0xa9, 0xbd, 0xbd, 0xcb, 0xe6, 0x86}};
static const IID UWP_IID_IDXGIAdapter3  = {0x645967a4, 0x1392, 0x4310, {0xa7, 0x98, 0x80, 0x53, 0xce, 0x3e, 0x93, 0xfd}};
static const IID UWP_IID_IDXGISwapChain2 = {0xa8be2ac4, 0x199f, 0x4946, {0xb3, 0x31, 0x79, 0x59, 0x9f, 0xb9, 0x8d, 0xe7}};
static const IID UWP_IID_ISwapChainPanelNative = {0xf92f19d2, 0x3ade, 0x45a6, {0xa2, 0x0c, 0xf6, 0xf1, 0xea, 0x90, 0x55, 0x4b}};

/* ISwapChainPanelNative is not in the MinGW headers: IUnknown + SetSwapChain. */
typedef struct UwpPanelNative UwpPanelNative;
typedef struct {
    HRESULT (STDMETHODCALLTYPE *QueryInterface)(UwpPanelNative *, REFIID, void **);
    ULONG (STDMETHODCALLTYPE *AddRef)(UwpPanelNative *);
    ULONG (STDMETHODCALLTYPE *Release)(UwpPanelNative *);
    HRESULT (STDMETHODCALLTYPE *SetSwapChain)(UwpPanelNative *, IDXGISwapChain *);
} UwpPanelNativeVtbl;
struct UwpPanelNative { const UwpPanelNativeVtbl *lpVtbl; };

extern void *uwp_panel;               /* the app's SwapChainPanel (IUnknown), set by qemu_dll_set_panel */
static int g_pw = 1280, g_ph = 720;   /* panel size in real pixels */
static float g_sx = 1.0f, g_sy = 1.0f; /* panel composition scale */
static IDXGISwapChain1 *g_sc;
static ID3D11Texture2D *g_back;
static volatile LONG g_attached;
static char g_err[160];

__declspec(dllexport) void qemu_dll_set_panel_size(int w, int h, float sx, float sy)
{
    if (w > 0 && h > 0) { g_pw = w; g_ph = h; }
    if (sx > 0.01f && sy > 0.01f) { g_sx = sx; g_sy = sy; }
}

const char *uwp_d3d_error(void) { return g_err; }
int uwp_d3d_width(void) { return g_pw; }
int uwp_d3d_height(void) { return g_ph; }

/* Lines for the log: what would be possible if Direct3D games were handed over to the graphics card without the detour
   through OpenGL?  That needs a second Direct3D 11 device and pictures that both devices can use. */
static int uwp_d3d_share(ID3D11Device *a, ID3D11Device *b, ID3D11DeviceContext *bc, int nt, char *say, int cap)
{
    static const FLOAT c[4] = { 1.0f, 0.5f, 0.25f, 1.0f };
    D3D11_TEXTURE2D_DESC d;
    D3D11_QUERY_DESC qd = { D3D11_QUERY_EVENT, 0 };
    D3D11_MAPPED_SUBRESOURCE m;
    ID3D11DeviceContext *ac = NULL;
    ID3D11Texture2D *tb = NULL, *ta = NULL, *st = NULL;
    ID3D11RenderTargetView *rv = NULL;
    ID3D11Query *q = NULL;
    ID3D11Device1 *a1 = NULL;
    IDXGIResource1 *res = NULL;
    IDXGIKeyedMutex *kb = NULL, *ka = NULL;
    HANDLE h = NULL;
    BOOL done = FALSE;
    const char *at = "texture";
    unsigned colour = 0;
    HRESULT hr;
    int i;

    ZeroMemory(&d, sizeof d);
    d.Width = d.Height = 64;
    d.MipLevels = d.ArraySize = d.SampleDesc.Count = 1;
    d.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    d.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    d.MiscFlags = nt ? 0x800 /* NTHANDLE */ | D3D11_RESOURCE_MISC_SHARED_KEYEDMUTEX : D3D11_RESOURCE_MISC_SHARED;
    hr = ID3D11Device_CreateTexture2D(b, &d, NULL, &tb);
    if (FAILED(hr)) goto out;
    at = "handle";
    hr = ID3D11Texture2D_QueryInterface(tb, &UWP_IID_IDXGIResource1, (void **)&res);
    if (FAILED(hr)) goto out;
    hr = nt ? IDXGIResource1_CreateSharedHandle(res, NULL, 0x80000000 | 1, NULL, &h) : IDXGIResource1_GetSharedHandle(res, &h);
    if (FAILED(hr)) goto out;
    at = "open";
    if (nt) {
        hr = ID3D11Device_QueryInterface(a, &UWP_IID_ID3D11Device1, (void **)&a1);
        if (FAILED(hr)) goto out;
        hr = ID3D11Device1_OpenSharedResource1(a1, h, &UWP_IID_ID3D11Texture2D, (void **)&ta);
    } else {
        hr = ID3D11Device_OpenSharedResource(a, h, &UWP_IID_ID3D11Texture2D, (void **)&ta);
    }
    if (FAILED(hr)) goto out;
    at = "draw";
    if (nt) {
        ID3D11Texture2D_QueryInterface(tb, &UWP_IID_IDXGIKeyedMutex, (void **)&kb);
        ID3D11Texture2D_QueryInterface(ta, &UWP_IID_IDXGIKeyedMutex, (void **)&ka);
        if (!ka || !kb) { hr = E_NOINTERFACE; goto out; }
        hr = IDXGIKeyedMutex_AcquireSync(kb, 0, 200);
        if (hr != S_OK) goto out;
    }
    hr = ID3D11Device_CreateRenderTargetView(b, (ID3D11Resource *)tb, NULL, &rv);
    if (FAILED(hr)) goto out;
    ID3D11DeviceContext_ClearRenderTargetView(bc, rv, c);
    if (nt) IDXGIKeyedMutex_ReleaseSync(kb, 1);
    hr = ID3D11Device_CreateQuery(b, &qd, &q);
    if (FAILED(hr)) goto out;
    ID3D11DeviceContext_End(bc, (ID3D11Asynchronous *)q);
    for (i = 0; i < 200 && ID3D11DeviceContext_GetData(bc, (ID3D11Asynchronous *)q, &done, sizeof done, 0) != S_OK; i++) Sleep(1);
    at = "read";
    if (nt) { hr = IDXGIKeyedMutex_AcquireSync(ka, 1, 200); if (hr != S_OK) goto out; }
    d.BindFlags = d.MiscFlags = 0;
    d.Usage = D3D11_USAGE_STAGING;
    d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    hr = ID3D11Device_CreateTexture2D(a, &d, NULL, &st);
    if (FAILED(hr)) goto out;
    ID3D11Device_GetImmediateContext(a, &ac);
    ID3D11DeviceContext_CopyResource(ac, (ID3D11Resource *)st, (ID3D11Resource *)ta);
    hr = ID3D11DeviceContext_Map(ac, (ID3D11Resource *)st, 0, D3D11_MAP_READ, 0, &m);
    if (SUCCEEDED(hr)) { colour = *(unsigned *)m.pData; ID3D11DeviceContext_Unmap(ac, (ID3D11Resource *)st, 0); }
    if (nt) IDXGIKeyedMutex_ReleaseSync(ka, 0);
    at = "end";
out:
    i = SUCCEEDED(hr) && (colour & 0xfffcfcfc) == 0xfffc803c;
    snprintf(say, cap, "%s (%s 0x%lx %08x)", i ? "yes" : "no", at, (unsigned long)hr, colour);
    if (ac) ID3D11DeviceContext_Release(ac);
    if (st) ID3D11Texture2D_Release(st);
    if (q) ID3D11Query_Release(q);
    if (rv) ID3D11RenderTargetView_Release(rv);
    if (ka) IDXGIKeyedMutex_Release(ka);
    if (kb) IDXGIKeyedMutex_Release(kb);
    if (ta) ID3D11Texture2D_Release(ta);
    if (a1) ID3D11Device1_Release(a1);
    if (nt && h) CloseHandle(h);
    if (res) IDXGIResource1_Release(res);
    if (tb) ID3D11Texture2D_Release(tb);
    return i;
}

static void uwp_d3d_look(ID3D11Device *a, IDXGIAdapter *adapter)
{
    static const D3D_FEATURE_LEVEL lv[] = { (D3D_FEATURE_LEVEL)0xb100, D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1 };
    static const struct { DXGI_FORMAT f; const char *n; } fmt[] = {
        { DXGI_FORMAT_B8G8R8A8_UNORM, "BGRA8" }, { DXGI_FORMAT_B5G6R5_UNORM, "B5G6R5" }, { DXGI_FORMAT_B5G5R5A1_UNORM, "B5G5R5A1" },
        { (DXGI_FORMAT)115, "B4G4R4A4" }, { DXGI_FORMAT_BC1_UNORM, "BC1" }, { DXGI_FORMAT_R16G16B16A16_FLOAT, "RGBA16F" },
        { DXGI_FORMAT_D24_UNORM_S8_UINT, "D24S8" }, { DXGI_FORMAT_R24_UNORM_X8_TYPELESS, "R24X8" }, { DXGI_FORMAT_D32_FLOAT, "D32F" } };
    ID3D11Device *b = NULL;
    ID3D11DeviceContext *bc = NULL;
    IDXGIAdapter3 *ad = NULL;
    D3D_FEATURE_LEVEL got = (D3D_FEATURE_LEVEL)0;
    HRESULT hr;
    ULONGLONG t = GetTickCount64();
    char s[400] = "", one[80] = "-", two[80] = "-";
    int n = 0, i;

    hr = D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, D3D11_CREATE_DEVICE_BGRA_SUPPORT, lv, 3, D3D11_SDK_VERSION, &b, &got, &bc);
    if (SUCCEEDED(hr)) {
        uwp_d3d_share(a, b, bc, 0, one, sizeof one);
        uwp_d3d_share(a, b, bc, 1, two, sizeof two);
        for (i = 0; i < (int)(sizeof fmt / sizeof fmt[0]); i++) {
            UINT u = 0, q = 0;
            ID3D11Device_CheckFormatSupport(b, fmt[i].f, &u);
            ID3D11Device_CheckMultisampleQualityLevels(b, fmt[i].f, 4, &q);
            n += snprintf(s + n, sizeof s - n, " %s %x/%u", fmt[i].n, u, q);
        }
    }
    fprintf(stderr, "graphics: a second Direct3D device: 0x%lx, level %x; a picture for both devices: %s, with a lock: %s; %u ms\n",
            (unsigned long)hr, got, one, two, (unsigned)(GetTickCount64() - t));
    if (n) fprintf(stderr, "graphics: its formats:%s\n", s);
    if (adapter && SUCCEEDED(IDXGIAdapter_QueryInterface(adapter, &UWP_IID_IDXGIAdapter3, (void **)&ad)) && ad) {
        DXGI_QUERY_VIDEO_MEMORY_INFO v[2];
        ZeroMemory(v, sizeof v);
        IDXGIAdapter3_QueryVideoMemoryInfo(ad, 0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL, &v[0]);
        IDXGIAdapter3_QueryVideoMemoryInfo(ad, 0, DXGI_MEMORY_SEGMENT_GROUP_NON_LOCAL, &v[1]);
        fprintf(stderr, "graphics: memory that this app may use: %llu + %llu MB, in use: %llu + %llu MB\n", v[0].Budget >> 20, v[1].Budget >> 20,
                v[0].CurrentUsage >> 20, v[1].CurrentUsage >> 20);
        IDXGIAdapter3_Release(ad);
    }
    fflush(stderr);
    if (bc) { ID3D11DeviceContext_ClearState(bc); ID3D11DeviceContext_Flush(bc); ID3D11DeviceContext_Release(bc); }
    if (b) ID3D11Device_Release(b);
}

/* Returns the back buffer texture (ID3D11Texture2D*) or NULL. Called on QEMU's main loop thread. */
void *uwp_d3d_create(void *d3d11_device)
{
    ID3D11Device *dev = (ID3D11Device *)d3d11_device;
    IDXGIDevice *dxdev = NULL;
    IDXGIAdapter *adapter = NULL;
    IDXGIFactory2 *factory = NULL;
    DXGI_SWAP_CHAIN_DESC1 d;
    HRESULT hr;

    if (g_back) return g_back;
    if (!dev) { snprintf(g_err, sizeof g_err, "no Direct3D 11 device from the graphics library"); return NULL; }
    hr = ID3D11Device_QueryInterface(dev, &UWP_IID_IDXGIDevice, (void **)&dxdev);
    if (FAILED(hr)) { snprintf(g_err, sizeof g_err, "IDXGIDevice 0x%08lx", (unsigned long)hr); return NULL; }
    hr = IDXGIDevice_GetAdapter(dxdev, &adapter);
    IDXGIDevice_Release(dxdev);
    if (FAILED(hr)) { snprintf(g_err, sizeof g_err, "GetAdapter 0x%08lx", (unsigned long)hr); return NULL; }
    uwp_d3d_look(dev, adapter);
    hr = IDXGIAdapter_GetParent(adapter, &UWP_IID_IDXGIFactory2, (void **)&factory);
    IDXGIAdapter_Release(adapter);
    if (FAILED(hr)) { snprintf(g_err, sizeof g_err, "IDXGIFactory2 0x%08lx", (unsigned long)hr); return NULL; }

    ZeroMemory(&d, sizeof d);
    d.Width = g_pw;
    d.Height = g_ph;
    d.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    d.SampleDesc.Count = 1;
    d.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    d.BufferCount = 3;
    d.Scaling = DXGI_SCALING_STRETCH;
    d.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
    d.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
    hr = IDXGIFactory2_CreateSwapChainForComposition(factory, (IUnknown *)dev, &d, NULL, &g_sc);
    IDXGIFactory2_Release(factory);
    if (FAILED(hr)) { snprintf(g_err, sizeof g_err, "CreateSwapChainForComposition %dx%d 0x%08lx", g_pw, g_ph, (unsigned long)hr); g_sc = NULL; return NULL; }

    /* The panel shows one swap chain pixel per screen pixel; undo the panel's scale so it fits exactly. */
    {
        IDXGISwapChain2 *sc2 = NULL;
        if (SUCCEEDED(IDXGISwapChain1_QueryInterface(g_sc, &UWP_IID_IDXGISwapChain2, (void **)&sc2)) && sc2) {
            DXGI_MATRIX_3X2_F m;
            ZeroMemory(&m, sizeof m);
            m._11 = 1.0f / g_sx;
            m._22 = 1.0f / g_sy;
            IDXGISwapChain2_SetMatrixTransform(sc2, &m);
            IDXGISwapChain2_Release(sc2);
        }
    }

    hr = IDXGISwapChain1_GetBuffer(g_sc, 0, &UWP_IID_ID3D11Texture2D, (void **)&g_back);
    if (FAILED(hr)) { snprintf(g_err, sizeof g_err, "GetBuffer 0x%08lx", (unsigned long)hr); g_back = NULL; return NULL; }
    snprintf(g_err, sizeof g_err, "swap chain %dx%d (scale %.2f x %.2f)", g_pw, g_ph, g_sx, g_sy);
    return g_back;
}

/* ---- Fast screen. Everything here is called by one thread, screen_thread() in uwp_display.c. ---- */
static ID3D11Device *s_dev;
static ID3D11DeviceContext *s_ctx;
static ID3D11Texture2D *s_tex;      /* the whole current picture; the back buffers only get copies of it */
static int s_w, s_h;

static int soft_fail(const char *what, HRESULT hr)
{
    snprintf(g_err, sizeof g_err, "%s 0x%08lx", what, (unsigned long)hr);
    return 0;
}

/* The picture as large as possible in the middle of the panel */
static void soft_layout(void)
{
    IDXGISwapChain2 *sc2 = NULL;
    float kx = (float)g_pw / s_w, ky = (float)g_ph / s_h, k = kx < ky ? kx : ky;

    if (SUCCEEDED(IDXGISwapChain1_QueryInterface(g_sc, &UWP_IID_IDXGISwapChain2, (void **)&sc2)) && sc2) {
        DXGI_MATRIX_3X2_F m;
        ZeroMemory(&m, sizeof m);
        m._11 = k / g_sx;
        m._22 = k / g_sy;
        m._31 = (g_pw - k * s_w) / 2 / g_sx;
        m._32 = (g_ph - k * s_h) / 2 / g_sy;
        IDXGISwapChain2_SetMatrixTransform(sc2, &m);
        IDXGISwapChain2_Release(sc2);
    }
}

/* The virtual screen has a new size (or its first one). Returns 0 if that is not possible, see uwp_d3d_error(). */
int uwp_soft_resize(int w, int h)
{
    static const D3D_FEATURE_LEVEL lv[] = { D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1, D3D_FEATURE_LEVEL_10_0, D3D_FEATURE_LEVEL_9_3 };
    D3D11_TEXTURE2D_DESC t;
    HRESULT hr;

    if (g_sc && s_w == w && s_h == h) return 1;
    if (!s_dev) {
        hr = D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, D3D11_CREATE_DEVICE_BGRA_SUPPORT, lv, 4, D3D11_SDK_VERSION,
                               &s_dev, NULL, &s_ctx);
        if (FAILED(hr)) { s_dev = NULL; return soft_fail("D3D11CreateDevice", hr); }
    }
    if (s_tex) { ID3D11Texture2D_Release(s_tex); s_tex = NULL; }
    if (g_back) { ID3D11Texture2D_Release(g_back); g_back = NULL; }
    ID3D11DeviceContext_ClearState(s_ctx);
    if (g_sc) {
        hr = IDXGISwapChain1_ResizeBuffers(g_sc, 0, w, h, DXGI_FORMAT_UNKNOWN, 0);
        if (FAILED(hr)) return soft_fail("ResizeBuffers", hr);
    } else {
        IDXGIDevice1 *dxdev = NULL;
        IDXGIAdapter *adapter = NULL;
        IDXGIFactory2 *factory = NULL;
        DXGI_SWAP_CHAIN_DESC1 d;

        hr = ID3D11Device_QueryInterface(s_dev, &UWP_IID_IDXGIDevice1, (void **)&dxdev);
        if (FAILED(hr)) return soft_fail("IDXGIDevice1", hr);
        IDXGIDevice1_SetMaximumFrameLatency(dxdev, 1);      /* always show the newest picture */
        hr = IDXGIDevice1_GetAdapter(dxdev, &adapter);
        IDXGIDevice1_Release(dxdev);
        if (FAILED(hr)) return soft_fail("GetAdapter", hr);
        hr = IDXGIAdapter_GetParent(adapter, &UWP_IID_IDXGIFactory2, (void **)&factory);
        IDXGIAdapter_Release(adapter);
        if (FAILED(hr)) return soft_fail("IDXGIFactory2", hr);
        ZeroMemory(&d, sizeof d);
        d.Width = w;
        d.Height = h;
        d.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        d.SampleDesc.Count = 1;
        d.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        d.BufferCount = 2;
        d.Scaling = DXGI_SCALING_STRETCH;
        d.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        d.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
        hr = IDXGIFactory2_CreateSwapChainForComposition(factory, (IUnknown *)s_dev, &d, NULL, &g_sc);
        IDXGIFactory2_Release(factory);
        if (FAILED(hr)) { g_sc = NULL; return soft_fail("CreateSwapChainForComposition", hr); }
    }
    ZeroMemory(&t, sizeof t);
    t.Width = w;
    t.Height = h;
    t.MipLevels = t.ArraySize = 1;
    t.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    t.SampleDesc.Count = 1;
    t.Usage = D3D11_USAGE_DEFAULT;
    t.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    hr = ID3D11Device_CreateTexture2D(s_dev, &t, NULL, &s_tex);
    if (FAILED(hr)) { s_tex = NULL; return soft_fail("CreateTexture2D", hr); }
    hr = IDXGISwapChain1_GetBuffer(g_sc, 0, &UWP_IID_ID3D11Texture2D, (void **)&g_back);
    if (FAILED(hr)) { g_back = NULL; return soft_fail("GetBuffer", hr); }
    s_w = w;
    s_h = h;
    soft_layout();
    snprintf(g_err, sizeof g_err, "%dx%d on a panel of %dx%d", w, h, g_pw, g_ph);
    return 1;
}

/* Part of the picture is new. @src: its first pixel, 32 bits each (blue first) */
void uwp_soft_update(const void *src, int stride, int x, int y, int w, int h)
{
    D3D11_BOX b = { x, y, 0, x + w, y + h, 1 };

    if (s_tex && w > 0 && h > 0 && x >= 0 && y >= 0 && x + w <= s_w && y + h <= s_h) {
        ID3D11DeviceContext_UpdateSubresource(s_ctx, (ID3D11Resource *)s_tex, 0, &b, src, stride, 0);
    }
}

/* Shows the picture. Waits for the TV, so the thread never makes more pictures than can be seen. */
int uwp_soft_show(void)
{
    HRESULT hr;

    if (!s_tex || !g_back) return soft_fail("no buffer", 0);
    ID3D11DeviceContext_CopyResource(s_ctx, (ID3D11Resource *)g_back, (ID3D11Resource *)s_tex);
    hr = IDXGISwapChain1_Present(g_sc, 1, 0);
    return SUCCEEDED(hr) ? 1 : soft_fail("Present", hr);
}

/* Never wait for the TV: if the screen is not ready, this picture is skipped (the next one replaces it).
   Returns 1 when shown, 0 when skipped. */
int uwp_d3d_present(void)
{
    HRESULT hr;
    if (!g_sc) return 0;
    hr = IDXGISwapChain1_Present(g_sc, 0, DXGI_PRESENT_DO_NOT_WAIT);
    return hr == DXGI_ERROR_WAS_STILL_DRAWING ? 0 : 1;
}

/* Called by the app on its screen (UI) thread, again and again until it returns 1. */
__declspec(dllexport) int qemu_dll_attach_panel(void)
{
    UwpPanelNative *pn = NULL;
    HRESULT hr;

    if (g_attached) return 1;
    if (!g_sc || !uwp_panel) return 0;
    hr = ((IUnknown *)uwp_panel)->lpVtbl->QueryInterface((IUnknown *)uwp_panel, &UWP_IID_ISwapChainPanelNative, (void **)&pn);
    if (FAILED(hr) || !pn) return -(int)(hr & 0x7fffffff) - 1;
    hr = pn->lpVtbl->SetSwapChain(pn, (IDXGISwapChain *)g_sc);
    pn->lpVtbl->Release(pn);
    if (FAILED(hr)) return -(int)(hr & 0x7fffffff) - 1;
    InterlockedExchange(&g_attached, 1);
    return 1;
}
