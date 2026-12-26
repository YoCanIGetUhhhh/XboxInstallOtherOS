/*
 * Video decoding on the processor of the host for virglrenderer, in place of virgl_video.c (which needs VA-API).
 *
 * The guest sees a graphics card that can decode video: its driver (Mesa, "virtio_gpu") sends the compressed pictures and
 * their parameters. Here real decoders work at the full speed of the processor, not on the emulated one, and the pictures
 * go into the textures of the guest without passing through its memory.
 *
 * VP9, JPEG: the guest sends whole pictures as they are in the stream. H.264: the parameter sets (SPS, PPS) are not part of
 * what arrives, so they are written again from the picture parameters. AV1: see uwp_av1.c.
 *
 * Every decoder has a thread of its own, so nothing else waits for it: the guest goes on at once, programs decode some
 * pictures ahead. vrend_video.c puts a picture into its textures when it is ready, at the latest when something uses them
 * (uwp_video_need).
 *
 * The numbers of the profiles (VP9, AV1 ...) are not the same in all versions of Mesa: AV1 is 25 up to Mesa 25.0, 28 in 25.2
 * and 26 in 26.0. The host does not know the version, so it offers all of these numbers, and which decoder is needed is
 * seen from the first picture.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "c11/threads.h"
#include "virgl_video.h"
#include "virgl_video_hw.h"
#include "virgl_hw.h"
#include "virgl_util.h"
#include "vrend_debug.h"
#include "uwp_vdec.h"
#include "uwp_av1.h"

/* Microseconds of a clock */
static int64_t now_us(void)
{
    struct timespec t;
    timespec_get(&t, TIME_UTC);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

#define MAX_CODED (32u << 20)
#define MAX_AHEAD 24            /* pictures of one decoder that may wait */

enum state { FREE, WAITING, WORKING, FINISHED };

/* One picture on its way through the decoder */
struct job {
    struct virgl_video_codec *codec;
    struct job *next;                       /* in the queue, or in the list of unused ones */
    enum state state;
    uint8_t *data;                          /* parameter sets + the data of the picture */
    size_t size, cap;
    struct virgl_av1_picture_desc *av1;
    uint32_t target;                        /* number of the video buffer that the guest named */
    uint32_t first_new;                     /* buffers from this number on were made after the data of this picture had come */
    enum pipe_format format;                /* of the video buffer that gets the picture */
    int result;
    struct virgl_video_dma_buf out;
    uint8_t *mem[3];
    size_t mem_cap[3];
};

struct virgl_video_buffer {
    enum pipe_format format;
    uint32_t width, height, id;
    uint32_t surface;                       /* its number in the guest's driver (VASurfaceID), 0: not known; only for AV1 */
    bool guess;                             /* that number is only the most likely one */
    void *opaque;
    struct virgl_video_buffer *next;
    struct job *job;                        /* a picture for this buffer that is not in its textures yet */
};

struct virgl_video_codec {
    int number;                             /* the profile as the guest's Mesa counts */
    bool opened, good;
    enum uwp_vdec_kind kind;
    uint32_t width, height;
    void *opaque;
    struct uwp_vdec *dec;                   /* H.264, VP9, JPEG */
    struct uwp_av1 *av1;
    struct job *now;                        /* the picture that is being received */
    struct job *unused;
    /* the thread */
    bool running, stop;
    thrd_t thread;
    mtx_t lock;
    cnd_t wake, done;
    struct job *queue, *last;
    int ahead;
    /* for the log */
    unsigned pictures, errors, waits;
    int64_t work_us, wait_us, opened_us;
};

static struct virgl_video_callbacks *callbacks;
static uint32_t next_id = 1;
static struct virgl_video_buffer *buffers_list;

static struct virgl_video_buffer *buffer_by_id(uint32_t id)
{
    struct virgl_video_buffer *b;
    for (b = buffers_list; b && b->id != id; b = b->next) ;
    return b;
}

int virgl_video_init(int drm_fd, struct virgl_video_callbacks *cbs, unsigned int flags)
{
    (void)drm_fd; (void)flags;
    callbacks = cbs;
    return 0;
}

void virgl_video_destroy(void)
{
    callbacks = NULL;
}

/* What the numbers mean, for Mesa up to 25.0 | 25.1 to 25.3 | from 26.0 ("-": not shown to programs) */
static const uint8_t offered[] = {
    9,      /* H.264 baseline | the same | main */
    11,     /* H.264 main | the same | high */
    13,     /* H.264 high | the same | - */
    23,     /* VP9 | - | JPEG */
    24,     /* VP9 with 10 bits | - | VP9 */
    25,     /* AV1 | JPEG | VP9 with 10 bits */
    26,     /* AV1 professional | VP9 | AV1 */
    28,     /* - | AV1 | - */
};

int virgl_video_fill_caps(union virgl_caps *caps)
{
    unsigned i;
    caps->v2.num_video_caps = 0;
    if (!callbacks) return -1;              /* switched off */
    for (i = 0; i < ARRAY_SIZE(offered); i++) {
        struct virgl_video_caps *c = &caps->v2.video_caps[i];
        memset(c, 0, sizeof(*c));
        c->profile = offered[i];
        c->entrypoint = PIPE_VIDEO_ENTRYPOINT_BITSTREAM;
        c->max_level = offered[i] < 20 ? 52 : 0;
        c->max_width = 4096;
        c->max_height = 2304;
        c->prefered_format = VIRGL_FORMAT_NV12;
        c->max_macroblocks = 36864;
        c->npot_texture = 1;
        c->supports_progressive = 1;
    }
    caps->v2.num_video_caps = i;
    /*
     * The name of the card. FFmpeg (also the one in Firefox) asks the driver for the formats of the pictures and takes I420,
     * but Firefox can only show NV12 from a video chip, and goes back to decoding on the (emulated) processor. For one driver
     * FFmpeg does not choose a format; then Mesa makes NV12. FFmpeg knows that driver by the text below, and the guest's Mesa
     * puts the name of the host's card into the name that FFmpeg looks at. 63 characters with "virgl (...)" is the limit.
     */
    snprintf(caps->v2.renderer, sizeof(caps->v2.renderer), "Xbox Splitted-Desktop Systems VDPAU backend for VA-API");
    return 0;
}

/* The first bytes of the first picture (a key picture) tell what it is. AV1 has no mark: what arrives are only its tiles. */
static enum uwp_vdec_kind which(int number, const uint8_t *d, size_t n)
{
    if (n >= 5 && d[0] == 0 && d[1] == 0 && (d[2] == 1 || (d[2] == 0 && d[3] == 1))) {
        int t = d[2] == 1 ? d[3] : d[4];
        return (t & 0x80) == 0 && ((t & 31) == 1 || (t & 31) == 5) ? UWP_VDEC_H264 : UWP_VDEC_NONE;
    }
    if (n >= 3 && d[0] == 0xff && d[1] == 0xd8 && d[2] == 0xff) return UWP_VDEC_JPEG;
    if (n >= 5 && d[0] >> 6 == 2) {
        uint32_t b = (uint32_t)d[1] << 24 | d[2] << 16 | d[3] << 8 | d[4];
        if (b >> 8 == 0x498342 || (b << 1) >> 8 == 0x498342) return UWP_VDEC_VP9;       /* profile 3 has one bit more */
    }
    return number == 23 || number == 24 ? UWP_VDEC_VP9 : UWP_VDEC_AV1;
}

static bool room(uint8_t **p, size_t *cap, size_t n)
{
    if (n <= *cap) return true;
    free(*p);
    *p = malloc(n);
    *cap = *p ? n : 0;
    return *p != NULL;
}

/* One plane of a picture as the video buffer wants it. b != NULL: a and b in turns (U and V of NV12 and P010). */
static bool plane(struct virgl_video_dma_buf_plane *t, uint8_t **buf, size_t *cap, const uint8_t *a, const uint8_t *b, ptrdiff_t stride,
                  int w, int h, int sx, int sy, int bits, int bytes)
{
    const int n = b ? 2 : 1, up = 16 - bits, down = bits - 8;
    int x, y;
    t->w = w; t->h = h; t->values = n; t->bytes = bytes;
    t->pitch = (uint32_t)w * n * bytes;
    if (!room(buf, cap, (size_t)t->pitch * h)) return false;
    t->data = *buf;
    for (y = 0; y < h; y++) {
        const uint8_t *a8 = a + (y << sy) * stride, *b8 = b + (y << sy) * stride;
        const uint16_t *a16 = (const uint16_t *)a8, *b16 = (const uint16_t *)b8;
        uint8_t *t8 = *buf + (size_t)y * t->pitch;
        uint16_t *t16 = (uint16_t *)t8;
        if (n == 2) {
            if (bytes == 1 && bits == 8 && !sx) for (x = 0; x < w; x++) { t8[2 * x] = a8[x]; t8[2 * x + 1] = b8[x]; }
            else if (bytes == 1 && bits == 8) for (x = 0; x < w; x++) { t8[2 * x] = a8[x << sx]; t8[2 * x + 1] = b8[x << sx]; }
            else if (bytes == 1) for (x = 0; x < w; x++) { t8[2 * x] = a16[x << sx] >> down; t8[2 * x + 1] = b16[x << sx] >> down; }
            else if (bits == 8) for (x = 0; x < w; x++) { t16[2 * x] = a8[x << sx] << 8; t16[2 * x + 1] = b8[x << sx] << 8; }
            else for (x = 0; x < w; x++) { t16[2 * x] = a16[x << sx] << up; t16[2 * x + 1] = b16[x << sx] << up; }
        } else {
            if (bytes == 1 && bits == 8 && !sx) memcpy(t8, a8, w);
            else if (bytes == 1 && bits == 8) for (x = 0; x < w; x++) t8[x] = a8[x << sx];
            else if (bytes == 1) for (x = 0; x < w; x++) t8[x] = a16[x << sx] >> down;
            else if (bits == 8) for (x = 0; x < w; x++) t16[x] = a8[x << sx] << 8;
            else for (x = 0; x < w; x++) t16[x] = a16[x << sx] << up;
        }
    }
    return true;
}

/* The decoded picture (Y, U and V in three planes) in the planes of the video buffer's format */
static bool planes(struct job *j, const struct uwp_vdec_pic *p)
{
    const int w = (p->width + 1) / 2, h = (p->height + 1) / 2, sx = 1 - p->chroma_x, sy = 1 - p->chroma_y, bytes = j->format == PIPE_FORMAT_P010 ? 2 : 1;
    struct virgl_video_dma_buf *d = &j->out;
    uint8_t grey[4096];
    const uint8_t *cu = p->data[1], *cv = p->data[2];
    ptrdiff_t stride = p->stride[1];
    int bits = p->bits, gsx = sx, gsy = sy;
    d->width = p->width; d->height = p->height;
    if (!plane(&d->planes[0], &j->mem[0], &j->mem_cap[0], p->data[0], NULL, p->stride[0], p->width, p->height, 0, 0, p->bits, bytes)) return false;
    if (!cu || !cv) {                                   /* black and white */
        if (w > (int)sizeof(grey)) return false;
        memset(grey, 128, sizeof(grey));
        cu = cv = grey; stride = 0; bits = 8; gsx = gsy = 0;
    }
    if (j->format == PIPE_FORMAT_NV12 || j->format == PIPE_FORMAT_P010) {
        d->num_planes = 2;
        return plane(&d->planes[1], &j->mem[1], &j->mem_cap[1], cu, cv, stride, w, h, gsx, gsy, bits, bytes);
    }
    d->num_planes = 3;
    if (j->format == PIPE_FORMAT_YV12) { const uint8_t *t = cu; cu = cv; cv = t; }                /* here V comes first */
    return plane(&d->planes[1], &j->mem[1], &j->mem_cap[1], cu, NULL, stride, w, h, gsx, gsy, bits, bytes) &&
           plane(&d->planes[2], &j->mem[2], &j->mem_cap[2], cv, NULL, stride, w, h, gsx, gsy, bits, bytes);
}

/* ---- the decoder and its thread ---- */
static void work(struct virgl_video_codec *c, struct job *j)
{
    struct uwp_vdec_pic pic;
    int64_t t = now_us();
    int r;
    if (c->av1) r = uwp_av1_decode(c->av1, j->av1, j->target, j->data, j->size, &pic);
    else r = uwp_vdec_decode(c->dec, j->data, j->size, &pic);
#ifndef _WIN32
    if (getenv("UWP_VIDEO_DUMP")) {         /* for tests of the decoders alone (fuzz.c) */
        FILE *f = fopen(getenv("UWP_VIDEO_DUMP"), "ab");
        uint32_t h[6] = { c->kind, c->width, c->height, j->target, c->av1 ? sizeof(*j->av1) : 0, j->size };
        if (f) { fwrite(h, 4, 6, f); if (h[4]) fwrite(j->av1, 1, h[4], f); fwrite(j->data, 1, j->size, f); fclose(f); }
    }
    if (getenv("UWP_VIDEO_DEBUG")) {
        char sum[33] = "";
        if (!r) uwp_vdec_sum(&pic, sum);
        virgl_error("video: picture %u of %p: result %d, %s\n", c->pictures + 1, (void *)c, r, sum);
    }
#endif
    if (!r && !planes(j, &pic)) r = -3;
    j->result = r;
    c->pictures++;                          /* only this thread writes these */
    if (r) {
        if (!c->errors++) virgl_error("video: picture %u could not be decoded (%d)\n", c->pictures, r);
    } else c->good = true;
    c->work_us += now_us() - t;
}

#ifdef _WIN32
__declspec(dllimport) void *__stdcall GetCurrentThread(void);
__declspec(dllimport) int __stdcall SetThreadPriority(void *thread, int priority);
#endif

static int thread(void *arg)
{
    struct virgl_video_codec *c = arg;
#ifdef _WIN32
    SetThreadPriority(GetCurrentThread(), 1);       /* above normal: see build_decoders.sh */
#endif
    mtx_lock(&c->lock);
    for (;;) {
        struct job *j;
        while (!c->queue && !c->stop) cnd_wait(&c->wake, &c->lock);
        j = c->queue;
        if (!j) break;
        c->queue = j->next;
        if (!c->queue) c->last = NULL;
        j->state = WORKING;
        mtx_unlock(&c->lock);
        work(c, j);
        mtx_lock(&c->lock);
        j->state = FINISHED;
        cnd_broadcast(&c->done);
    }
    mtx_unlock(&c->lock);
    return 0;
}

static void stop_thread(struct virgl_video_codec *c)
{
    if (!c->running) return;
    mtx_lock(&c->lock);
    c->stop = true;
    cnd_broadcast(&c->wake);
    mtx_unlock(&c->lock);
    thrd_join(c->thread, NULL);
    c->running = c->stop = false;
}

static void close_decoder(struct virgl_video_codec *c)
{
    stop_thread(c);
    if (c->dec) uwp_vdec_close(c->dec);
    if (c->av1) uwp_av1_close(c->av1);
    c->dec = NULL; c->av1 = NULL;
    c->opened = false;
    c->kind = UWP_VDEC_NONE;
}

struct virgl_video_codec *virgl_video_create_codec(const struct virgl_video_create_codec_args *args)
{
    struct virgl_video_codec *c;
    if (args->entrypoint != PIPE_VIDEO_ENTRYPOINT_BITSTREAM) return NULL;
    c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->number = args->profile;
    c->width = args->width;
    c->height = args->height;
    c->opaque = args->opaque;
    mtx_init(&c->lock, mtx_plain);
    cnd_init(&c->wake);
    cnd_init(&c->done);
    return c;
}

/* Called by vrend_video.c before the picture parameters are used */
void uwp_video_open(struct virgl_video_codec *c, const void *data, size_t size)
{
    static const char *const names[] = { "unknown data", "H.264", "VP9", "JPEG", "AV1" };
    const uint8_t *d = data;
    if (c->opened) return;
    c->opened = true;
    c->opened_us = now_us();
    c->kind = which(c->number, data, size);
    /* a second thread works on another tile or slice of a big picture */
    if (c->kind == UWP_VDEC_AV1) c->av1 = uwp_av1_open(c->width >= 1600 ? 2 : 1);
    else if (c->kind != UWP_VDEC_NONE) c->dec = uwp_vdec_open(c->kind, c->width, c->height, c->width >= 1600 ? 2 : 1);
    if (c->dec || c->av1) c->running = thrd_create(&c->thread, thread, c) == thrd_success;
    virgl_error("video: %s, %ux%u%s (number %d, %u bytes: %02x %02x %02x %02x)\n", names[c->kind], c->width, c->height, c->running ? "" : ": no decoder",
                c->number, (unsigned)size, size > 3 ? d[0] : 0, size > 3 ? d[1] : 0, size > 3 ? d[2] : 0, size > 3 ? d[3] : 0);
    if (!c->running) { close_decoder(c); c->opened = true; }
}

static void free_jobs(struct job *j)
{
    while (j) {
        struct job *n = j->next;
        int i;
        for (i = 0; i < 3; i++) free(j->mem[i]);
        free(j->data);
        free(j->av1);
        free(j);
        j = n;
    }
}

void virgl_video_destroy_codec(struct virgl_video_codec *c)
{
    struct virgl_video_buffer *b;
    if (!c) return;
    close_decoder(c);                       /* works off what is still in the queue */
    for (b = buffers_list; b; b = b->next) if (b->job && b->job->codec == c) uwp_video_done(b);
    if (c->pictures) virgl_error("video: decoder closed after %u pictures in %.1f s, %u with errors, %.1f ms for a picture; %u times something had to wait for one, %d ms in total\n",
                                 c->pictures, (now_us() - c->opened_us) / 1e6, c->errors, c->work_us / 1000.0 / c->pictures, c->waits, (int)(c->wait_us / 1000));
    free_jobs(c->unused);
    free_jobs(c->now);
    cnd_destroy(&c->done);
    cnd_destroy(&c->wake);
    mtx_destroy(&c->lock);
    free(c);
}

/* The profile as virglrenderer counts */
enum pipe_video_profile virgl_video_codec_profile(const struct virgl_video_codec *c)
{
    static const enum pipe_video_profile p[] = { PIPE_VIDEO_PROFILE_UNKNOWN, PIPE_VIDEO_PROFILE_MPEG4_AVC_HIGH, PIPE_VIDEO_PROFILE_VP9_PROFILE0,
                                                 PIPE_VIDEO_PROFILE_JPEG_BASELINE, PIPE_VIDEO_PROFILE_AV1_MAIN };
    return p[c->kind];
}
void *virgl_video_codec_opaque_data(struct virgl_video_codec *c) { return c->opaque; }

/* ---- video buffers ---- */
struct virgl_video_buffer *virgl_video_create_buffer(const struct virgl_video_create_buffer_args *args)
{
    struct virgl_video_buffer *b;
    if (args->format != PIPE_FORMAT_NV12 && args->format != PIPE_FORMAT_P010 && args->format != PIPE_FORMAT_YV12 && args->format != PIPE_FORMAT_IYUV) {
        return NULL;                /* no decoder makes this; GStreamer tries out many formats when it starts */
    }
    b = calloc(1, sizeof(*b));
    if (!b) return NULL;
    b->format = args->format;
    b->width = args->width;
    b->height = args->height;
    b->opaque = args->opaque;
    b->id = next_id++;
    b->next = buffers_list;
    buffers_list = b;
    return b;
}

void virgl_video_destroy_buffer(struct virgl_video_buffer *b)
{
    struct virgl_video_buffer **p;
    if (b->job) { uwp_video_take(b, true); uwp_video_done(b); }
    for (p = &buffers_list; *p && *p != b; p = &(*p)->next) ;
    if (*p) *p = b->next;
    free(b);
}
uint32_t virgl_video_buffer_id(const struct virgl_video_buffer *b) { return b ? b->id : 0; }
void *virgl_video_buffer_opaque_data(struct virgl_video_buffer *b) { return b ? b->opaque : NULL; }

/* The picture for this buffer when it is ready, else NULL; wait: until it is. After use: uwp_video_done(). out->num_planes is 0
 * if it could not be decoded. */
const struct virgl_video_dma_buf *uwp_video_take(struct virgl_video_buffer *b, bool wait)
{
    struct job *j = b->job;
    struct virgl_video_codec *c;
    if (!j) return NULL;
    c = j->codec;
    mtx_lock(&c->lock);
    if (j->state != FINISHED && wait) {
        int64_t t = now_us();
        while (j->state != FINISHED) cnd_wait(&c->done, &c->lock);
        c->waits++;
        c->wait_us += now_us() - t;
    }
    if (j->state != FINISHED) j = NULL;
    mtx_unlock(&c->lock);
    if (!j) return NULL;
    if (j->result) j->out.num_planes = 0;
    j->out.buf = b;
    j->out.flags = VIRGL_VIDEO_DMABUF_READ_ONLY;
    return &j->out;
}

void uwp_video_done(struct virgl_video_buffer *b)
{
    struct job *j = b->job;
    if (!j) return;
    b->job = NULL;
    j->state = FREE;
    j->next = j->codec->unused;
    j->codec->unused = j;
    j->codec->ahead--;
}

/* ---- H.264: writing the parameter sets ---- */
struct bits { uint8_t *p; size_t n, cap; uint32_t acc; int left; int zeros; };

static void put_byte(struct bits *b, uint8_t v)
{
    if (b->zeros >= 2 && v <= 3 && b->n < b->cap) { b->p[b->n++] = 3; b->zeros = 0; }   /* emulation prevention */
    if (b->n < b->cap) b->p[b->n++] = v;
    b->zeros = v ? 0 : b->zeros + 1;
}
static void u(struct bits *b, int n, uint32_t v)
{
    while (n-- > 0) {
        b->acc = b->acc << 1 | (v >> n & 1);
        if (--b->left == 0) { put_byte(b, (uint8_t)b->acc); b->acc = 0; b->left = 8; }
    }
}
static void ue(struct bits *b, uint32_t v)
{
    int n = 0;
    v++;
    while (v >> n > 1) n++;
    u(b, n, 0);
    u(b, n + 1, v);
}
static void se(struct bits *b, int32_t v) { ue(b, v > 0 ? (uint32_t)v * 2 - 1 : (uint32_t)-v * 2); }
static void nal_start(struct bits *b, uint8_t type)
{
    static const uint8_t s[] = { 0, 0, 0, 1 };
    if (b->n + 5 <= b->cap) { memcpy(b->p + b->n, s, 4); b->p[b->n + 4] = type; b->n += 5; }
    b->acc = 0; b->left = 8; b->zeros = 0;
}
static void nal_end(struct bits *b) { u(b, 1, 1); while (b->left != 8) u(b, 1, 0); }

static const uint8_t zigzag4[16] = { 0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15 };
static const uint8_t zigzag8[64] = {
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63
};
static void scaling_list(struct bits *b, const uint8_t *list, const uint8_t *scan, int n)
{
    int last = 8, i;
    u(b, 1, 1);
    for (i = 0; i < n; i++) {
        int v = list[scan[i]] ? list[scan[i]] : 16;      /* 0 would mean "use the default list" */
        se(b, (int8_t)(v - last));
        last = v;
    }
}
static bool flat_lists(const struct virgl_h264_pps *p)
{
    unsigned i, j;
    for (i = 0; i < 6; i++) for (j = 0; j < 16; j++) if (p->ScalingList4x4[i][j] != 16) return false;
    if (p->transform_8x8_mode_flag) for (i = 0; i < 2; i++) for (j = 0; j < 64; j++) if (p->ScalingList8x8[i][j] != 16) return false;
    return true;
}

/* The number of the PPS that the first slice uses */
static uint32_t slice_pps_id(const uint8_t *d, size_t n)
{
    size_t i;
    for (i = 0; i + 4 < n; i++) {
        if (d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1 && ((d[i + 3] & 31) == 1 || (d[i + 3] & 31) == 5)) {
            uint8_t raw[16];
            unsigned k, m = 0, zeros = 0, pos = 0;
            uint32_t v = 0;
            for (k = 0; k < 24 && i + 4 + k < n && m < sizeof(raw); k++) {
                uint8_t x = d[i + 4 + k];
                if (zeros >= 2 && x == 3) { zeros = 0; continue; }
                zeros = x ? 0 : zeros + 1;
                raw[m++] = x;
            }
            for (k = 0; k < 3; k++) {                    /* first_mb_in_slice, slice_type, pic_parameter_set_id */
                unsigned z = 0;
                while (pos < m * 8 && !(raw[pos >> 3] >> (7 - (pos & 7)) & 1)) { z++; pos++; }
                pos++;
                v = 1;
                while (z--) { v = v << 1 | (pos < m * 8 ? raw[pos >> 3] >> (7 - (pos & 7)) & 1 : 0); pos++; }
                v--;
            }
            return v < 256 ? v : 0;
        }
    }
    return 0;
}

static size_t h264_headers(struct virgl_video_codec *c, const struct virgl_h264_picture_desc *d, uint32_t pps_id, uint8_t *out, size_t cap)
{
    const struct virgl_h264_pps *p = &d->pps;
    const struct virgl_h264_sps *s = &p->sps;
    struct bits b = { out, 0, cap, 0, 8, 0 };
    uint32_t mbw = (c->width + 15) / 16, mbh = (c->height + 15) / 16;
    unsigned i, chroma = s->chroma_format_idc ? s->chroma_format_idc : 1;

    nal_start(&b, 0x67);
    u(&b, 8, 100); u(&b, 8, 0); u(&b, 8, 52);           /* High profile: it contains Main and constrained Baseline */
    ue(&b, 0);
    ue(&b, chroma);
    if (chroma == 3) u(&b, 1, s->separate_colour_plane_flag);
    ue(&b, s->bit_depth_luma_minus8); ue(&b, s->bit_depth_chroma_minus8);
    u(&b, 1, 0); u(&b, 1, 0);
    ue(&b, s->log2_max_frame_num_minus4);
    ue(&b, s->pic_order_cnt_type);
    if (s->pic_order_cnt_type == 0) ue(&b, s->log2_max_pic_order_cnt_lsb_minus4);
    else if (s->pic_order_cnt_type == 1) {
        u(&b, 1, s->delta_pic_order_always_zero_flag);
        se(&b, s->offset_for_non_ref_pic); se(&b, s->offset_for_top_to_bottom_field);
        ue(&b, s->num_ref_frames_in_pic_order_cnt_cycle);
        for (i = 0; i < s->num_ref_frames_in_pic_order_cnt_cycle; i++) se(&b, s->offset_for_ref_frame[i]);
    }
    ue(&b, d->num_ref_frames ? d->num_ref_frames : s->max_num_ref_frames);
    u(&b, 1, 1);
    ue(&b, mbw - 1);
    ue(&b, (s->frame_mbs_only_flag ? mbh : (mbh + 1) / 2) - 1);
    u(&b, 1, s->frame_mbs_only_flag);
    if (!s->frame_mbs_only_flag) u(&b, 1, s->mb_adaptive_frame_field_flag);
    u(&b, 1, s->direct_8x8_inference_flag);
    u(&b, 1, 0); u(&b, 1, 0);
    nal_end(&b);

    nal_start(&b, 0x68);
    ue(&b, pps_id); ue(&b, 0);
    u(&b, 1, p->entropy_coding_mode_flag);
    u(&b, 1, p->bottom_field_pic_order_in_frame_present_flag);
    ue(&b, 0);
    ue(&b, d->num_ref_idx_l0_active_minus1); ue(&b, d->num_ref_idx_l1_active_minus1);
    u(&b, 1, p->weighted_pred_flag); u(&b, 2, p->weighted_bipred_idc);
    se(&b, p->pic_init_qp_minus26); se(&b, p->pic_init_qs_minus26); se(&b, p->chroma_qp_index_offset);
    u(&b, 1, p->deblocking_filter_control_present_flag);
    u(&b, 1, p->constrained_intra_pred_flag);
    u(&b, 1, p->redundant_pic_cnt_present_flag);
    u(&b, 1, p->transform_8x8_mode_flag);
    if (flat_lists(p)) u(&b, 1, 0);
    else {
        u(&b, 1, 1);
        for (i = 0; i < 6; i++) scaling_list(&b, p->ScalingList4x4[i], zigzag4, 16);
        if (p->transform_8x8_mode_flag) for (i = 0; i < (chroma == 3 ? 6u : 2u); i++) scaling_list(&b, p->ScalingList8x8[i], zigzag8, 64);
    }
    se(&b, p->second_chroma_qp_index_offset);
    nal_end(&b);
    return b.n;
}

/* ---- pictures ---- */
static struct job *new_job(struct virgl_video_codec *c)
{
    struct job *j = c->unused;
    if (j) c->unused = j->next;
    else j = calloc(1, sizeof(*j));
    if (!j) return NULL;
    j->codec = c;
    j->next = NULL;
    j->size = 0;
    return j;
}

static bool more(struct job *j, size_t n)
{
    if (j->size + n > MAX_CODED) return false;
    if (j->size + n > j->cap) {
        size_t cap = (j->size + n) * 3 / 2 + 4096;
        uint8_t *p = realloc(j->data, cap);
        if (!p) return false;
        j->data = p; j->cap = cap;
    }
    return true;
}

int virgl_video_begin_frame(struct virgl_video_codec *c, struct virgl_video_buffer *target)
{
    (void)target;
    if (c->now) c->now->size = 0;
    return 0;
}

int virgl_video_decode_bitstream(struct virgl_video_codec *c, struct virgl_video_buffer *target, const union virgl_picture_desc *desc,
                                 unsigned num_buffers, const void * const *buffers, const unsigned *sizes)
{
    struct job *j;
    unsigned i;
    (void)target;
    if (!c->now) c->now = new_job(c);
    j = c->now;
    if (!j) return -1;
    if (c->kind == UWP_VDEC_AV1) {
        if (!j->av1) j->av1 = malloc(sizeof(*j->av1));
        if (!j->av1) return -1;
        *j->av1 = desc->av1;
        j->first_new = next_id;
    }
    for (i = 0; i < num_buffers; i++) {
        if (c->kind == UWP_VDEC_H264 && j->size == 0) {
            if (!more(j, 4096)) return -1;
            j->size = h264_headers(c, &desc->h264, slice_pps_id(buffers[i], sizes[i]), j->data, 4096);
        }
        if (!more(j, sizes[i])) return -1;
        memcpy(j->data + j->size, buffers[i], sizes[i]);
        j->size += sizes[i];
    }
    return 0;
}

int virgl_video_encode_bitstream(struct virgl_video_codec *c, struct virgl_video_buffer *source, const union virgl_picture_desc *desc)
{
    (void)c; (void)source; (void)desc;
    return -1;
}

/*
 * The buffer that will get the picture that is being received.
 *
 * AV1 with film grain: the picture with the grain is shown, the plain one is kept for the pictures after it, so there are two
 * buffers. The guest names the plain one. The other should be in film_grain_target, but the driver finds it out only after it has
 * sent the parameters, so that is 0. What it does send is the number of that surface in its own table (current_frame_id). A
 * surface gets its buffer with its first use, for this one between the data and the end of the picture. The plain one is made by
 * FFmpeg right after it, so its number is the next, or any free one if the other is older.
 */
struct virgl_video_buffer *uwp_video_goal(struct virgl_video_codec *c, struct virgl_video_buffer *target)
{
    struct virgl_video_buffer *b, *known = NULL, *fresh = NULL, *likely = NULL;
    const struct virgl_av1_picture_desc *d;
    uint32_t id, top = 0;
    if (!c->av1 || !c->now || !c->now->av1) return target;
    d = c->now->av1;
    id = d->picture_parameter.current_frame_id;
    if (!d->picture_parameter.film_grain_info.film_grain_info_fields.apply_grain) {
        target->surface = id;
        target->guess = false;
        return target;
    }
    if (d->film_grain_target && (b = buffer_by_id(d->film_grain_target))) return b;
    for (b = buffers_list; b; b = b->next) {
        if (b == target || uwp_video_ctx(NULL, b) != uwp_video_ctx(c, NULL)) continue;
        if (b->id >= c->now->first_new) fresh = b;
        else if (b->surface == id) known = b;
        else if (!b->surface || b->guess) likely = b;                                       /* the oldest of them: it is the last in the list */
        if (b->surface > top) top = b->surface;
    }
    if (!target->surface) {
        target->guess = !fresh && id < top;
        target->surface = (target->guess ? top : id) + 1;
    }
    if (fresh && known) known->surface = 0;
    if (!fresh) fresh = known ? known : likely;
    if (!fresh) return target;
    fresh->surface = id;
    fresh->guess = false;
#ifndef _WIN32
    if (getenv("UWP_VIDEO_DEBUG")) virgl_error("video: grain: target %u (surface %u), shown surface %u: buffer %u%s, top %u, showable %d show %d\n", target->id, target->surface, id,
        fresh->id, fresh->id >= c->now->first_new ? " new" : known ? "" : " LIKELY", top, d->picture_parameter.pic_info_fields.showable_frame, d->picture_parameter.pic_info_fields.show_frame);
#endif
    return fresh;
}

/* Gives the picture to the thread. The buffer must not wait for another one (vrend_video.c sees to that). */
int uwp_video_end_frame(struct virgl_video_codec *c, struct virgl_video_buffer *target, struct virgl_video_buffer *goal)
{
    struct job *j = c->now;
    if (!j || !j->size) return -1;
    if (!c->running || goal->job) { j->size = 0; return -1; }
    c->now = NULL;
    j->target = target->id;
    j->format = goal->format;
    j->result = -1;
    j->next = NULL;
    goal->job = j;
    c->ahead++;
    mtx_lock(&c->lock);
    j->state = WAITING;
    if (c->last) c->last->next = j; else c->queue = j;
    c->last = j;
    cnd_signal(&c->wake);
    mtx_unlock(&c->lock);
    return 0;
}

/* The decoder of the picture that this buffer waits for */
const struct virgl_video_codec *uwp_video_codec(const struct virgl_video_buffer *b) { return b->job ? b->job->codec : NULL; }

/* True if this decoder has so many pictures waiting that the oldest should be fetched first */
bool uwp_video_full(const struct virgl_video_codec *c) { return c->ahead >= MAX_AHEAD; }
