/* AV1 for uwp_video.c, see uwp_av1.c */
#ifndef UWP_AV1_H
#define UWP_AV1_H
#include "uwp_vdec.h"
struct virgl_av1_picture_desc;
struct uwp_av1 *uwp_av1_open(int threads);
void uwp_av1_close(struct uwp_av1 *a);
/* target: number of the video buffer that gets the picture; d->ref[] are such numbers too */
int uwp_av1_decode(struct uwp_av1 *a, const struct virgl_av1_picture_desc *d, uint32_t target, const uint8_t *data, size_t size, struct uwp_vdec_pic *pic);
#endif
