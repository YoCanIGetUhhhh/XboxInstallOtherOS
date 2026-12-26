/* Video decoders on the processor of the host (FFmpeg: H.264, VP9; dav1d: AV1), used by uwp_video.c. No virglrenderer headers in here. */
#ifndef UWP_VDEC_H
#define UWP_VDEC_H
#include <stdint.h>
#include <stddef.h>

struct uwp_vdec;
enum uwp_vdec_kind { UWP_VDEC_NONE, UWP_VDEC_H264, UWP_VDEC_VP9, UWP_VDEC_JPEG, UWP_VDEC_AV1 };

/* A decoded picture in three planes; bits: 8, or 10 and 12 (then every value has 16 bits); chroma_x/y: 1 if U and V have half the size */
struct uwp_vdec_pic {
    const uint8_t *data[3];
    ptrdiff_t stride[3];
    int width, height, bits, chroma_x, chroma_y;
};

struct uwp_vdec *uwp_vdec_open(enum uwp_vdec_kind kind, int width, int height, int threads);
void uwp_vdec_close(struct uwp_vdec *d);
/* One picture. The result stays valid until the next call. 0: all right */
int uwp_vdec_decode(struct uwp_vdec *d, const uint8_t *data, size_t size, struct uwp_vdec_pic *pic);

void uwp_vdec_sum(const struct uwp_vdec_pic *p, char out[33]);

#endif
