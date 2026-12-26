# Video decoding on the host's processor for virglrenderer: puts uwp_video.c in the place of virgl_video.c (VA-API).
# Usage: python patch_video.py <virgl-src> <folder with uwp_video.c, uwp_vdec.h and uwp_av1.h>
import re, shutil, sys
src, own = sys.argv[1], sys.argv[2]


def edit(path, *subs):
    p = src + "/" + path
    t = open(p, encoding="utf-8", errors="replace").read()
    for pattern, new, what in subs:
        t, n = re.subn(pattern, new, t, flags=re.S)
        if n != 1:
            sys.exit("PATCH FAILED: video, %s, %s: expected 1 match, found %d" % (path, what, n))
    open(p, "w", encoding="utf-8", newline="\n").write(t)


for f in ("uwp_video.c", "uwp_vdec.h", "uwp_av1.h"):
    shutil.copy(own + "/" + f, src + "/src/vrend/" + f)
edit("meson.build",
     (r"  libva_dep = dependency\('libva'\)\n  libvadrm_dep = dependency\('libva-drm'\)\n", "", "libva"),
     (r"required: with_drm_renderers or get_option\('video'\)", "required: with_drm_renderers", "libdrm"))
edit("src/meson.build",
     (r"'vrend/virgl_video\.c'", "'vrend/uwp_video.c'", "source"),
     (r"\n  virgl_depends \+= \[libva_dep, libvadrm_dep\]", "", "dependencies"))

# ---- Pictures in memory, decoded in the background ----
edit("src/vrend/virgl_video.h",
     (r"(struct virgl_video_dma_buf_plane \{\n)",
      r"\1        const void *data;       /* the plane in memory, from uwp_video.c */\n        uint32_t w, h;          /* its size */\n        int values, bytes;      /* values for a dot, bytes for a value */\n", "plane"),
     (r"(\n#endif /\* VIRGL_VIDEO_H \*/)", r"""
/* uwp_video.c */
void uwp_video_open(struct virgl_video_codec *c, const void *data, size_t size);
struct virgl_video_buffer *uwp_video_goal(struct virgl_video_codec *c, struct virgl_video_buffer *target);
int uwp_video_end_frame(struct virgl_video_codec *c, struct virgl_video_buffer *target, struct virgl_video_buffer *goal);
const void *uwp_video_ctx(struct virgl_video_codec *c, struct virgl_video_buffer *b);           /* in vrend_video.c */
const struct virgl_video_codec *uwp_video_codec(const struct virgl_video_buffer *b);
bool uwp_video_full(const struct virgl_video_codec *c);
const struct virgl_video_dma_buf *uwp_video_take(struct virgl_video_buffer *b, bool wait);
void uwp_video_done(struct virgl_video_buffer *b);
\1""", "declaration"))
edit("src/vrend/vrend_renderer.h",
     (r"(\nstruct vrend_resource \{\n   struct pipe_resource base;\n)",
      r"\1   bool uwp_saved;            /* ptr has what was in the memory of the guest before it was taken away */\n   void *uwp_pending;         /* the video buffer whose picture is still being decoded for this texture */\n", "resource"),
     (r"(\n#define VIRGL_TEXTURE_NEED_SWIZZLE )", r"""
#ifdef ENABLE_VIDEO
/* vrend_video.c: before something reads or writes a texture, the picture that is decoded for it must be there */
extern int uwp_video_pending;
void uwp_video_need(struct vrend_resource *res);
void uwp_video_gone(struct vrend_resource *res);
void uwp_video_poll(void);
#define UWP_VIDEO_NEED(res) do { if (uwp_video_pending && (res)->uwp_pending) uwp_video_need(res); } while (0)
#else
#define UWP_VIDEO_NEED(res) do { } while (0)
#endif
\1""", "declaration"))
edit("src/vrend/vrend_video.c",
     # The numbers of the profiles differ between versions of Mesa: accept all, and look at the data before the parameters are used.
     (r"\s*profile >= PIPE_VIDEO_PROFILE_MAX\)", " profile >= 64)", "numbers"),
     (r"(\n    modify_picture_desc\(cdc, tgt, &desc\);)", r"\n    if (num_bs) uwp_video_open(cdc->codec, bs_buffers[0], bs_sizes[0]);\1", "open"),
     (r"(\nstruct vrend_video_plane \{\n)", r"\1    struct vrend_resource *pending;     /* texture that waits for the picture */\n", "plane"),
     # Framebuffers belong to one OpenGL context. When a program ended, those of its video buffers were deleted while the context
     # of the screen was in use: the numbers met the framebuffers of the screen, and the picture stood still. Nothing here needs them.
     (r"\n        glGenFramebuffers\(1, &plane->framebuffer\);", "", "no framebuffer, 1"),
     (r"\n        glDeleteFramebuffers\(1, &plane->framebuffer\);", "", "no framebuffer, 2"),
     (r"(\nstruct vrend_video_buffer \{\n)", r"\1    struct list_head pending;           /* in uwp_list, while is_pending */\n    bool is_pending;\n", "buffer"),
     (r"(\nstatic struct vrend_video_codec \*vrend_video_codec\()", r"""
/* ---- Pictures that are decoded in the background (uwp_video.c) ---- */
int uwp_video_pending;                  /* how many are not in their textures yet */
static struct list_head uwp_list;       /* their buffers, the oldest first */

/* Puts the picture into the textures of the buffer when it is ready (wait: when it is). Whatever OpenGL context is in use. */
static void uwp_put(struct vrend_video_buffer *buf, bool wait)
{
    const struct virgl_video_dma_buf *d = uwp_video_take(buf->buffer, wait);
    GLint tex = 0, pbo = 0;
    unsigned i;
    if (!d) return;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &tex);
    glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &pbo);
    if (pbo) glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    for (i = 0; i < buf->num_planes; i++) {
        struct vrend_resource *res = buf->planes[i].pending;
        const struct virgl_video_dma_buf_plane *p = &d->planes[i];
        buf->planes[i].pending = NULL;
        if (!res) continue;
        res->uwp_pending = NULL;
        if (i >= d->num_planes) continue;       /* could not be decoded: the old picture stays */
        glBindTexture(GL_TEXTURE_2D, res->gl_id);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, p->pitch / (p->values * p->bytes));
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, MIN2(p->w, res->base.width0), MIN2(p->h, res->base.height0),
                        p->values == 2 ? GL_RG : GL_RED, p->bytes == 2 ? GL_UNSIGNED_SHORT : GL_UNSIGNED_BYTE, p->data);
    }
    glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 4);
    glBindTexture(GL_TEXTURE_2D, tex);
    if (pbo) glBindBuffer(GL_PIXEL_UNPACK_BUFFER, pbo);
    uwp_video_done(buf->buffer);
    list_del(&buf->pending);
    buf->is_pending = false;
    uwp_video_pending--;
}

void uwp_video_need(struct vrend_resource *res)
{
    uwp_put(res->uwp_pending, true);
}

/* The texture is deleted */
void uwp_video_gone(struct vrend_resource *res)
{
    struct vrend_video_buffer *buf = res->uwp_pending;
    unsigned i;
    for (i = 0; buf && i < ARRAY_SIZE(buf->planes); i++)
        if (buf->planes[i].pending == res) buf->planes[i].pending = NULL;
    res->uwp_pending = NULL;
}

/* Now and then: what is ready */
void uwp_video_poll(void)
{
    int n = 0;
    list_for_each_entry_safe(struct vrend_video_buffer, buf, &uwp_list, pending) {
        uwp_put(buf, false);
        if (buf->is_pending || ++n == 2) break;
    }
}

static struct vrend_video_codec *vrend_video_codec(struct virgl_video_codec *codec);
static struct vrend_video_buffer *vrend_video_buffer(struct virgl_video_buffer *buffer);

/* The program that a decoder or a buffer belongs to */
const void *uwp_video_ctx(struct virgl_video_codec *c, struct virgl_video_buffer *b)
{
    return c ? vrend_video_codec(c)->ctx : vrend_video_buffer(b)->ctx;
}

/* All pictures of one decoder */
static void uwp_finish(const struct virgl_video_codec *codec)
{
    if (!uwp_video_pending) return;
    list_for_each_entry_safe(struct vrend_video_buffer, buf, &uwp_list, pending)
        if (uwp_video_codec(buf->buffer) == codec) uwp_put(buf, true);
}
\1""", "background"),
     (r"(\nstatic void destroy_video_codec\(struct vrend_video_codec \*cdc\)\n\{\n    if \(cdc\) \{\n)", r"\1        uwp_finish(cdc->codec);\n", "destroy codec"),
     (r"(\nstatic void destroy_video_buffer\(struct vrend_video_buffer \*buf\).*?    if \(!buf\)\n        return;\n)", r"\1\n    if (buf->is_pending)\n        uwp_put(buf, true);\n", "destroy buffer"),
     (r"(int vrend_video_end_frame\(.*?    if \(!cdc \|\| !tgt\)\n        return -1;\n)\n    return virgl_video_end_frame\(cdc->codec, tgt->buffer\);\n", r"""\1
    struct vrend_video_buffer *goal = vrend_video_buffer(uwp_video_goal(cdc->codec, tgt->buffer));
    unsigned i;
    int err;

    if (!uwp_list.next)
        list_inithead(&uwp_list);
    if (goal->is_pending)
        uwp_put(goal, true);
    while (uwp_video_full(cdc->codec) && uwp_video_pending)
        uwp_put(list_first_entry(&uwp_list, struct vrend_video_buffer, pending), true);
    err = uwp_video_end_frame(cdc->codec, tgt->buffer, goal->buffer);
    if (err)
        return err;
    for (i = 0; i < goal->num_planes; i++) {
        struct vrend_resource *res = vrend_renderer_ctx_res_lookup(goal->ctx->ctx, goal->planes[i].res_handle);
        if (res && res->uwp_pending)            /* a texture can be in two video buffers */
            uwp_put(res->uwp_pending, true);
        goal->planes[i].pending = res;
        if (res)
            res->uwp_pending = goal;
    }
    list_addtail(&goal->pending, &uwp_list);
    goal->is_pending = true;
    uwp_video_pending++;
    return 0;
""", "end"))
edit("src/vrend/vrend_renderer.c",
     (r"if \(vrend_clicbs->get_drm_fd\)\s*vrend_video_init\(vrend_clicbs->get_drm_fd\(\)\);\s*else\s*virgl_\w+\([^;]*\);", "vrend_video_init(0);", "start"),
     # Mesa 25.2 and 25.3 clear new video buffers through a surface with the number 0 (their mistake). That is an error for
     # virglrenderer, and after an error it ignores everything else that the program sends.
     (r"(\nvoid vrend_clear_surface\(struct vrend_context \*ctx, uint32_t surf_handle,[^{]*\{\n.*?)(\n   surf = vrend_object_lookup\(.*?      return;\n   \}\n)",
      r"\1\n   if (!surf_handle)\n      return;\n\2\n   UWP_VIDEO_NEED(surf->texture);\n", "surface 0"),
     # When the memory of a new buffer is attached, virglrenderer copies its own (still empty) copy into the memory of the
     # guest. The guest does not wait for that: it may have put the first compressed picture there already, and it was gone.
     # Only copy something back that was saved before.
     (r"(\n   if \()(has_bit\(res->storage_bits, VREND_STORAGE_HOST_SYSTEM_MEMORY\)\) \{\s*vrend_write_to_iovec\(res->iov, res->num_iovs, 0,\s*res->ptr, res->base\.width0\);)",
      r"\1res->uwp_saved && \2", "attach"),
     (r"(\n   if \(has_bit\(res->storage_bits, VREND_STORAGE_HOST_SYSTEM_MEMORY\)\) \{\n)(\s*vrend_read_from_iovec\(res->iov, res->num_iovs, 0,\s*res->ptr, res->base\.width0\);)",
      r"\1      res->uwp_saved = true;\n\2", "detach"),
     # Where textures are used
     (r"(\nint vrend_draw_vbo\(struct vrend_context \*ctx,.*?\n   if \(ctx->in_error\)\n      return \w+;\n)", r"\1\n#ifdef ENABLE_VIDEO\n   if (uwp_video_pending)\n      uwp_need_for_draw(ctx->sub);\n#endif\n", "draw"),
     (r"(\nint vrend_draw_vbo\(struct vrend_context \*ctx,)", r"""
#ifdef ENABLE_VIDEO
static void uwp_need_for_draw(struct vrend_sub_context *sub_ctx)
{
   for (int s = 0; s < PIPE_SHADER_TYPES; s++)
      for (int i = 0; i < sub_ctx->views[s].max_num_views; i++) {
         struct vrend_sampler_view *v = sub_ctx->views[s].views[i];
         if (v && v->texture)
            UWP_VIDEO_NEED(v->texture);
      }
   for (unsigned i = 0; i < sub_ctx->nr_cbufs; i++)
      if (sub_ctx->surf[i])
         UWP_VIDEO_NEED(sub_ctx->surf[i]->texture);
}
#endif
\1""", "draw, function"),
     (r"(\nvoid vrend_renderer_blit\(struct vrend_context \*ctx,.*?\n   if \(ctx->in_error\)\n      return;\n)", r"\1\n   UWP_VIDEO_NEED(src_res);\n   UWP_VIDEO_NEED(dst_res);\n", "blit"),
     (r"(\nvoid vrend_renderer_resource_copy_region\(struct vrend_context \*ctx,.*?)(\n   if \(!resource_contains_box\(src_res, src_box, src_level\)\) \{)", r"\1\n   UWP_VIDEO_NEED(src_res);\n   UWP_VIDEO_NEED(dst_res);\n\2", "copy"),
     (r"(\nstatic int vrend_renderer_transfer_internal\(struct vrend_context \*ctx,.*?)(\n   switch \(transfer_mode\) \{)", r"\1\n   UWP_VIDEO_NEED(res);\n\2", "transfer"),
     (r"(\nint vrend_renderer_copy_transfer3d\(struct vrend_context \*ctx,[^{]*\{\n)", r"\1   UWP_VIDEO_NEED(dst_res);\n", "copy transfer"),
     (r"(\nint vrend_renderer_copy_transfer3d_from_host\(struct vrend_context \*ctx,[^{]*\{\n)", r"\1   UWP_VIDEO_NEED(src_res);\n", "copy transfer from host"),
     (r"(\nvoid vrend_renderer_resource_destroy\(struct vrend_resource \*res\)\n\{\n)", r"\1#ifdef ENABLE_VIDEO\n   if (res->uwp_pending)\n      uwp_video_gone(res);\n#endif\n", "destroy"))
edit("src/vrend/vrend_decode.c",
     (r"(\nstatic int vrend_decode_ctx_submit_cmd\([^{]*\{\n.*?)(\n   (?:bret|ret) = vrend_hw_switch_context\(|\n   if \(!vrend_hw_switch_context\()", r"\1\n#ifdef ENABLE_VIDEO\n   if (uwp_video_pending)\n      uwp_video_poll();\n#endif\n\2", "poll"))
print("video: decoders of the host's processor")
