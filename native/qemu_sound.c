/*
 * The sound of the virtual machine, in a thread of its own.
 * Copied into qemu-src/hw/audio/uwp-sound.c by native/patch_qemu_audio.py; used by the sound card (hda-codec.c).
 *
 * QEMU moves the sound in its main thread, through a buffer of 46 ms.  When the main thread is busy with graphics for
 * so long, the buffer is full, and QEMU throws all of it away.  In a test with 50 ms per round nothing at all was left:
 * the video went on, without any sound.  And programs that wait for the end of their sound could wait for ever.
 *
 * This thread does what the chip on a real sound card does.  It fetches the sound from the memory of Linux at the speed
 * of the clock, whatever else happens, and hands it over to the Xbox (native/uwp_audio.c).  Linux never waits for the
 * Xbox: when nothing can be played, the sound is thrown away at the same speed, and the output is opened again.
 */
#include "qemu/osdep.h"
#include "qemu/thread.h"
#include "qemu/timer.h"
#include "qemu/rcu.h"
#include "qemu/atomic.h"
#include "system/runstate.h"
#include "hw/audio/uwp-sound.h"
#include <math.h>
#ifdef _WIN32
#include <windows.h>
#endif

#define STEP_NS         (2500 * SCALE_US)   /* how often the thread looks */
#define DELAY_MS        45                  /* so much sound is on its way to the loudspeaker */
#define DELAY_MS_MAX    150                 /* and at most, if there were gaps */
#define LATE_MS         250                 /* the thread did not run for so long: the sound card stood still */
#define FRAMES_MAX      (192000 / 1000 * LATE_MS)

/* ---- the output: the Xbox (native/uwp_audio.c), or a file for tests ---- */

typedef struct SoundOut {
    int (*open)(int rate);                          /* 0: ready */
    int (*left)(void);                              /* so many frames are not played yet, -1: broken */
    int (*write)(const int16_t *pcm, int frames);   /* 0: ok; no frames: nothing follows for now */
    void (*speed)(float ratio);
    void (*close)(void);
    void (*state)(char *text, int size);            /* for the log */
} SoundOut;

#ifdef _WIN32
int uwp_out_open(int rate);
int uwp_out_left(void);
int uwp_out_write(const int16_t *pcm, int frames);
void uwp_out_speed(float ratio);
void uwp_out_close(void);
void uwp_out_state(char *text, int size);

static const SoundOut out_xbox = {
    uwp_out_open, uwp_out_left, uwp_out_write, uwp_out_speed, uwp_out_close, uwp_out_state
};
#endif

/*
 * Only for tests: a loudspeaker that writes what one would hear into the file UWP_SOUND_FILE (48000 Hz).  It takes 10 ms
 * at a time.  UWP_SOUND_BAD=dead,5: it stops playing after 5 seconds, fail,3: it opens only the fourth time.
 */
static struct {
    FILE *f;
    int16_t *q;
    int rate, fill, opened, bad_n;
    char bad[8];
    double pos, ratio;
    int64_t start, blocks;
    uint32_t bytes;
    bool dead;
} spk;
#define SPK_SIZE 96000

static void spk_run(void)
{
    int64_t now = get_clock() / (10 * SCALE_MS);

    while (spk.f && spk.blocks < now) {
        int16_t out[480 * 2] = { 0 };

        spk.blocks++;
        if (!strcmp(spk.bad, "dead") && spk.opened == 1 && now - spk.start > spk.bad_n * 100) {
            spk.dead = true;
        }
        for (int i = 0; i < 480 && !spk.dead; i++) {
            int p = spk.pos;

            if (p >= spk.fill) {
                break;
            }
            out[i * 2] = spk.q[p * 2];
            out[i * 2 + 1] = spk.q[p * 2 + 1];
            spk.pos += spk.rate * spk.ratio / 48000;
        }
        if (!spk.dead) {
            int p = MIN((int)spk.pos, spk.fill);

            memmove(spk.q, spk.q + p * 2, (spk.fill - p) * 4);
            spk.fill -= p;
            spk.pos = spk.fill ? spk.pos - p : 0;
        }
        fwrite(out, sizeof(out), 1, spk.f);
        spk.bytes += sizeof(out);
    }
}

static int spk_open(int rate)
{
    const char *bad = getenv("UWP_SOUND_BAD");

    if (!spk.f) {
        static const uint8_t head[44] = "RIFF\xff\xff\xff\x7fWAVEfmt \x10\0\0\0\1\0\2\0\x80\xbb\0\0\0\xee\2\0\4\0\x10\0data\xff\xff\xff\x7f";

        spk.f = fopen(getenv("UWP_SOUND_FILE"), "wb");
        if (!spk.f) {
            return -1;
        }
        fwrite(head, 44, 1, spk.f);
        spk.q = g_malloc(SPK_SIZE * 4);
        spk.start = spk.blocks = get_clock() / (10 * SCALE_MS);
        if (bad) {
            sscanf(bad, "%7[^,],%d", spk.bad, &spk.bad_n);
        }
    }
    spk_run();
    spk.opened++;
    if (!strcmp(spk.bad, "fail") && spk.opened <= spk.bad_n) {
        return -1;
    }
    spk.dead = false;
    spk.rate = rate;
    spk.ratio = 1;
    spk.fill = 0;
    spk.pos = 0;
    return 0;
}

static int spk_left(void)
{
    spk_run();
    return spk.fill;
}

static int spk_write(const int16_t *pcm, int frames)
{
    spk_run();
    frames = MIN(frames, SPK_SIZE - spk.fill);
    memcpy(spk.q + spk.fill * 2, pcm, frames * 4);
    spk.fill += frames;
    return 0;
}

static void spk_speed(float ratio)
{
    spk.ratio = ratio;
}

static void spk_close(void)
{
    spk_run();
    fflush(spk.f);
}

static void spk_state(char *text, int size)
{
    snprintf(text, size, "file, opened %d times", spk.opened);
}

static const SoundOut out_file = { spk_open, spk_left, spk_write, spk_speed, spk_close, spk_state };

/* ---- the thread ---- */

struct UwpSound {
    QemuMutex lock;             /* for everything up to the line; whoever has the lock of all devices may take it */
    QemuCond wake;
    UwpSoundFetch *fetch;
    void *opaque;
    bool running;
    int rate, channels;
    int volume[2];              /* 256: as it is */
    int64_t heard, unheard;     /* frames with a sound that one could hear; that one could not, since Linux muted the card */
    bool on_purpose;            /* the user has muted it */
    bool anyway;                /* it is muted, and one hears it nevertheless */
    int64_t start;              /* when the first frame was due, clock of the virtual machine */
    int64_t fetched;            /* frames since then */
    bool test;
    /* ---------- */
    const SoundOut *out;
    QemuThread thread;
    int out_rate;               /* 0: not open */
    int64_t retry;              /* do not open it before */
    int fails, delay_ms;
    bool playing;               /* some sound of this stream has been handed over */
    bool too_much;
    double level;               /* average of what is on its way, in ms */
    int64_t written, played, played_time;   /* frames: handed over, and played, of this output; when that changed */
    int test_left, test_done;
    double test_phase;
    /* for the log */
    struct {
        int64_t frames, silent, thrown, gaps, late_ms, restarts, ms;
        int peak, rate;
        double level;
        int levels;
    } m, all;
    int64_t minute;
    int minutes;
    int16_t *pcm;
    uint8_t *raw;
};

static UwpSound *the_sound;

static void sound_sleep(int64_t ns)
{
#ifdef _WIN32
    static HANDLE timer;
    static bool tried;
    LARGE_INTEGER due = { .QuadPart = -MAX(ns / 100, 1) };

    if (!tried) {
        tried = true;
        timer = CreateWaitableTimerExW(NULL, NULL, 2 /* high resolution */, TIMER_ALL_ACCESS);
    }
    if (timer && SetWaitableTimer(timer, &due, 0, NULL, NULL, FALSE)) {
        WaitForSingleObject(timer, 100);
    } else {
        Sleep(MAX(ns / SCALE_MS, 1));
    }
#else
    g_usleep(ns / SCALE_US);
#endif
}

/* Linux may have its sound card muted from the start (nothing switches it on in a small installation, or an old setting comes
   back), and none of its programs says so.  So a sound that somebody should hear is played anyway after a second, unless the
   user has muted the card: with a click or a key just before, after some sound could be heard. */
#define ANYWAY 174              /* of 256, that is what a new desktop chooses by itself */

static int64_t last_press;

void uwp_sound_press(void)
{
    qatomic_set(&last_press, get_clock());
}

static void sound_muted(UwpSound *s, int n, int peak)
{
    if (peak < 200) {
        return;
    }
    if (s->volume[0] || s->volume[1]) {
        s->heard += n;
    } else if (!s->on_purpose && !s->anyway) {
        s->unheard += n;
        if (s->unheard >= s->rate) {
            s->anyway = true;
            fprintf(stderr, "sound: Linux has muted its sound card, so nobody would hear its programs. They are played anyway.\n");
            fflush(stderr);
        }
    }
}

/* Fetches what is due from the memory of Linux.  Returns the number of frames in s->pcm.  With s->lock. */
static int sound_fetch(UwpSound *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int64_t due = muldiv64(MAX(now - s->start, 0), s->rate, NANOSECONDS_PER_SECOND) - s->fetched;
    int max = s->rate * (int64_t)LATE_MS / 1000, n, ch = s->channels, peak = 0;

    if (due > max) {
        /* the sound card stood still in the meantime */
        s->m.late_ms += (due - max) * 1000 / s->rate;
        s->start += muldiv64(due - max, NANOSECONDS_PER_SECOND, s->rate);
        due = max;
    }
    if (due < 16) {
        return 0;
    }
    n = MIN(due & ~7, FRAMES_MAX);
    s->fetched += n;
    if (!s->fetch(s->opaque, s->raw, n * ch * 2)) {
        memset(s->raw, 0, n * ch * 2);
    }
    for (int i = 0; i < n; i++) {
        const int16_t *in = (const int16_t *)s->raw + (size_t)i * ch;

        for (int c = 0; c < 2; c++) {
            int v = (int16_t)le16_to_cpu(in[c < ch ? c : 0]);

            peak = MAX(peak, abs(v));
            s->pcm[i * 2 + c] = v * (s->anyway ? ANYWAY : s->volume[c]) / 256;
        }
    }
    sound_muted(s, n, peak);
    s->m.frames += n;
    s->m.rate = s->rate;
    s->m.silent += peak ? 0 : n;
    s->m.peak = MAX(s->m.peak, peak);
    return n;
}

static bool sound_open(UwpSound *s, int rate)
{
    char text[200] = "";

    if (s->out_rate == rate) {
        return true;
    }
    if (!s->out_rate && get_clock() < s->retry) {
        return false;
    }
    s->out_rate = 0;
    if (s->out->open(rate) == 0) {
        s->out_rate = rate;
        s->written = s->played = 0;
        s->played_time = get_clock();
        s->level = -1;
        s->fails = 0;
    } else {
        s->fails++;
        s->retry = get_clock() + MIN(s->fails, 20) * (int64_t)(500 * SCALE_MS);
    }
    s->out->state(text, sizeof(text));
    if (s->fails <= 3) {
        fprintf(stderr, "sound: %d Hz: %s%s\n", rate, s->out_rate ? "ready, " : "no output, ", text);
        fflush(stderr);
    }
    return s->out_rate;
}

static void sound_broken(UwpSound *s, const char *why)
{
    char text[200] = "";

    s->out->state(text, sizeof(text));
    s->m.restarts++;
    if (s->all.restarts + s->m.restarts <= 10) {
        fprintf(stderr, "sound: the output %s, it is opened again (%s)\n", why, text);
        fflush(stderr);
    }
    s->out->close();
    s->out_rate = 0;
    s->playing = false;
    s->retry = get_clock() + (s->all.restarts + s->m.restarts > 3 ? 2 * NANOSECONDS_PER_SECOND : 0);
}

/* Hands n frames over to the output; @more: other ones will follow soon.  Without the lock. */
static void sound_play(UwpSound *s, int n, int rate, bool more)
{
    int64_t now = get_clock();
    int left, want;

    if (n > 0 && !sound_open(s, rate)) {
        s->m.thrown += n;
        return;
    }
    if (!s->out_rate) {
        return;
    }
    left = s->out->left();
    if (left < 0) {
        sound_broken(s, "reports an error");
        s->m.thrown += n;
        return;
    }
    /* Does it play at all? */
    if (s->written - left != s->played || left == 0) {
        s->played = s->written - left;
        s->played_time = now;
    } else if (now - s->played_time > 700 * SCALE_MS) {
        sound_broken(s, "does not play");
        s->m.thrown += n;
        return;
    }
    if (n <= 0) {
        if (!more && s->playing) {
            s->out->write(s->pcm, 0);       /* the rest */
        }
        s->playing &= left > 0;
        return;
    }

    want = (int64_t)s->out_rate * s->delay_ms / 1000;
    if (left < s->out_rate / 250) {
        /* Nothing on its way any more: silence first, so that the next pieces are in time */
        static const int16_t silence[480 * 2];

        if (s->playing) {
            s->m.gaps++;
            s->delay_ms = MIN(s->delay_ms + 15, DELAY_MS_MAX);
        }
        for (int i = want - left - n; i > 0; i -= 480) {
            s->out->write(silence, MIN(i, 480));
            s->written += MIN(i, 480);
        }
        s->level = -1;
    } else if (left > want + s->out_rate / 8 || (s->too_much && left > want)) {
        /* 125 ms too much, because the output stood still (it does at its start): leave some out until it is right again */
        s->too_much = true;
        s->level = -1;
        s->m.thrown += n;
        return;
    }
    s->too_much = false;
    if (s->out->write(s->pcm, n) < 0) {
        sound_broken(s, "takes nothing");
        s->m.thrown += n;
        return;
    }
    s->playing = true;
    s->written += n;

    /* The clock of the output is not exactly the clock of Linux: play a little faster or slower */
    double ms = (left + n) * 1000.0 / s->out_rate;

    s->level = s->level < 0 ? ms : s->level + (ms - s->level) * 0.004;
    s->out->speed(1 + MAX(-0.005, MIN(0.005, (s->level - s->delay_ms) * 0.0002)));
    s->m.level += ms;
    s->m.levels++;
}

/* Two short tones, straight to the output: does the Xbox play sound at all? */
static int sound_test(UwpSound *s, int n, int rate)
{
    if (!s->test_left) {
        return n;
    }
    if (n <= 0) {
        n = rate / 200;
        memset(s->pcm, 0, n * 4);
    }
    for (int i = 0; i < n && s->test_left > 0; i++, s->test_left--) {
        int at = s->test_done++, part = at * 10ll / rate;      /* tenths of a second */
        double v = part < 5 || (part >= 7 && part < 12) ? 9000 * sin(s->test_phase) : 0;

        s->test_phase += 2 * M_PI * (part < 6 ? 523.25 : 659.25) / rate;
        s->pcm[i * 2] = s->pcm[i * 2 + 1] = v;
    }
    if (!s->test_left) {
        char text[200] = "";

        s->out->state(text, sizeof(text));
        fprintf(stderr, "sound test: two tones for the Xbox (%s)\n", text);
        fflush(stderr);
    }
    return n;
}

static void sound_line(const char *when, const typeof(((UwpSound *)0)->m) *m, UwpSound *s, bool now)
{
    char text[200] = "";
    int rate = MAX(m->rate, 1);

    if (!m->frames) {
        return;
    }
    if (s->out_rate && now) {
        s->out->state(text, sizeof(text));
    }
    fprintf(stderr, "sound, %s: %.1f s from Linux (%d Hz, loudest %d%%, %.1f s of it silence, volume %d%%%s), "
            "%" PRId64 " gaps, %.1f s thrown away, delay %.0f ms, output opened again %" PRId64 " times%s%s%s\n",
            when, (double)m->frames / rate, rate, m->peak * 100 / 32768, (double)m->silent / rate,
            MAX(s->volume[0], s->volume[1]) * 100 / 256, s->anyway ? " but played anyway" : s->on_purpose ? " by the user" : "",
            m->gaps, (double)m->thrown / rate,
            m->levels ? m->level / m->levels : 0.0, m->restarts,
            m->late_ms ? ", the thread was late" : "", *text ? "; " : "", text);
    fflush(stderr);
}

static void sound_minute(UwpSound *s)
{
    int64_t now = get_clock();

    if (now < s->minute) {
        return;
    }
    s->minute = now + 60 * NANOSECONDS_PER_SECOND;
    if (s->minutes++) {
        char when[32];

        snprintf(when, sizeof(when), "minute %d", s->minutes - 1);
        sound_line(when, &s->m, s, true);
    }
#define SUM(x) s->all.x += s->m.x
    SUM(frames), SUM(silent), SUM(thrown), SUM(gaps), SUM(late_ms), SUM(restarts), SUM(level), SUM(levels);
#undef SUM
    s->all.peak = MAX(s->all.peak, s->m.peak);
    s->all.rate = s->m.rate ? s->m.rate : s->all.rate;
    memset(&s->m, 0, sizeof(s->m));
}

static void *sound_thread(void *opaque)
{
    UwpSound *s = opaque;

    rcu_register_thread();
#ifdef _WIN32
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
#endif
    s->minute = get_clock();
    for (;;) {
        bool busy, test;
        int n = 0, rate;

        qemu_mutex_lock(&s->lock);
        if (!s->running && !s->test && !s->test_left && !s->playing) {
            qemu_cond_timedwait(&s->wake, &s->lock, 1000);
        }
        if (s->running) {
            n = sound_fetch(s);
        }
        busy = s->running;
        test = s->test;
        s->test = false;
        rate = s->rate ? s->rate : 48000;
        qemu_mutex_unlock(&s->lock);

        if (test) {
            /* A new output, in case that something is wrong with it */
            if (s->out_rate) {
                s->out->close();
                s->out_rate = 0;
            }
            s->retry = 0;
            s->test_done = 0;
            s->test_phase = 0;
            s->test_left = rate * 13 / 10;
        }
        n = sound_test(s, n, rate);
        sound_play(s, n, rate, busy || s->test_left);
        sound_minute(s);
        if (busy || s->playing || s->test_left) {
            sound_sleep(STEP_NS);
        }
    }
    return NULL;
}

/* The end of the virtual machine */
static void sound_exit(Notifier *n, void *data)
{
    UwpSound *s = the_sound;

    if (s) {
        typeof(s->m) t = s->all;

        t.frames += s->m.frames;
        t.silent += s->m.silent;
        t.thrown += s->m.thrown;
        t.gaps += s->m.gaps;
        t.level += s->m.level;
        t.levels += s->m.levels;
        t.restarts += s->m.restarts;
        t.peak = MAX(t.peak, s->m.peak);
        t.rate = s->m.rate ? s->m.rate : t.rate;
        if (t.frames) {
            sound_line("all together", &t, s, false);
        } else {
            fprintf(stderr, "sound: no program has used the sound card\n");
        }
        if (s->out == &out_file && spk.f) {
            fflush(spk.f);
        }
    }
}

UwpSound *uwp_sound_new(UwpSoundFetch *fetch, void *opaque)
{
    static Notifier end = { .notify = sound_exit };
    UwpSound *s;

    if (the_sound || !uwp_sound_wanted()) {
        return NULL;
    }
    s = g_new0(UwpSound, 1);
    qemu_mutex_init(&s->lock);
    qemu_cond_init(&s->wake);
    s->fetch = fetch;
    s->opaque = opaque;
    s->out = &out_file;
#ifdef _WIN32
    if (!getenv("UWP_SOUND_FILE")) {
        s->out = &out_xbox;
    }
#endif
    s->delay_ms = DELAY_MS;
    s->volume[0] = s->volume[1] = 256;
    s->pcm = g_malloc(FRAMES_MAX * 4);
    s->raw = g_malloc(FRAMES_MAX * 2 * 16);
    the_sound = s;
    qemu_register_shutdown_notifier(&end);
    qemu_thread_create(&s->thread, "sound", sound_thread, s, QEMU_THREAD_DETACHED);
    return s;
}

/* On the Xbox, and in tests (see out_file).  UWP_SOUND=old: QEMU's way. */
bool uwp_sound_wanted(void)
{
#ifdef _WIN32
    char v[8];
    DWORD n = GetEnvironmentVariableA("UWP_SOUND", v, sizeof(v));

    return !(n == 3 && !strcmp(v, "old"));
#else
    return getenv("UWP_SOUND_FILE") != NULL;
#endif
}

/* These run with the lock of all devices. */

void uwp_sound_format(UwpSound *s, int rate, int channels)
{
    qemu_mutex_lock(&s->lock);
    if (s->running) {
        s->start = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        s->fetched = 0;
    }
    s->rate = MAX(8000, MIN(rate, 192000));
    s->channels = MAX(1, MIN(channels, 16));
    qemu_mutex_unlock(&s->lock);
}

void uwp_sound_run(UwpSound *s, bool running)
{
    qemu_mutex_lock(&s->lock);
    if (running && !s->running) {
        s->start = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        s->fetched = 0;
    }
    s->running = running;
    qemu_cond_signal(&s->wake);
    qemu_mutex_unlock(&s->lock);
}

void uwp_sound_volume(UwpSound *s, int left, int right)
{
    qemu_mutex_lock(&s->lock);
    if (left > 0 || right > 0) {
        s->on_purpose = s->anyway = false;
        s->unheard = 0;
    } else if (s->volume[0] || s->volume[1]) {
        s->on_purpose = s->heard >= s->rate && get_clock() - qatomic_read(&last_press) < 3 * NANOSECONDS_PER_SECOND;
    }
    s->volume[0] = MAX(0, MIN(left, 256));
    s->volume[1] = MAX(0, MIN(right, 256));
    qemu_mutex_unlock(&s->lock);
}

/* Any thread: Ctrl + Alt + Shift + S */
void uwp_sound_beep(void)
{
    UwpSound *s = the_sound;

    if (s) {
        qemu_mutex_lock(&s->lock);
        s->test = true;
        qemu_cond_signal(&s->wake);
        qemu_mutex_unlock(&s->lock);
    } else {
        fprintf(stderr, "sound test: Linux has no sound card (switch Sound in Settings)\n");
    }
}
