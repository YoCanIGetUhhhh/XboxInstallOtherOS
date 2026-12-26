/*
 * AV1 with dav1d's decoder (BSD licence), for uwp_video.c.
 *
 * The guest's driver does not send the headers of the stream but what it has read from them (the picture parameters of
 * VA-API), and it names the older pictures by the video buffers that hold them. So this fills dav1d's own header structures
 * and puts the older pictures into dav1d's 8 places before every picture, instead of letting it parse a stream.
 */
#include "config.h"
#include <errno.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "common/intops.h"
#include "src/internal.h"
#include "src/cdf.h"
#include "src/data.h"
#include "src/decode.h"
#include "src/env.h"
#include "src/picture.h"
#include "src/ref.h"
#include "src/tables.h"
#include "src/fg_apply.h"
#include "virgl_video_hw.h"
#include "uwp_av1.h"

#define KEEP 24

struct older {                      /* a decoded picture and what later pictures may need from it */
    uint32_t id;                    /* number of the video buffer, 0: free */
    Dav1dThreadPicture p;
    Dav1dRef *segmap, *refmvs;
    uint8_t refpoc[7];
    CdfThreadContext cdf;
};

struct uwp_av1 {
    Dav1dContext *c;
    struct older old[KEEP];
    Dav1dPicture shown;             /* the last result, stays valid until the next call */
    uint8_t *tiles;
    size_t cap;
};

struct uwp_av1 *uwp_av1_open(int threads)
{
    struct uwp_av1 *a = calloc(1, sizeof(*a));
    Dav1dSettings s;
    if (!a) return NULL;
    dav1d_default_settings(&s);
    s.n_threads = threads;
    s.max_frame_delay = 1;
    s.apply_grain = 0;
    s.output_invisible_frames = 1;
    s.logger.callback = NULL;
    if (dav1d_open(&a->c, &s) < 0) { free(a); return NULL; }
    return a;
}

static void forget(struct older *o)
{
    if (!o->id) return;
    if (o->p.p.frame_hdr) dav1d_thread_picture_unref(&o->p);
    dav1d_cdf_thread_unref(&o->cdf);
    dav1d_ref_dec(&o->segmap);
    dav1d_ref_dec(&o->refmvs);
    memset(o, 0, sizeof(*o));
}

void uwp_av1_close(struct uwp_av1 *a)
{
    int i;
    if (!a) return;
    for (i = 0; i < KEEP; i++) forget(&a->old[i]);
    if (a->shown.data[0]) dav1d_picture_unref_internal(&a->shown);
    dav1d_close(&a->c);
    free(a->tiles);
    free(a);
}

static struct older *find(struct uwp_av1 *a, uint32_t id)
{
    int i;
    for (i = 0; id && i < KEEP; i++) if (a->old[i].id == id) return &a->old[i];
    return NULL;
}

/* place i of dav1d := the picture o */
static void set_ref(Dav1dContext *c, int i, const struct older *o)
{
    if (c->refs[i].p.p.frame_hdr) dav1d_thread_picture_unref(&c->refs[i].p);
    dav1d_cdf_thread_unref(&c->cdf[i]);
    dav1d_ref_dec(&c->refs[i].segmap);
    dav1d_ref_dec(&c->refs[i].refmvs);
    if (!o) return;
    dav1d_thread_picture_ref(&c->refs[i].p, &o->p);
    dav1d_cdf_thread_ref(&c->cdf[i], (CdfThreadContext *)&o->cdf);
    c->refs[i].segmap = o->segmap; if (o->segmap) dav1d_ref_inc(o->segmap);
    c->refs[i].refmvs = o->refmvs; if (o->refmvs) dav1d_ref_inc(o->refmvs);
    memcpy(c->refs[i].refpoc, o->refpoc, sizeof(o->refpoc));
}

static int sequence(Dav1dContext *c, const struct virgl_av1_picture_desc *d)
{
    const __typeof__(d->picture_parameter) *p = &d->picture_parameter;
    Dav1dSequenceHeader s;
    Dav1dRef *ref;
    memset(&s, 0, sizeof(s));
    s.profile = p->profile;
    s.max_width = p->max_width; s.max_height = p->max_height;
    s.layout = p->seq_info_fields.mono_chrome ? DAV1D_PIXEL_LAYOUT_I400 : DAV1D_PIXEL_LAYOUT_I420;
    s.pri = DAV1D_COLOR_PRI_UNKNOWN; s.trc = DAV1D_TRC_UNKNOWN; s.mtrx = p->matrix_coefficients; s.chr = DAV1D_CHR_UNKNOWN;
    s.hbd = p->bit_depth_idx;
    s.num_operating_points = 1;
    s.width_n_bits = s.height_n_bits = 16;
    s.sb128 = p->seq_info_fields.use_128x128_superblock;
    s.filter_intra = p->seq_info_fields.enable_filter_intra;
    s.intra_edge_filter = p->seq_info_fields.enable_intra_edge_filter;
    s.inter_intra = p->seq_info_fields.enable_interintra_compound;
    s.masked_compound = p->seq_info_fields.enable_masked_compound;
    s.warped_motion = 1;
    s.dual_filter = p->seq_info_fields.enable_dual_filter;
    s.order_hint = p->seq_info_fields.enable_order_hint;
    s.jnt_comp = p->seq_info_fields.enable_jnt_comp;
    s.ref_frame_mvs = p->seq_info_fields.ref_frame_mvs;
    s.screen_content_tools = DAV1D_ADAPTIVE;
    s.force_integer_mv = DAV1D_ADAPTIVE;
    s.order_hint_n_bits = s.order_hint ? p->order_hint_bits_minus_1 + 1 : 0;
    s.super_res = 1;
    s.cdef = p->seq_info_fields.enable_cdef;
    s.restoration = 1;
    s.ss_hor = s.ss_ver = 1;
    s.monochrome = p->seq_info_fields.mono_chrome;
    s.separate_uv_delta_q = 1;
    s.film_grain_present = p->seq_info_fields.film_grain_params_present;
    if (c->seq_hdr && !memcmp(c->seq_hdr, &s, sizeof(s))) return 0;
    ref = dav1d_ref_create_using_pool(c->seq_hdr_pool, sizeof(Dav1dSequenceHeader));
    if (!ref) return -1;
    memcpy(ref->data, &s, sizeof(s));
    dav1d_ref_dec(&c->seq_hdr_ref);
    c->seq_hdr_ref = ref;
    c->seq_hdr = ref->data;
    return 0;
}

static int log2_up(int n) { int k = 0; while ((1 << k) < n) k++; return k; }

/* As in dav1d's parse_frame_hdr(), with the values from the guest in place of bits from the stream */
static int header(Dav1dContext *c, const struct virgl_av1_picture_desc *d, Dav1dFrameHeader *h)
{
    static const Dav1dLoopfilterModeRefDeltas standard = { .mode_delta = { 0, 0 }, .ref_delta = { 1, 0, 0, 0, -1, 0, -1, -1 } };
    static const uint8_t lr[4] = { DAV1D_RESTORATION_NONE, DAV1D_RESTORATION_WIENER, DAV1D_RESTORATION_SGRPROJ, DAV1D_RESTORATION_SWITCHABLE };
    const __typeof__(d->picture_parameter) *p = &d->picture_parameter;
    const Dav1dSequenceHeader *s = c->seq_hdr;
    const Dav1dFrameHeader *pri = NULL;
    int i, k, inter, sbw, sbh, no_delta;

    h->frame_type = p->pic_info_fields.frame_type;
    inter = h->frame_type == DAV1D_FRAME_TYPE_INTER || h->frame_type == DAV1D_FRAME_TYPE_SWITCH;
    h->show_frame = p->pic_info_fields.show_frame;
    h->showable_frame = p->pic_info_fields.showable_frame;
    h->error_resilient_mode = p->pic_info_fields.error_resilient_mode;
    h->disable_cdf_update = p->pic_info_fields.disable_cdf_update;
    h->allow_screen_content_tools = p->pic_info_fields.allow_screen_content_tools;
    h->force_integer_mv = !inter || p->pic_info_fields.force_integer_mv;
    h->frame_offset = p->order_hint;
    h->primary_ref_frame = inter && !h->error_resilient_mode ? p->primary_ref_frame & 7 : DAV1D_PRIMARY_REF_NONE;
    h->refresh_frame_flags = 0xff;                   /* all places: the result is taken out of place 0 */
    h->width[1] = p->frame_width; h->height = p->frame_height;
    h->render_width = h->width[1]; h->render_height = h->height;
    h->super_res.enabled = p->pic_info_fields.use_superres;
    h->super_res.width_scale_denominator = 8;
    h->width[0] = h->width[1];
    if (h->super_res.enabled) {
        const int n = p->superres_scale_denominator;
        if (n < 9 || n > 16) return -1;
        h->super_res.width_scale_denominator = n;
        h->width[0] = imax((h->width[1] * 8 + (n >> 1)) / n, imin(16, h->width[1]));
    }
    if (h->width[1] < 1 || h->height < 1) return -1;
    h->allow_intrabc = !inter && p->pic_info_fields.allow_intrabc;
    for (i = 0; i < 7; i++) {
        h->refidx[i] = p->ref_frame_idx[i] & 7;
        if (inter && !c->refs[h->refidx[i]].p.p.frame_hdr) return -1;
    }
    if (h->primary_ref_frame != DAV1D_PRIMARY_REF_NONE) pri = c->refs[h->refidx[h->primary_ref_frame]].p.p.frame_hdr;
    if (inter) {
        h->hp = !h->force_integer_mv && p->pic_info_fields.allow_high_precision_mv;
        h->subpel_filter_mode = imin(p->interp_filter, DAV1D_FILTER_SWITCHABLE);
        h->switchable_motion_mode = p->pic_info_fields.is_motion_mode_switchable;
        h->use_ref_frame_mvs = !h->error_resilient_mode && s->order_hint && p->pic_info_fields.use_ref_frame_mvs;
    }
    h->refresh_context = !h->disable_cdf_update && !p->pic_info_fields.disable_frame_end_update_cdf;

    /* tiles */
    sbw = (h->width[0] + (64 << s->sb128) - 1) >> (6 + s->sb128);
    sbh = (h->height + (64 << s->sb128) - 1) >> (6 + s->sb128);
    h->tiling.uniform = p->pic_info_fields.uniform_tile_spacing_flag;
    h->tiling.cols = p->tile_cols; h->tiling.rows = p->tile_rows;
    if (!p->tile_cols || !p->tile_rows || p->tile_cols > DAV1D_MAX_TILE_COLS || p->tile_rows > DAV1D_MAX_TILE_ROWS) return -1;
    for (i = 0; i < p->tile_cols; i++) {
        h->tiling.col_start_sb[i] = p->tile_col_start_sb[i];
        if (p->tile_col_start_sb[i] >= (unsigned)sbw || (i && p->tile_col_start_sb[i] <= p->tile_col_start_sb[i - 1])) return -1;
    }
    for (i = 0; i < p->tile_rows; i++) {
        h->tiling.row_start_sb[i] = p->tile_row_start_sb[i];
        if (p->tile_row_start_sb[i] >= (unsigned)sbh || (i && p->tile_row_start_sb[i] <= p->tile_row_start_sb[i - 1])) return -1;
    }
    if (p->tile_col_start_sb[0] || p->tile_row_start_sb[0]) return -1;
    h->tiling.col_start_sb[i = p->tile_cols] = sbw;
    h->tiling.row_start_sb[i = p->tile_rows] = sbh;
    h->tiling.log2_cols = log2_up(p->tile_cols); h->tiling.log2_rows = log2_up(p->tile_rows);
    h->tiling.update = p->context_update_tile_id < p->tile_cols * p->tile_rows ? p->context_update_tile_id : 0;
    h->tiling.n_bytes = 4;

    /* quantization */
    h->quant.yac = p->base_qindex;
    h->quant.ydc_delta = p->y_dc_delta_q;
    h->quant.udc_delta = p->u_dc_delta_q; h->quant.uac_delta = p->u_ac_delta_q;
    h->quant.vdc_delta = p->v_dc_delta_q; h->quant.vac_delta = p->v_ac_delta_q;
    h->quant.qm = p->qmatrix_fields.using_qmatrix;
    if (h->quant.qm) { h->quant.qm_y = p->qmatrix_fields.qm_y; h->quant.qm_u = p->qmatrix_fields.qm_u; h->quant.qm_v = p->qmatrix_fields.qm_v; }

    /* segments */
    h->segmentation.enabled = p->seg_info.segment_info_fields.enabled;
    if (h->segmentation.enabled) {
        Dav1dSegmentationDataSet *t = &h->segmentation.seg_data;
        h->segmentation.update_map = !pri || p->seg_info.segment_info_fields.update_map;
        h->segmentation.temporal = pri && h->segmentation.update_map && p->seg_info.segment_info_fields.temporal_update;
        h->segmentation.update_data = !pri || p->seg_info.segment_info_fields.update_data;
        if (h->segmentation.update_data) {
            t->last_active_segid = -1;
            for (i = 0; i < DAV1D_MAX_SEGMENTS; i++) {
                Dav1dSegmentationData *g = &t->d[i];
                const int m = p->seg_info.feature_mask[i];
                const int16_t *v = p->seg_info.feature_data[i];
                if (m & 1) g->delta_q = v[0];
                if (m & 2) g->delta_lf_y_v = v[1];
                if (m & 4) g->delta_lf_y_h = v[2];
                if (m & 8) g->delta_lf_u = v[3];
                if (m & 16) g->delta_lf_v = v[4];
                g->ref = m & 32 ? v[5] & 7 : -1;
                g->skip = m >> 6 & 1;
                g->globalmv = m >> 7 & 1;
                if (m) t->last_active_segid = i;
                if (m & 0xe0) t->preskip = 1;
            }
        } else *t = pri->segmentation.seg_data;
    } else for (i = 0; i < DAV1D_MAX_SEGMENTS; i++) h->segmentation.seg_data.d[i].ref = -1;

    if (h->quant.yac) {
        h->delta.q.present = p->mode_control_fields.delta_q_present_flag;
        if (h->delta.q.present) {
            h->delta.q.res_log2 = p->mode_control_fields.log2_delta_q_res;
            h->delta.lf.present = !h->allow_intrabc && p->mode_control_fields.delta_lf_present_flag;
            if (h->delta.lf.present) {
                h->delta.lf.res_log2 = p->mode_control_fields.log2_delta_lf_res;
                h->delta.lf.multi = p->mode_control_fields.delta_lf_multi;
            }
        }
    }
    no_delta = !h->quant.ydc_delta && !h->quant.udc_delta && !h->quant.uac_delta && !h->quant.vdc_delta && !h->quant.vac_delta;
    h->all_lossless = 1;
    for (i = 0; i < DAV1D_MAX_SEGMENTS; i++) {
        h->segmentation.qidx[i] = h->segmentation.enabled ? iclip_u8(h->quant.yac + h->segmentation.seg_data.d[i].delta_q) : h->quant.yac;
        h->segmentation.lossless[i] = !h->segmentation.qidx[i] && no_delta;
        h->all_lossless &= h->segmentation.lossless[i];
    }

    /* filters */
    if (h->all_lossless || h->allow_intrabc) {
        h->loopfilter.mode_ref_delta_enabled = h->loopfilter.mode_ref_delta_update = 1;
        h->loopfilter.mode_ref_deltas = standard;
    } else {
        h->loopfilter.level_y[0] = p->filter_level[0]; h->loopfilter.level_y[1] = p->filter_level[1];
        if (!s->monochrome && (h->loopfilter.level_y[0] || h->loopfilter.level_y[1])) {
            h->loopfilter.level_u = p->filter_level_u; h->loopfilter.level_v = p->filter_level_v;
        }
        h->loopfilter.sharpness = p->loop_filter_info_fields.sharpness_level;
        h->loopfilter.mode_ref_deltas = pri ? pri->loopfilter.mode_ref_deltas : standard;
        h->loopfilter.mode_ref_delta_enabled = p->loop_filter_info_fields.mode_ref_delta_enabled;
        h->loopfilter.mode_ref_delta_update = h->loopfilter.mode_ref_delta_enabled && p->loop_filter_info_fields.mode_ref_delta_update;
        if (h->loopfilter.mode_ref_delta_update) {
            memcpy(h->loopfilter.mode_ref_deltas.ref_delta, p->ref_deltas, 8);
            memcpy(h->loopfilter.mode_ref_deltas.mode_delta, p->mode_deltas, 2);
        }
    }
    if (!h->all_lossless && s->cdef && !h->allow_intrabc) {
        h->cdef.damping = p->cdef_damping_minus_3 + 3;
        h->cdef.n_bits = p->cdef_bits & 3;
        for (i = 0; i < 1 << h->cdef.n_bits; i++) {
            h->cdef.y_strength[i] = p->cdef_y_strengths[i] & 63;
            if (!s->monochrome) h->cdef.uv_strength[i] = p->cdef_uv_strengths[i] & 63;
        }
    }
    if ((!h->all_lossless || h->super_res.enabled) && !h->allow_intrabc) {
        h->restoration.type[0] = lr[p->loop_restoration_fields.yframe_restoration_type];
        if (!s->monochrome) {
            h->restoration.type[1] = lr[p->loop_restoration_fields.cbframe_restoration_type];
            h->restoration.type[2] = lr[p->loop_restoration_fields.crframe_restoration_type];
        }
        if (h->restoration.type[0] || h->restoration.type[1] || h->restoration.type[2]) {
            h->restoration.unit_size[0] = 6 + imin(p->loop_restoration_fields.lr_unit_shift, 2);
            h->restoration.unit_size[1] = h->restoration.unit_size[0];
            if (h->restoration.type[1] || h->restoration.type[2]) h->restoration.unit_size[1] -= p->loop_restoration_fields.lr_uv_shift;
        } else h->restoration.unit_size[0] = 8;
    }

    if (!h->all_lossless) h->txfm_mode = p->mode_control_fields.tx_mode == 2 ? DAV1D_TX_SWITCHABLE : DAV1D_TX_LARGEST;
    h->switchable_comp_refs = inter && p->mode_control_fields.reference_select;
    if (h->switchable_comp_refs && s->order_hint && p->mode_control_fields.skip_mode_present) {
        /* the nearest picture before and the nearest after this one, or the two nearest before it */
        const int bits = s->order_hint_n_bits, poc = h->frame_offset;
        int before = -1, after = -1, b = 0, f = 0;
#define DIFF(x, y) get_poc_diff(bits, x, y)
        for (i = 0; i < 7; i++) {
            const int r = c->refs[h->refidx[i]].p.p.frame_hdr->frame_offset, n = DIFF(r, poc);
            if (n > 0) { if (after < 0 || DIFF(after, r) > 0) { after = r; f = i; } }
            else if (n < 0 && (before < 0 || DIFF(r, before) > 0)) { before = r; b = i; }
        }
        if (before >= 0 && after >= 0) k = f;
        else {
            int before2 = -1;
            k = -1;
            for (i = 0; before >= 0 && i < 7; i++) {
                const int r = c->refs[h->refidx[i]].p.p.frame_hdr->frame_offset;
                if (DIFF(r, before) < 0 && (before2 < 0 || DIFF(r, before2) > 0)) { before2 = r; k = i; }
            }
        }
        if (k >= 0) {
            h->skip_mode_refs[0] = imin(b, k); h->skip_mode_refs[1] = imax(b, k);
            h->skip_mode_allowed = h->skip_mode_enabled = 1;
        }
#undef DIFF
    }
    h->warp_motion = inter && !h->error_resilient_mode && p->pic_info_fields.allow_warped_motion;
    h->reduced_txtp_set = p->mode_control_fields.reduced_tx_set_used;
    for (i = 0; i < 7; i++) {
        h->gmv[i] = dav1d_default_wm_params;
        if (inter && p->wm[i].wmtype && p->wm[i].wmtype <= 3) {
            h->gmv[i].type = p->wm[i].wmtype;
            for (k = 0; k < 6; k++) h->gmv[i].matrix[k] = p->wm[i].wmmat[k];
        }
    }

    /* film grain */
    if (s->film_grain_present && (h->show_frame || h->showable_frame) && p->film_grain_info.film_grain_info_fields.apply_grain) {
        const __typeof__(p->film_grain_info) *g = &p->film_grain_info;
        Dav1dFilmGrainData *t = &h->film_grain.data;
        if (g->num_y_points > 14 || g->num_cb_points > 10 || g->num_cr_points > 10) return 0;
        h->film_grain.present = h->film_grain.update = 1;
        t->seed = g->grain_seed;
        t->num_y_points = g->num_y_points;
        for (i = 0; i < 14; i++) { t->y_points[i][0] = g->point_y_value[i]; t->y_points[i][1] = g->point_y_scaling[i]; }
        t->chroma_scaling_from_luma = g->film_grain_info_fields.chroma_scaling_from_luma;
        if (!t->chroma_scaling_from_luma) { t->num_uv_points[0] = g->num_cb_points; t->num_uv_points[1] = g->num_cr_points; }
        for (i = 0; i < 10; i++) {
            t->uv_points[0][i][0] = g->point_cb_value[i]; t->uv_points[0][i][1] = g->point_cb_scaling[i];
            t->uv_points[1][i][0] = g->point_cr_value[i]; t->uv_points[1][i][1] = g->point_cr_scaling[i];
        }
        t->scaling_shift = g->film_grain_info_fields.grain_scaling_minus_8 + 8;
        t->ar_coeff_lag = g->film_grain_info_fields.ar_coeff_lag;
        memcpy(t->ar_coeffs_y, g->ar_coeffs_y, 24);
        memcpy(t->ar_coeffs_uv[0], g->ar_coeffs_cb, 25);
        memcpy(t->ar_coeffs_uv[1], g->ar_coeffs_cr, 25);
        t->ar_coeff_shift = g->film_grain_info_fields.ar_coeff_shift_minus_6 + 6;
        t->grain_scale_shift = g->film_grain_info_fields.grain_scale_shift;
        t->uv_mult[0] = g->cb_mult - 128; t->uv_luma_mult[0] = g->cb_luma_mult - 128; t->uv_offset[0] = g->cb_offset - 256;
        t->uv_mult[1] = g->cr_mult - 128; t->uv_luma_mult[1] = g->cr_luma_mult - 128; t->uv_offset[1] = g->cr_offset - 256;
        t->overlap_flag = g->film_grain_info_fields.overlap_flag;
        t->clip_to_restricted_range = g->film_grain_info_fields.clip_to_restricted_range;
    }
    return 0;
}

static void no_free(const uint8_t *data, void *cookie) { (void)data; (void)cookie; }

/* All tiles as one group: the size of each (4 bytes) before it, except for the last */
static int tiles(struct uwp_av1 *a, const struct virgl_av1_picture_desc *d, const uint8_t *data, size_t size)
{
    const __typeof__(d->slice_parameter) *s = &d->slice_parameter;
    const int cols = d->picture_parameter.tile_cols, n = cols * d->picture_parameter.tile_rows;
    Dav1dContext *c = a->c;
    size_t total = 0, at = 0;
    int i, t;
    if (n > 256 || s->slice_count > 256) return -1;
    for (i = 0; i < s->slice_count; i++) {
        if ((size_t)s->slice_data_offset[i] + s->slice_data_size[i] > size || !s->slice_data_size[i]) return -1;
        total += s->slice_data_size[i] + 4;
    }
    if (total + 64 > a->cap) {
        uint8_t *m = realloc(a->tiles, total * 3 / 2 + 4096);
        if (!m) return -1;
        a->tiles = m; a->cap = total * 3 / 2 + 4096;
    }
    for (t = 0; t < n; t++) {
        for (i = 0; i < s->slice_count; i++) if (s->slice_data_row[i] * cols + s->slice_data_col[i] == t) break;
        if (i == s->slice_count) return -1;
        if (t < n - 1) {
            const uint32_t z = s->slice_data_size[i] - 1;
            a->tiles[at] = z; a->tiles[at + 1] = z >> 8; a->tiles[at + 2] = z >> 16; a->tiles[at + 3] = z >> 24;
            at += 4;
        }
        memcpy(a->tiles + at, data + s->slice_data_offset[i], s->slice_data_size[i]);
        at += s->slice_data_size[i];
    }
    memset(a->tiles + at, 0, 32);
    if (c->n_tile_data_alloc < 1) {
        struct Dav1dTileGroup *g = dav1d_realloc(ALLOC_TILE, c->tile, sizeof(*c->tile));
        if (!g) return -1;
        c->tile = g;
        c->n_tile_data_alloc = 1;
    }
    memset(c->tile, 0, sizeof(*c->tile));
    if (dav1d_data_wrap_internal(&c->tile[0].data, a->tiles, at, no_free, NULL) < 0) return -1;
    c->tile[0].start = 0; c->tile[0].end = n - 1;
    c->n_tile_data = 1; c->n_tiles = n;
    return 0;
}

int uwp_av1_decode(struct uwp_av1 *a, const struct virgl_av1_picture_desc *d, uint32_t target, const uint8_t *data, size_t size, struct uwp_vdec_pic *pic)
{
    Dav1dContext *c = a->c;
    struct older now, *o;
    int i, k, r;

    if (a->shown.data[0]) dav1d_picture_unref_internal(&a->shown);
    if (d->picture_parameter.bit_depth_idx > 1 || sequence(c, d)) return -1;
    for (i = 0; i < 8; i++) set_ref(c, i, find(a, d->ref[i]));
    /* pictures that are not in the list any more are never used again */
    for (k = 0; k < KEEP; k++) {
        for (i = 0; i < 8 && d->ref[i] != a->old[k].id; i++) ;
        if (i == 8) forget(&a->old[k]);
    }
    if (!c->frame_hdr_ref) c->frame_hdr_ref = dav1d_ref_create_using_pool(c->frame_hdr_pool, sizeof(Dav1dFrameHeader));
    if (!c->frame_hdr_ref) return -1;
    c->frame_hdr = c->frame_hdr_ref->data;
    memset(c->frame_hdr, 0, sizeof(*c->frame_hdr));
    if (header(c, d, c->frame_hdr) || tiles(a, d, data, size)) { c->frame_hdr = NULL; return -1; }

    r = dav1d_submit_frame(c);
    if (r < 0) {
        for (i = 0; i < c->n_tile_data; i++) dav1d_data_unref_internal(&c->tile[i].data);
        c->n_tile_data = 0;
        if (c->out.p.frame_hdr) dav1d_thread_picture_unref(&c->out);
        return -1;
    }
    /* take the picture and what belongs to it out of place 0 */
    memset(&now, 0, sizeof(now));
    now.id = target;
    if (c->refs[0].p.p.frame_hdr) {
        dav1d_thread_picture_ref(&now.p, &c->refs[0].p);
        dav1d_cdf_thread_ref(&now.cdf, &c->cdf[0]);
        now.segmap = c->refs[0].segmap; if (now.segmap) dav1d_ref_inc(now.segmap);
        now.refmvs = c->refs[0].refmvs; if (now.refmvs) dav1d_ref_inc(now.refmvs);
        memcpy(now.refpoc, c->refs[0].refpoc, sizeof(now.refpoc));
    }
    if (c->out.p.frame_hdr) dav1d_thread_picture_unref(&c->out);
    c->event_flags = 0;
    if (!now.p.p.frame_hdr) return -1;
    o = find(a, target);
    for (k = 0; !o && k < KEEP; k++) if (!a->old[k].id) o = &a->old[k];
    if (!o) o = &a->old[0];
    forget(o);
    *o = now;

    if (now.p.p.frame_hdr->film_grain.present && dav1d_apply_grain(c, &a->shown, &o->p.p) >= 0) ;
    else { if (a->shown.data[0]) dav1d_picture_unref_internal(&a->shown); dav1d_picture_ref(&a->shown, &o->p.p); }
    pic->bits = a->shown.p.bpc;
    pic->chroma_x = pic->chroma_y = 1;
    pic->width = a->shown.p.w; pic->height = a->shown.p.h;
    for (i = 0; i < 3; i++) {
        pic->data[i] = a->shown.data[i];
        pic->stride[i] = a->shown.stride[i ? 1 : 0];
    }
    if (a->shown.p.layout == DAV1D_PIXEL_LAYOUT_I400) pic->data[1] = pic->data[2] = NULL;
    return 0;
}
