/* Video decoders on the processor of the host: H.264 and VP9 with FFmpeg's decoders (LGPL). See uwp_vdec.h. */
#include "uwp_vdec.h"
#include <stdlib.h>
#include <string.h>
#include <libavcodec/avcodec.h>
#include <libavutil/frame.h>
#include <libavutil/log.h>
#include <libavutil/md5.h>

/* FFmpeg built with H.264 but without HEVC refers to this function and does not contain it. It is for data that H.264 never has. */
void ff_aom_uninit_film_grain_params(void *p);
void ff_aom_uninit_film_grain_params(void *p) { (void)p; }

struct uwp_vdec {
    AVCodecContext *av;
    AVPacket *pkt;
    AVFrame *out, *cur;      /* cur: the picture that is being decoded; the order of output does not matter here */
    int got;
    uint8_t *buf;
    size_t cap;
};

static int new_picture(AVCodecContext *c, AVFrame *f, int flags)
{
    struct uwp_vdec *d = c->opaque;
    int r = avcodec_default_get_buffer2(c, f, flags);
    av_frame_unref(d->cur);
    d->got = r >= 0 && av_frame_ref(d->cur, f) >= 0;
    return r;
}

struct uwp_vdec *uwp_vdec_open(enum uwp_vdec_kind kind, int width, int height, int threads)
{
    struct uwp_vdec *d = calloc(1, sizeof(*d));
    const AVCodec *codec = avcodec_find_decoder(kind == UWP_VDEC_H264 ? AV_CODEC_ID_H264 : kind == UWP_VDEC_JPEG ? AV_CODEC_ID_MJPEG : AV_CODEC_ID_VP9);
    if (!d || !codec) { free(d); return NULL; }
    av_log_set_level(AV_LOG_QUIET);
    d->av = avcodec_alloc_context3(codec);
    d->pkt = av_packet_alloc();
    d->out = av_frame_alloc();
    d->cur = av_frame_alloc();
    if (!d->av || !d->pkt || !d->out || !d->cur) { uwp_vdec_close(d); return NULL; }
    d->av->opaque = d;
    d->av->get_buffer2 = new_picture;
    d->av->width = d->av->coded_width = width;
    d->av->height = d->av->coded_height = height;
    d->av->thread_count = threads;
    d->av->thread_type = FF_THREAD_SLICE;
    d->av->flags |= AV_CODEC_FLAG_OUTPUT_CORRUPT | AV_CODEC_FLAG_LOW_DELAY;
    d->av->flags2 |= AV_CODEC_FLAG2_SHOW_ALL;
    if (avcodec_open2(d->av, codec, NULL) < 0) { uwp_vdec_close(d); return NULL; }
    return d;
}

void uwp_vdec_close(struct uwp_vdec *d)
{
    if (!d) return;
    avcodec_free_context(&d->av);
    av_packet_free(&d->pkt);
    av_frame_free(&d->out);
    av_frame_free(&d->cur);
    free(d->buf);
    free(d);
}

int uwp_vdec_decode(struct uwp_vdec *d, const uint8_t *data, size_t size, struct uwp_vdec_pic *pic)
{
    int i, tries, r = 0;
    if (size + AV_INPUT_BUFFER_PADDING_SIZE > d->cap) {
        size_t cap = size + size / 2 + 65536;
        uint8_t *n = realloc(d->buf, cap);
        if (!n) return -1;
        d->buf = n; d->cap = cap;
    }
    memcpy(d->buf, data, size);
    memset(d->buf + size, 0, AV_INPUT_BUFFER_PADDING_SIZE);
    d->pkt->data = d->buf; d->pkt->size = (int)size;
    d->got = 0;
    for (tries = 0; tries < 4; tries++) {
        r = avcodec_send_packet(d->av, d->pkt);
        while (avcodec_receive_frame(d->av, d->out) >= 0) av_frame_unref(d->out);
        if (r != AVERROR(EAGAIN)) break;
    }
    /* The second field of an interlaced picture goes into the picture that the first one has opened */
    if (!d->got && (r < 0 || d->av->codec_id != AV_CODEC_ID_H264)) return -1;
    if (!d->cur->data[0]) return -1;
    pic->bits = 8;
    switch (d->cur->format) {
    case AV_PIX_FMT_YUV420P10: case AV_PIX_FMT_YUV422P10: case AV_PIX_FMT_YUV444P10: pic->bits = 10; break;
    case AV_PIX_FMT_YUV420P12: case AV_PIX_FMT_YUV422P12: case AV_PIX_FMT_YUV444P12: pic->bits = 12; break;
    }
    switch (d->cur->format) {
    case AV_PIX_FMT_YUV420P: case AV_PIX_FMT_YUVJ420P: case AV_PIX_FMT_YUV420P10: case AV_PIX_FMT_YUV420P12: case AV_PIX_FMT_GRAY8:
        pic->chroma_x = pic->chroma_y = 1; break;
    case AV_PIX_FMT_YUV422P: case AV_PIX_FMT_YUVJ422P: case AV_PIX_FMT_YUV422P10: case AV_PIX_FMT_YUV422P12:
        pic->chroma_x = 1; pic->chroma_y = 0; break;
    case AV_PIX_FMT_YUV444P: case AV_PIX_FMT_YUVJ444P: case AV_PIX_FMT_YUV444P10: case AV_PIX_FMT_YUV444P12:
        pic->chroma_x = pic->chroma_y = 0; break;
    default: return -2;
    }
    pic->width = d->cur->width; pic->height = d->cur->height;
    for (i = 0; i < 3; i++) { pic->data[i] = d->cur->data[i]; pic->stride[i] = d->cur->linesize[i]; }
    return 0;
}

/* For tests: the MD5 sum of the picture as FFmpeg's "framemd5" of yuv420p has it */
void uwp_vdec_sum(const struct uwp_vdec_pic *p, char out[33])
{
    struct AVMD5 *m = av_md5_alloc();
    uint8_t r[16];
    int i, y;
    av_md5_init(m);
    for (i = 0; i < 3 && p->data[i]; i++) {
        int w = i && p->chroma_x ? (p->width + 1) / 2 : p->width, h = i && p->chroma_y ? (p->height + 1) / 2 : p->height;
        for (y = 0; y < h; y++) av_md5_update(m, p->data[i] + y * p->stride[i], (size_t)w * (p->bits > 8 ? 2 : 1));
    }
    av_md5_final(m, r);
    av_free(m);
    for (i = 0; i < 16; i++) { out[2 * i] = "0123456789abcdef"[r[i] >> 4]; out[2 * i + 1] = "0123456789abcdef"[r[i] & 15]; }
    out[32] = 0;
}
