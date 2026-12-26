// Replays the pictures that a guest sent (UWP_VIDEO_DUMP), some of them damaged: nothing may be read or written outside of the buffers
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <time.h>
#include "virgl_hw.h"
#include "virgl_video_hw.h"
#include "uwp_vdec.h"
#include "uwp_av1.h"
struct rec { uint32_t h[6]; uint8_t *desc, *data; };
static struct rec *r; static int n;
static uint64_t seed = 1;
static uint32_t rnd(uint32_t m) { seed = seed * 6364136223846793005ull + 1442695040888963407ull; return (uint32_t)(seed >> 33) % m; }
static uint64_t sum;
static void look(const struct uwp_vdec_pic *p) {        // reads the whole picture like planes() does
    for (int i = 0; i < 3 && p->data[i]; i++) {
        int w = i && p->chroma_x ? (p->width + 1) / 2 : p->width, h = i && p->chroma_y ? (p->height + 1) / 2 : p->height;
        for (int y = 0; y < h; y++) for (int x = 0; x < w * (p->bits > 8 ? 2 : 1); x += 7) sum += p->data[i][y * p->stride[i] + x];
    }
}
static void damage(uint8_t *p, size_t n, int k) {
    while (k--) { size_t at = rnd(n); switch (rnd(4)) { case 0: p[at] ^= 1 << rnd(8); break; case 1: p[at] = rnd(256); break; case 2: p[at] = 0xff; break; default: p[at] = 0; } }
}
int main(int c, char **v) {
    FILE *f = fopen(v[1], "rb"); int rounds = atoi(v[2]), ok = 0, bad = 0, T = c > 4 ? atoi(v[4]) : 1; seed = atoi(v[3]);
    for (;;) {
        struct rec x; if (fread(x.h, 4, 6, f) != 6) break;
        x.desc = x.h[4] ? malloc(x.h[4]) : NULL; x.data = malloc(x.h[5]);
        if ((x.h[4] && fread(x.desc, 1, x.h[4], f) != x.h[4]) || fread(x.data, 1, x.h[5], f) != x.h[5]) break;
        r = realloc(r, (n + 1) * sizeof(*r)); r[n++] = x;
    }
    printf("%d pictures\n", n);
    for (int k = 0; k < rounds; k++) {
        struct uwp_vdec *d = NULL; struct uwp_av1 *a = NULL; int start = 0, every = 1 + rnd(12), len = 8 + rnd(40);
        // from a beginning: a record whose size differs from the one before
        for (int t = 0; t < 50; t++) { start = rnd(n); if (!start || r[start].h[0] != r[start - 1].h[0] || r[start].h[1] != r[start - 1].h[1]) break; }
        while (start && r[start].h[0] == r[start - 1].h[0] && r[start].h[1] == r[start - 1].h[1] && (!k || rnd(2000))) start--;
        if (r[start].h[0] == UWP_VDEC_AV1) a = uwp_av1_open(T); else d = uwp_vdec_open(r[start].h[0], r[start].h[1], r[start].h[2], T);
        for (int i = start; i < n && i < start + len && r[i].h[0] == r[start].h[0] && r[i].h[1] == r[start].h[1]; i++) {
            struct uwp_vdec_pic p; int e; size_t s = r[i].h[5];
            uint8_t *data = malloc(s); memcpy(data, r[i].data, s);
            if (k && !rnd(every)) damage(data, s, 1 + rnd(20));
            if (k && !rnd(30)) s = 1 + rnd(s);
            if (a) {
                struct virgl_av1_picture_desc *x = malloc(sizeof(*x)); memcpy(x, r[i].desc, sizeof(*x));
                if (k && !rnd(every)) damage((uint8_t *)x, rnd(2) ? sizeof(*x) : 700, 1 + rnd(4));
                e = uwp_av1_decode(a, x, r[i].h[3], data, s, &p); free(x);
            } else e = uwp_vdec_decode(d, data, s, &p);
            if (e) bad++; else { ok++; look(&p); }
            free(data);
        }
        if (a) uwp_av1_close(a); if (d) uwp_vdec_close(d);
        if (k % 50 == 0) { printf("round %d: %d good, %d refused\n", k, ok, bad); fflush(stdout); }
    }
    printf("done: %d good, %d refused, %llu\n", ok, bad, (unsigned long long)sum);
}
