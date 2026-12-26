/* Sound out of the Xbox with XAudio2, the sound API that Xbox apps may use (DirectSound and WASAPI-by-name are not
   available to them).  The thread in qemu_sound.c hands 16-bit stereo sound to these functions; all of them are called
   from that thread only.

   Kept in its own file, compiled with plain Windows headers, because QEMU's headers and the Windows audio
   headers do not mix well. */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <xaudio2.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RING (1 << 17)              /* frames of 4 bytes: more than a second at 96000 Hz */

static IXAudio2 *g_xa;
static IXAudio2MasteringVoice *g_master;
static IXAudio2SourceVoice *g_src;
static int16_t *g_ring;
static uint64_t g_written, g_submitted;     /* frames since the output was opened */
static uint64_t g_base;                     /* played when it was opened */
static int g_rate, g_opened;
static float g_ratio;
static volatile long g_error;               /* from XAudio2's own thread */
static char g_text[200] = "not opened yet";
static char g_where[80];

/* ---- XAudio2 calls this when it has stopped for good ---- */
static void STDMETHODCALLTYPE cb_start(IXAudio2EngineCallback *t) { (void)t; }
static void STDMETHODCALLTYPE cb_end(IXAudio2EngineCallback *t) { (void)t; }
static void STDMETHODCALLTYPE cb_error(IXAudio2EngineCallback *t, HRESULT hr) { (void)t; InterlockedExchange(&g_error, hr ? hr : E_FAIL); }
static IXAudio2EngineCallbackVtbl g_vtbl = { cb_start, cb_end, cb_error };
static IXAudio2EngineCallback g_callback = { &g_vtbl };

/* XAudio2 is looked up while running (not linked in): 1.2.68 linked it directly, and qemu.dll then could not
   load at all on the Xbox, so not even Linux without sound could start. Now a failure only means "no sound".
   LoadLibraryExW is not in the UWP list, so its address is taken from kernelbase/kernel32 at run time: the
   module that holds LoadPackagedLibrary is found with VirtualQuery. */
typedef HRESULT (WINAPI *xa_create_fn)(IXAudio2 **, UINT32, UINT32);
typedef HRESULT (WINAPI *xa_create_v_fn)(IXAudio2 **, UINT32, UINT32, DWORD);
typedef HMODULE (WINAPI *loadex_fn)(LPCWSTR, HANDLE, DWORD);
typedef HRESULT (WINAPI *coinit_fn)(LPVOID, DWORD);

static HRESULT xa_create(IXAudio2 **out)
{
    static int tried;
    static xa_create_fn f1;
    static xa_create_v_fn f2;
    HRESULT hr = E_FAIL;

    if (!tried) {
        MEMORY_BASIC_INFORMATION mbi;
        HMODULE lib = NULL, com;
        loadex_fn loadex = NULL;
        coinit_fn coinit;

        tried = 1;
        lib = LoadPackagedLibrary(L"xaudio2_9redist.dll", 0);   /* optional copy inside the package */
        if (VirtualQuery((void *)LoadPackagedLibrary, &mbi, sizeof mbi) && mbi.AllocationBase) {
            loadex = (loadex_fn)GetProcAddress((HMODULE)mbi.AllocationBase, "LoadLibraryExW");
        }
        if (loadex) {
            /* This thread is new: Windows' object system has to know it */
            com = loadex(L"combase.dll", NULL, 0x00000800 /* LOAD_LIBRARY_SEARCH_SYSTEM32 */);
            coinit = com ? (coinit_fn)GetProcAddress(com, "CoInitializeEx") : NULL;
            if (coinit) coinit(NULL, 0 /* COINIT_MULTITHREADED */);
            if (!lib) lib = loadex(L"xaudio2_9.dll", NULL, 0x00000800);
            if (!lib) lib = loadex(L"xaudio2_9.dll", NULL, 0);
            if (!lib) lib = loadex(L"xaudio2_8.dll", NULL, 0);
        }
        if (!lib) {
            snprintf(g_text, sizeof g_text, "XAudio2 library not available to the app (LoadLibraryExW %s, error %lu)",
                     loadex ? "found" : "not found", (unsigned long)GetLastError());
            return E_FAIL;
        }
        f1 = (xa_create_fn)GetProcAddress(lib, "XAudio2Create");
        f2 = (xa_create_v_fn)GetProcAddress(lib, "XAudio2CreateWithVersionInfo");
    }
    /* The last but one parameter: which CPUs.  0 lets XAudio2 choose one (Windows 10 1903 and later), 1 is the first one.
       Until 1.2.106 this was "all CPUs" (that is what the default is called in the header we compile with).  Then XAudio2
       starts one thread for each CPU, and waits 100 times per second for all of them, also for the ones on the CPUs
       which are busy with Linux. */
    for (UINT32 cpu = 0; cpu < 2 && FAILED(hr); cpu++) {
        *out = NULL;
        hr = f2 ? f2(out, 0, cpu, 0x0A000006) : f1 ? f1(out, 0, cpu) : E_FAIL;
    }
    if (FAILED(hr)) {
        snprintf(g_text, sizeof g_text, f1 || f2 ? "XAudio2Create failed 0x%08lx" : "XAudio2Create not found (0x%08lx)",
                 (unsigned long)hr);
    }
    return hr;
}

static void close_voice(void)
{
    if (g_src) { IXAudio2SourceVoice_Stop(g_src, 0, 0); IXAudio2SourceVoice_DestroyVoice(g_src); g_src = NULL; }
}

void uwp_out_close(void)
{
    close_voice();
    if (g_master) { IXAudio2MasteringVoice_DestroyVoice(g_master); g_master = NULL; }
    if (g_xa) { IXAudio2_UnregisterForCallbacks(g_xa, &g_callback); IXAudio2_Release(g_xa); g_xa = NULL; }
}

static int open_xbox(void)
{
    HRESULT hr;

    uwp_out_close();
    g_error = 0;
    if (!g_ring) g_ring = malloc(RING * 4);
    if (!g_ring) { snprintf(g_text, sizeof g_text, "out of memory"); return -1; }
    if (FAILED(xa_create(&g_xa)) || !g_xa) { g_xa = NULL; return -1; }
    IXAudio2_RegisterForCallbacks(g_xa, &g_callback);
    /* The last parameter is what XAudio2 takes if a C++ program says nothing: AudioCategory_GameEffects */
    hr = IXAudio2_CreateMasteringVoice(g_xa, &g_master, XAUDIO2_DEFAULT_CHANNELS, XAUDIO2_DEFAULT_SAMPLERATE,
                                       0, NULL, NULL, AudioCategory_GameEffects);
    if (FAILED(hr) || !g_master) {
        snprintf(g_text, sizeof g_text, "CreateMasteringVoice failed 0x%08lx", (unsigned long)hr);
        g_master = NULL;
        uwp_out_close();
        return -1;
    }
    return 0;
}

/* 0: ready.  If it is open already, only the speed of the sound changes. */
int uwp_out_open(int rate)
{
    WAVEFORMATEX wf;
    XAUDIO2_VOICE_STATE st;
    XAUDIO2_VOICE_DETAILS vd;
    HRESULT hr;

    close_voice();
    if ((!g_master || g_error) && open_xbox() < 0) return -1;
    memset(&wf, 0, sizeof wf);
    wf.wFormatTag = WAVE_FORMAT_PCM;
    wf.nChannels = 2;
    wf.nSamplesPerSec = (DWORD)rate;
    wf.wBitsPerSample = 16;
    wf.nBlockAlign = 4;
    wf.nAvgBytesPerSec = wf.nSamplesPerSec * 4;
    hr = IXAudio2_CreateSourceVoice(g_xa, &g_src, &wf, 0, XAUDIO2_DEFAULT_FREQ_RATIO, NULL, NULL, NULL);
    if (FAILED(hr) || !g_src) {
        snprintf(g_text, sizeof g_text, "CreateSourceVoice %d Hz failed 0x%08lx", rate, (unsigned long)hr);
        g_src = NULL;
        uwp_out_close();
        return -1;
    }
    hr = IXAudio2SourceVoice_Start(g_src, 0, 0);
    if (FAILED(hr)) {
        snprintf(g_text, sizeof g_text, "Start failed 0x%08lx", (unsigned long)hr);
        uwp_out_close();
        return -1;
    }
    memset(&st, 0, sizeof st);
    IXAudio2SourceVoice_GetState(g_src, &st, 0);
    memset(&vd, 0, sizeof vd);
    IXAudio2MasteringVoice_GetVoiceDetails(g_master, &vd);
    g_base = st.SamplesPlayed;
    g_written = g_submitted = 0;
    g_rate = rate;
    g_ratio = 1;
    g_opened++;
    snprintf(g_where, sizeof g_where, "XAudio2, %u channels, %u Hz", (unsigned)vd.InputChannels, (unsigned)vd.InputSampleRate);
    snprintf(g_text, sizeof g_text, "%s", g_where);
    return 0;
}

static uint64_t played(void)
{
    XAUDIO2_VOICE_STATE st;

    memset(&st, 0, sizeof st);
    IXAudio2SourceVoice_GetState(g_src, &st, 0);
    return st.SamplesPlayed - g_base;
}

/* So many frames are not played yet; -1: it is broken */
int uwp_out_left(void)
{
    int64_t left;

    if (!g_src || g_error) {
        return -1;
    }
    left = (int64_t)(g_written - played());
    return left < 0 ? 0 : (int)left;
}

static int submit(void)
{
    while (g_submitted < g_written) {
        size_t at = g_submitted % RING, n = (size_t)(g_written - g_submitted);
        XAUDIO2_BUFFER b;
        HRESULT hr;

        if (n > RING - at) n = RING - at;
        memset(&b, 0, sizeof b);
        b.AudioBytes = (UINT32)(n * 4);
        b.pAudioData = (const BYTE *)(g_ring + at * 2);
        hr = IXAudio2SourceVoice_SubmitSourceBuffer(g_src, &b, NULL);
        if (FAILED(hr)) {
            snprintf(g_text, sizeof g_text, "%s: SubmitSourceBuffer failed 0x%08lx", g_where, (unsigned long)hr);
            return -1;
        }
        g_submitted += n;
    }
    return 0;
}

int uwp_out_write(const int16_t *pcm, int frames)
{
    int left = uwp_out_left(), last = frames == 0;

    if (left < 0) return -1;
    if (frames > RING / 2 - left) return 0;     /* the caller does not do this */
    while (frames > 0) {
        size_t at = g_written % RING, n = (size_t)frames;

        if (n > RING - at) n = RING - at;
        memcpy(g_ring + at * 2, pcm, n * 4);
        pcm += n * 2;
        frames -= (int)n;
        g_written += n;
    }
    /* XAudio2 takes at most 64 pieces: no piece is shorter than 5 ms */
    return last || g_written - g_submitted >= (uint64_t)g_rate / 200 ? submit() : 0;
}

void uwp_out_speed(float ratio)
{
    float d = ratio - g_ratio;

    if (g_src && (d > 0.0002f || d < -0.0002f)) {
        g_ratio = ratio;
        IXAudio2SourceVoice_SetFrequencyRatio(g_src, ratio, 0);
    }
}

void uwp_out_state(char *text, int size)
{
    XAUDIO2_PERFORMANCE_DATA pd;
    float volume = -1;

    if (g_error) {
        snprintf(text, size, "%s, error 0x%08lx", g_where, (unsigned long)g_error);
    } else if (g_src) {
        memset(&pd, 0, sizeof pd);
        IXAudio2_GetPerformanceData(g_xa, &pd);
        IXAudio2MasteringVoice_GetVolume(g_master, &volume);
        snprintf(text, size, "%s, volume %.0f%%, played %.1f s of %.1f s, %u samples inside, %u glitches, %.2f%% CPU",
                 g_where, volume * 100, (double)played() / g_rate, (double)g_written / g_rate,
                 (unsigned)pd.CurrentLatencyInSamples, (unsigned)pd.GlitchesSinceEngineStarted,
                 pd.TotalCyclesSinceLastQuery ? 100.0 * pd.AudioCyclesSinceLastQuery / pd.TotalCyclesSinceLastQuery : 0.0);
    } else {
        snprintf(text, size, "%s", g_text);
    }
}

/* ---- QEMU's own way (audio/xaudio2audio.c), for other sound cards and with UWP_SOUND=old ---- */
int uwp_snd_open(int rate, int channels, int block_bytes)
{
    (void)channels; (void)block_bytes;
    return uwp_out_open(rate);
}

const char *uwp_snd_error(void) { return g_text; }
void uwp_snd_close(void) { uwp_out_close(); }
void uwp_snd_enable(int on) { (void)on; }

/* Takes as much as there is room for (180 ms). Returns the bytes taken. */
size_t uwp_snd_write(const void *buf, size_t len)
{
    int left = uwp_out_left(), room = g_rate * 180 / 1000 - left, n = (int)(len / 4);

    if (left < 0) return len;       /* nothing is played: Linux does not wait for it */
    if (n > room) n = room;
    if (n <= 0) return 0;
    return uwp_out_write(buf, n) < 0 ? len : (size_t)n * 4;
}
