"""Let virglrenderer start on ANGLE (OpenGL ES 3.0 on Direct3D 11).

virglrenderer refuses to start unless the EGL display offers EGL_KHR_surfaceless_context and
EGL_KHR_create_context. The ANGLE library inside the app (from 2016) has neither. But with QEMU the
graphics contexts are made by QEMU itself (on a small off-screen surface), so virglrenderer does not
actually need those two. This removes the check. Run from the folder that contains virgl-src.

It also writes virgl-patch.txt (what it found and changed) so the build can show it as a readable note.
"""
import glob
import os
import sys

MSG = "Missing EGL_KHR_surfaceless_context or EGL_KHR_create_context"
report = []
changed = 0

for path in glob.glob("virgl-src/src/**/*.c", recursive=True):
    text = open(path, encoding="utf-8", errors="replace").read()
    if MSG not in text:
        continue
    pos = 0
    while True:
        idx = text.find(MSG, pos)
        if idx < 0:
            break
        start = text.rfind("if (", 0, idx)
        brace = text.find("{", start)
        report.append("--- %s (message at char %d)" % (path, idx))
        if start < 0 or brace < 0 or brace > idx or "EGL_KHR" not in text[start:brace]:
            report.append("COULD NOT FIND A SIMPLE if(...) {  BEFORE THE MESSAGE. Context:")
            report.append(text[max(0, idx - 700): idx + 200])
            pos = idx + len(MSG)
            continue
        report.append("old condition: " + " ".join(text[start:brace].split()))
        text = text[:start] + "if (0) " + text[brace:]
        changed += 1
        pos = start + 10
    open(path, "w", encoding="utf-8", newline="\n").write(text)

# Context for the next step, in case something else in the start-up needs changing.
for path in ("virgl-src/src/virglrenderer.c", "virgl-src/src/vrend/vrend_winsys.c"):
    if not os.path.exists(path):
        continue
    lines = open(path, encoding="utf-8", errors="replace").read().split("\n")
    for i, l in enumerate(lines):
        if "get_egl_display" in l or "virgl_egl_init" in l or "vrend_winsys_init" in l:
            report.append("%s:%d: %s" % (path, i + 1, l.strip()))

# ---- (debug) always-on object messages: OFF for normal builds. Set UWP_VIRGL_DEBUG=1 when building to turn them on. ----
import re as _re

# The one-time host feature list (GLES version, GLSL level) is always printed: it is short and tells which
# OpenGL version the graphics library gave us. The per-object messages stay off unless UWP_VIRGL_DEBUG=1.
feat = 0
for path in glob.glob("virgl-src/src/vrend/*.c"):
    text = open(path, encoding="utf-8", errors="replace").read()
    new_text, n = _re.subn(r"VREND_DEBUG\(\s*dbg_features\s*,\s*[A-Za-z_0-9>\-\.\(\)]+\s*,\s*", "virgl_error(", text)
    if n:
        open(path, "w", encoding="utf-8", newline="\n").write(new_text)
        feat += n
report.append("feature messages turned on: %d" % feat)

if os.environ.get("UWP_VIRGL_DEBUG") == "1":
    prints = 0
    for path in glob.glob("virgl-src/src/vrend/*.c"):
        text = open(path, encoding="utf-8", errors="replace").read()
        new_text, n = _re.subn(r"VREND_DEBUG\(\s*dbg_(object|features)\s*,\s*[A-Za-z_0-9>\-\.\(\)]+\s*,\s*", "virgl_error(", text)
        if n:
            open(path, "w", encoding="utf-8", newline="\n").write(new_text)
            prints += n
    report.append("debug messages turned on: %d" % prints)
else:
    report.append("debug messages: off")

# ---- ANGLE / OpenGL ES 3.0 fixes for sampler states (the GPU said "invalid enum" on them) ----
rp = "virgl-src/src/vrend/vrend_renderer.c"
rt = open(rp, encoding="utf-8", errors="replace").read()
fn = "int vrend_create_sampler_state("
a = rt.find(fn)
b = rt.find("ret_handle = vrend_renderer_object_insert", a)
if a < 0 or b < 0:
    sys.exit("PATCH FAILED: sampler state function not found")
body = rt[a:b]
# 1. OpenGL ES 3.0 only knows repeat / clamp-to-edge / mirrored-repeat
body, n1 = _re.subn(r"convert_wrap\(ctx, (templ->wrap_[str])\)", r"uwp_es_wrap(convert_wrap(ctx, \1))", body)
# 2. border colours do not exist on OpenGL ES 3.0
body, n2 = _re.subn(r"(\n\s*)(apply_sampler_border_color\([^;]*;)", r"\1if (!vrend_state.use_gles) \2", body)
# 3. filters are enum values: set them with the integer call
body, n3 = _re.subn(r"glSamplerParameterf\((state->ids\[i\], GL_TEXTURE_M(?:IN|AG)_FILTER)", r"glSamplerParameteri(\1", body)
# 4. after every sampler call, print the GL error and which setting caused it
out = []
for line in body.split("\n"):
    out.append(line)
    m = _re.match(r"\s*glSamplerParameter[if]\(state->ids\[i\], (GL_[A-Z_]+)", line)
    if m and line.rstrip().endswith(";"):
        out.append('         { GLenum e_ = glGetError(); if (e_) virgl_error("UWP sampler call failed: error 0x%x on %s\\n", e_, "' + m.group(1) + '"); }')
body = "\n".join(out)
body = body.replace("glGenSamplers(2, state->ids);", "glGenSamplers(2, state->ids); { GLenum e0_ = glGetError(); if (e0_) virgl_error(\"UWP sampler: error 0x%x was already pending\\n\", e0_); }", 1)
helper = (
    "static GLint uwp_es_wrap(GLint w)\n{\n"
    "   return (w == GL_REPEAT || w == GL_CLAMP_TO_EDGE || w == GL_MIRRORED_REPEAT) ? w : GL_CLAMP_TO_EDGE;\n}\n\n"
)
rt = rt[:a] + helper + body + rt[b:]
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
report.append("sampler patch: wrap %d, border %d, filter %d" % (n1, n2, n3))
if n1 != 3 or n2 != 1 or n3 != 2:
    sys.exit("PATCH FAILED: sampler patch matched %d/%d/%d (expected 3/1/2)" % (n1, n2, n3))

report.insert(0, "virglrenderer patch: %d check(s) removed" % changed)
# The GL blitter writes its shaders as GLSL ES 3.10 ("#version 310 es"), but ANGLE on Direct3D 11 only has
# OpenGL ES 3.0 / GLSL ES 3.00, so every blit through it failed ("unsupported shader version 310") and the
# picture stayed black (seen with Wine games, 1.2.66 log). The plain blit shaders only use ES 3.00 features.
blit_n = 0
for path in glob.glob("virgl-src/src/**/*blitter*.[ch]", recursive=True):
    text = open(path, encoding="utf-8", errors="replace").read()
    n = text.count("#version 310 es")
    if n:
        open(path, "w", encoding="utf-8", newline="\n").write(text.replace("#version 310 es", "#version 300 es"))
        blit_n += n
        report.append("blitter GLSL ES 3.10 -> 3.00: %d in %s" % (n, path))
if blit_n == 0:
    report.append("blitter: no '#version 310 es' found; places that mention 310 es:")
    for path in glob.glob("virgl-src/src/**/*.[ch]", recursive=True):
        for i, l in enumerate(open(path, encoding="utf-8", errors="replace").read().split("\n")):
            if "310 es" in l:
                report.append("%s:%d: %s" % (path, i + 1, l.strip()))

# ---- Whole numbers in shaders ----
# The shaders of the guest arrive in a form where every register is a float, and whole numbers are kept in them with
# uintBitsToFloat(). The compiler of Direct3D (fxc) knows that the bits of a small whole number are a "denormal" float,
# and that Direct3D treats those as zero: so it replaces x & 255 by 0, and with it everything that depends on it.
# Firefox's hardware mode (WebRender) finds all its data with such numbers, so it drew nothing: a white window.
#   1. The conversions go through a small function which first does an XOR with a uniform that is always zero. Now the
#      compiler cannot know the value any more, and the bits stay as they are.
#   2. The same for constants which would be written as denormal floats (2.80259693e-45 is the number 2).
#   3. Vertex data that are whole numbers get inputs of that type ("use_integer"), a mix of both is undefined in OpenGL ES.
sp = "virgl-src/src/vrend/vrend_shader.c"
st = open(sp, encoding="utf-8", errors="replace").read()


def int_sub(text, old, new, what, count=1):
    n = text.count(old)
    if n != count:
        sys.exit("PATCH FAILED: whole numbers, %s: expected %d match(es), found %d" % (what, count, n))
    return text.replace(old, new)


st = int_sub(st, '{UINT_BITS_TO_FLOAT, "uintBitsToFloat"}', '{UINT_BITS_TO_FLOAT, "uwp_float"}', "name 1")
st = int_sub(st, '{INT_BITS_TO_FLOAT, "intBitsToFloat"}', '{INT_BITS_TO_FLOAT, "uwp_float"}', "name 2")
st = int_sub(st, '"intBitsToFloat")', '"uwp_float")', "name 3")
n_conv = st.count("uintBitsToFloat(") + len(_re.findall(r"(?<!u)intBitsToFloat\(", st))
st = st.replace("uintBitsToFloat(", "uwp_float(").replace("intBitsToFloat(", "uwp_float(")
if n_conv < 9:
    sys.exit("PATCH FAILED: whole numbers: only %d conversions found" % n_conv)
st, n = _re.subn(r"if \(isinf\((imd->val\[idx\]\.f)\) \|\| isnan\(imd->val\[idx\]\.f\)\)",
                 r"if (isinf(\1) || isnan(\1) || fpclassify(\1) == FP_SUBNORMAL)", st)
if n != 1:
    sys.exit("PATCH FAILED: whole numbers, constants: expected 1 match, found %d" % n)
funcs = ["uniform uint uwp_zero;"]
for size in ("", "2", "3", "4"):
    f = "vec" + size if size else "float"
    u = "uvec" + size if size else "uint"
    i = "ivec" + size if size else "int"
    funcs.append("%s uwp_float(%s x) { return uintBitsToFloat(x ^ uwp_zero); }" % (f, u))
    funcs.append("%s uwp_float(%s x) { return intBitsToFloat(x ^ int(uwp_zero)); }" % (f, i))
st = int_sub(st, '      emit_hdr(glsl_strbufs, "precision highp int;\\n");\n',
             '      emit_hdr(glsl_strbufs, "precision highp int;\\n");\n'
             + "".join('      emit_hdr(glsl_strbufs, "%s\\n");\n' % x for x in funcs), "header")
if "#include <math.h>" not in st:
    st = "#include <math.h>\n" + st
open(sp, "w", encoding="utf-8", newline="\n").write(st)
rt = open(rp, encoding="utf-8", errors="replace").read()
rt = int_sub(rt, '   if (getenv("VIRGL_USE_INTEGER"))\n      return true;\n', "   return true;\n", "vertex data")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
report.append("whole numbers in shaders: %d conversions" % n_conv)

# ---- The switch "OpenGL 3 for Linux" of the app (UWP_GUEST_GL3=0 is off): for the two sections below ----
rt = open(rp, encoding="utf-8", errors="replace").read()
rt = int_sub(rt, "\nstatic void vrend_renderer_fill_caps_v1(int gl_ver, int gles_ver, union virgl_caps *caps)\n{\n", """
#ifdef _WIN32
int uwp_env(const char *name, char *out, int cap);      /* native/uwp_jit.c */
#endif
bool uwp_gl3(void);
bool uwp_gl3(void)
{
   char b[8] = "";
   if (!vrend_state.use_gles)
      return false;
#ifdef _WIN32
   if (!uwp_env("UWP_GUEST_GL3", b, sizeof(b)))
      return true;
#else
   snprintf(b, sizeof(b), "%s", getenv("UWP_GUEST_GL3") ? getenv("UWP_GUEST_GL3") : "");
#endif
   return b[0] != '0';
}

static void vrend_renderer_fill_caps_v1(int gl_ver, int gles_ver, union virgl_caps *caps)
{
""", "switch")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)

# ---- OpenGL ES 3.0 for the guest ----
# Mesa in the guest offers OpenGL ES 3.0 only when a shader can use 12 uniform blocks. ANGLE on Direct3D 11 has exactly 12,
# and virglrenderer keeps one of them back for itself: 11 were left, so the guest got OpenGL ES 2.0 only and no uniform
# blocks at all. Browsers then draw with the processor. No normal program uses 12 blocks in one shader, so offer the 12.
rt = open(rp, encoding="utf-8", errors="replace").read()
rt, n = _re.subn(r"caps->v1\.max_uniform_blocks = max \+ 1( - 1)?;", "caps->v1.max_uniform_blocks = uwp_gl3() && max < 13 ? max + 1 : max;", rt)
if n != 1:
    sys.exit("PATCH FAILED: uniform blocks: expected 1 match, found %d" % n)
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
report.append("uniform blocks: all of them are offered to the guest")

# ---- OpenGL 3.0 for the guest ----
# Many programs look at the version of the normal OpenGL and draw with the processor when it is below 3.0; Firefox does
# (it then really uses OpenGL ES 3.0, see above). The guest was at 2.1, because OpenGL ES 3.0 on the host lacks three things:
#   1. Conditional drawing ("draw this only if the query saw something"). Always drawing is allowed, it only saves less work.
#   2. Switching the sRGB conversion off for a picture that is sRGB. ANGLE always converts, as it did before.
#   3. Pictures with 4 samples per dot (smoother edges). They become normal pictures: no smoothing, everything else works.
def sub1(text, pattern, new, what, count=1):
    text, n = _re.subn(pattern, new, text)
    if n != count:
        sys.exit("PATCH FAILED: OpenGL 3.0, %s: expected %d match(es), found %d" % (what, count, n))
    return text


rt = open(rp, encoding="utf-8", errors="replace").read()
rt = sub1(rt, r"(\n   if \(has_feature\(feat_nv_conditional_render\) \|\|\s*has_feature\(feat_gl_conditional_render\))\)(\s*caps->v1\.bset\.conditional_render = 1;)",
          r"\1 || uwp_gl3())\2", "conditional drawing")
rt = sub1(rt, r"if \(has_feature\(feat_srgb_write_control\)\)(\s*caps->v2\.capability_bits \|= VIRGL_CAP_SRGB_WRITE_CONTROL;)",
          r"if (has_feature(feat_srgb_write_control) || uwp_gl3())\1", "sRGB")
rt = sub1(rt, r"(\n   set_format_bit\(&caps->v2\.supported_multisample_formats, VIRGL_FORMAT_NONE\);\n)",
          r"""\1
   if (uwp_gl3() && !has_feature(feat_texture_multisample)) {
      memset(&caps->v2.supported_multisample_formats, 0xff, sizeof(caps->v2.supported_multisample_formats));
      caps->v1.bset.texture_multisample = 1;
      caps->v1.max_samples = 4;
      caps->v2.sample_locations[0] = 0x44cc;
      caps->v2.sample_locations[1] = 0xae2ae662;
   }
""", "samples 1")
rt = sub1(rt, r"(\nvrend_resource_create\(const struct vrend_renderer_resource_create_args \*)args\)\n\{\n",
          r"""\1uwp_args)
{
   struct vrend_renderer_resource_create_args uwp_copy = *uwp_args;
   const struct vrend_renderer_resource_create_args *args = &uwp_copy;
   if (uwp_copy.nr_samples > 1 && vrend_state.use_gles && !has_feature(feat_texture_multisample))
      uwp_copy.nr_samples = 0;

""", "samples 2")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
st = open(sp, encoding="utf-8", errors="replace").read()
st = sub1(st, r"(\nstruct dump_ctx \{\n\s*struct tgsi_iterate_context iter;\n)", r"\1   bool uwp_ms; /* the instruction reads a picture with several samples, which is a normal one here */\n", "samples 3")
st = sub1(st, r"(\nstatic bool\s+iter_declaration\()", r"""
static unsigned uwp_ms_target(const struct vrend_shader_cfg *cfg, unsigned t)
{
   if (!cfg->use_gles || cfg->glsl_version >= 310)
      return t;
   return t == TGSI_TEXTURE_2D_MSAA ? TGSI_TEXTURE_2D : t == TGSI_TEXTURE_2D_ARRAY_MSAA ? TGSI_TEXTURE_2D_ARRAY : t;
}
\1""", "samples 4")
st = sub1(st, r"(add_samplers\(ctx, decl->Range\.First, decl->Range\.Last, )decl->SamplerView\.Resource,",
          r"\1uwp_ms_target(ctx->cfg, decl->SamplerView.Resource),", "samples 5")
head = st.index("\niter_instruction(struct tgsi_iterate_context *iter,")
mark = "   unsigned instno = ctx->instno++;\n"
at = st.index(mark, head) + len(mark)
if st.index("\n}\n", head) < at:
    sys.exit("PATCH FAILED: OpenGL 3.0, samples 6")
st = (st[:at] + "   const unsigned uwp_t = uwp_ms_target(ctx->cfg, inst->Texture.Texture);\n"
      + "   ctx->uwp_ms = uwp_t != inst->Texture.Texture;\n   inst->Texture.Texture = uwp_t;\n" + st[at:])
st = sub1(st, r"""(inst->Texture\.Texture == TGSI_TEXTURE_2D_ARRAY\)\s*)strbuf_appendf\(&bias_buf, ", int\(%s\.w\)", srcs\[0\]\);""",
          r"""\1{ if (ctx->uwp_ms) strbuf_append(&bias_buf, ", 0"); else strbuf_appendf(&bias_buf, ", int(%s.w)", srcs[0]); }""", "samples 7")
open(sp, "w", encoding="utf-8", newline="\n").write(st)
report.append("OpenGL 3.0 for the guest: conditional drawing, sRGB switch, pictures with 4 samples")

# ---- Compressed textures (DXT, also called S3TC): nearly all games since about 2000 use them ----
# ANGLE on Direct3D 11 has them, under other names than the ones that virglrenderer looks for, so Linux was told that this
# graphics card cannot do it.  Direct3D 11 wants a multiple of 4 pixels for the width and the height of such a picture (not
# for the smaller copies of it).  Others get a little larger here; the data that belongs to it is the same, because it
# always consists of blocks of 4 x 4 pixels.
fp = "virgl-src/src/vrend/vrend_formats.c"
ft = open(fp, encoding="utf-8", errors="replace").read()
ft = sub1(ft, r"""epoxy_has_gl_extension\("GL_ANGLE_texture_compression_dxt"\)\) \{""",
          r"""epoxy_has_gl_extension("GL_ANGLE_texture_compression_dxt") ||
      (epoxy_has_gl_extension("GL_EXT_texture_compression_dxt1") &&
       epoxy_has_gl_extension("GL_ANGLE_texture_compression_dxt3") &&
       epoxy_has_gl_extension("GL_ANGLE_texture_compression_dxt5") && uwp_gl3())) {""", "DXT 1")
ft = sub1(ft, r"""\n     add_compressed_formats\(dxtn_srgb_formats\);""",
          r"""
     if (epoxy_is_desktop_gl() || epoxy_has_gl_extension("GL_EXT_texture_compression_s3tc_srgb"))
        add_compressed_formats(dxtn_srgb_formats);""", "DXT 2")
ft = sub1(ft, r"(\nvoid vrend_build_format_list_common\(void\)\n\{\n)", r"""
bool uwp_gl3(void);
\1""", "DXT 3")
open(fp, "w", encoding="utf-8", newline="\n").write(ft)

rt = open(rp, encoding="utf-8", errors="replace").read()
rt = sub1(rt, r"(\nstatic int vrend_resource_alloc_texture\(struct vrend_resource \*gr,)", r"""
/* Compressed textures of Direct3D have a multiple of 4 pixels */
static unsigned uwp_block_size(enum virgl_formats format, unsigned n)
{
   enum util_format_layout l = util_format_description(format)->layout;

   if (!vrend_state.use_gles || (l != UTIL_FORMAT_LAYOUT_S3TC && l != UTIL_FORMAT_LAYOUT_RGTC && l != UTIL_FORMAT_LAYOUT_BPTC))
      return n;
   return (n + 3) & ~3u;
}

/* The width or height @n of a part at @at of such a texture, whose size is @size0 */
static unsigned uwp_block_part(enum virgl_formats format, unsigned size0, unsigned level, unsigned at, unsigned n)
{
   unsigned up = uwp_block_size(format, n), all;

   if (up == n)
      return n;
   all = u_minify(uwp_block_size(format, size0), level);
   return at + up > all ? all - at : up;
}

/* OpenGL ES cannot copy between compressed textures without GL_EXT_copy_image, which ANGLE on Direct3D 11 does not have.
   So the copy in the memory of the guest is kept as it is in the texture, and read then. */
static void uwp_guest_blocks(const struct vrend_resource *res, unsigned level, unsigned x, unsigned y, unsigned z,
                             unsigned width, unsigned height, unsigned depth, char *data, bool write)
{
   const enum virgl_formats f = res->base.format;
   const size_t bs = util_format_get_blocksize(f), row = util_format_get_stride(f, width);
   size_t at = 0, stride, layer;

   /* where the level is: virgl_resource_layout() in Mesa */
   for (unsigned l = 0;; l++) {
      stride = util_format_get_stride(f, u_minify(res->base.width0, l));
      layer = stride * util_format_get_nblocksy(f, u_minify(res->base.height0, l));
      if (l == level)
         break;
      at += layer * (res->base.target == PIPE_TEXTURE_CUBE ? 6 : res->base.target == PIPE_TEXTURE_3D ?
                     u_minify(res->base.depth0, l) : res->base.array_size);
   }
   at += x / util_format_get_blockwidth(f) * bs + y / util_format_get_blockheight(f) * stride;
   for (unsigned k = 0; k < depth; k++) {
      for (unsigned j = 0; j < util_format_get_nblocksy(f, height); j++, data += row) {
         size_t from = at + (z + k) * layer + j * stride;

         if (write)
            vrend_write_to_iovec(res->iov, res->num_iovs, from, data, row);
         else
            vrend_read_from_iovec(res->iov, res->num_iovs, from, data, row);
      }
   }
}

static bool uwp_copy_compressed(struct vrend_resource *src, struct vrend_resource *dst, unsigned dst_level,
                                unsigned x, unsigned y, unsigned z, unsigned src_level, const struct pipe_box *box)
{
   const enum virgl_formats f = dst->base.format;
   const GLenum glformat = tex_conv_table[f].internalformat;
   size_t slice;
   char *data;

   if (!vrend_state.use_gles || !util_format_is_compressed(f) || !util_format_is_compressed(src->base.format) ||
       util_format_get_blocksize(f) != util_format_get_blocksize(src->base.format) || !src->iov)
      return false;
   slice = util_format_get_nblocks(f, box->width, box->height) * util_format_get_blocksize(f);
   data = calloc(box->depth, slice);
   if (!data)
      return false;
   uwp_guest_blocks(src, src_level, box->x, box->y, box->z, box->width, box->height, box->depth, data, false);
   if (dst->iov)
      uwp_guest_blocks(dst, dst_level, x, y, z, box->width, box->height, box->depth, data, true);
   glBindTexture(dst->target, dst->gl_id);
   for (int k = 0; k < box->depth; k++) {
      const unsigned w = uwp_block_part(f, dst->base.width0, dst_level, x, box->width);
      const unsigned h = uwp_block_part(f, dst->base.height0, dst_level, y, box->height);

      if (dst->target == GL_TEXTURE_3D || dst->target == GL_TEXTURE_2D_ARRAY || dst->target == GL_TEXTURE_CUBE_MAP_ARRAY)
         glCompressedTexSubImage3D(dst->target, dst_level, x, y, z + k, w, h, 1, glformat, slice, data + k * slice);
      else
         glCompressedTexSubImage2D(dst->target == GL_TEXTURE_CUBE_MAP ? GL_TEXTURE_CUBE_MAP_POSITIVE_X + z + k : dst->target,
                                   dst_level, x, y, w, h, glformat, slice, data + k * slice);
   }
   glBindTexture(dst->target, 0);
   free(data);
   return true;
}
\1""", "DXT 4")
rt = sub1(rt, r"glTexStorage2D\(GL_TEXTURE_CUBE_MAP, pr->last_level \+ 1, internalformat, pr->width0, pr->height0\);",
          r"glTexStorage2D(GL_TEXTURE_CUBE_MAP, pr->last_level + 1, internalformat, uwp_block_size(format, pr->width0), uwp_block_size(format, pr->height0));", "DXT 5")
rt = sub1(rt, r"glTexStorage3D\(gr->target, pr->last_level \+ 1, internalformat, pr->width0, pr->height0, depth_param\);",
          r"glTexStorage3D(gr->target, pr->last_level + 1, internalformat, uwp_block_size(format, pr->width0), uwp_block_size(format, pr->height0), depth_param);", "DXT 6")
rt = sub1(rt, r"glTexStorage2D\(gr->target, pr->last_level \+ 1, internalformat, pr->width0,(\s+gr->target == GL_TEXTURE_1D_ARRAY \? pr->array_size : )pr->height0\);",
          r"glTexStorage2D(gr->target, pr->last_level + 1, internalformat, uwp_block_size(format, pr->width0),\1uwp_block_size(format, pr->height0));", "DXT 7")
part = r"uwp_block_part(res->base.format, res->base.width0, info->level, x, info->box->width), uwp_block_part(res->base.format, res->base.height0, info->level, y, info->box->height)"
rt = sub1(rt, r"(glCompressedTexSubImage2D\(ctarget, info->level, x, y,\s*)info->box->width, info->box->height", r"\1" + part, "DXT 8")
rt = sub1(rt, r"(glCompressedTexSubImage3D\(res->target, info->level, x, y, info->box->z,\s*)info->box->width, info->box->height, info->box->depth,\s*glformat, comp_size, data\);",
          r"\1" + part + r", info->box->depth, glformat, comp_size * info->box->depth, data);", "DXT 9")
rt = sub1(rt, r"(glCompressedTexSubImage2D\(ctarget, dst_level, dstx, dsty,\s*)src_box->width, src_box->height,",
          r"\1uwp_block_part(dst_res->base.format, dst_res->base.width0, dst_level, dstx, src_box->width), "
          r"uwp_block_part(dst_res->base.format, dst_res->base.height0, dst_level, dsty, src_box->height),", "DXT 11")
rt = sub1(rt, r"(glCompressedTexSubImage2D\(res->target, info->level, x, res->target == GL_TEXTURE_1D_ARRAY \? info->box->z : y,\s*)info->box->width, info->box->height", r"\1" + part, "DXT 10")
at = rt.index("\nvrend_copy_sub_image(")
end = rt.index("\n}\n", at)
rt = rt[:at] + sub1(rt[at:end], r"src_box->width,\s*src_box->height,",
                    "uwp_block_part(src_res->base.format, src_res->base.width0, src_level, src_box->x, src_box->width), "
                    "uwp_block_part(src_res->base.format, src_res->base.height0, src_level, src_box->y, src_box->height),", "DXT 12") + rt[end:]
at = rt.index("\nvoid vrend_renderer_resource_copy_region(")
end = rt.index("\n}\n", at)
rt = rt[:at] + sub1(rt[at:end], r"\n   if \(!vrend_format_can_render\(src_res->base\.format\) \|\|", r"""
   if (uwp_copy_compressed(src_res, dst_res, dst_level, dstx, dsty, dstz, src_level, src_box))
      return;
\g<0>""", "DXT 13") + rt[end:]
rt = sub1(rt, r"         if \(res->target == GL_TEXTURE_CUBE_MAP\) \{\n            GLenum ctarget = GL_TEXTURE_CUBE_MAP_POSITIVE_X \+ info->box->z;\n            if \(compressed\) \{\n",
          r"""         if (compressed && vrend_state.use_gles && res->iov && iov != res->iov)
            uwp_guest_blocks(res, info->level, info->box->x, info->box->y, info->box->z, info->box->width, info->box->height,
                             res->target == GL_TEXTURE_2D || res->target == GL_TEXTURE_CUBE_MAP ? 1 : info->box->depth, data, true);
\g<0>""", "DXT 14")
# this check was true for every copy of a whole picture, so nothing was copied
rt = sub1(rt, r"if \(slice_offset \+ src_box->width \* src_box->height \+ cube_slice \* slice_size > total_size\) \{",
          r"if ((uint64_t)(src_box->z + src_box->depth) * slice_size > total_size) {", "DXT 15")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
report.append("compressed textures (DXT) with the names of ANGLE")

# ---- A command that does not work no longer stops the pictures of a program for good -------------------------------
#
# virglrenderer ignored everything that a program draws after its first error: a black window.  One shader that ANGLE
# does not take, or one command of a driver with a bug (Mesa 25.2 clears textures through a surface that does not
# exist) was enough.  Now only that command is skipped, like a graphics card would do it.
rt = open(rp, encoding="utf-8", errors="replace").read()
rt = sub1(rt, r"(?s)\n   ctx->in_error = true;\n   ctx->last_error = error;\n   virgl_error\((\"%s: context error reported.*?)\);\n\}", r"""
   ctx->last_error = error;
   if (uwp_error_shown(++ctx->uwp_errors))
      virgl_error(\1);
}""", "errors 1")
rt = sub1(rt, r"\nvoid vrend_report_context_error_internal\(", r"""
/* The first errors of a program are shown, then only a few */
static bool uwp_error_shown(unsigned n)
{
   return n <= 20 || (n & (n - 1)) == 0;
}

\g<0>""".replace("\n\n\\g", "\n\\g"), "errors 2")
rt = sub1(rt, r"\n   bool in_error;\n", r"""\g<0>   unsigned uwp_errors;
""", "errors 3")
rt = sub1(rt, r"\nstruct vrend_shader \{\n", r"""\g<0>   uint32_t uwp_serial;         /* a number for this shader alone, see uwp_link_failed() */
   bool uwp_failed;             /* does not compile: not tried again for every picture */
""", "errors 4")
rt = sub1(rt, r"(?s)(static bool vrend_compile_shader\(.*?\n\{\n.*?const char \*shader_parts\[SHADER_MAX_STRINGS\];\n)", r"""\1
   if (shader->uwp_failed)
      return false;
""", "errors 5")
rt = sub1(rt, r"(      char infolog\[65536\];\n      int len;\n)(      glGetShaderInfoLog\(shader->id, 65536, &len, infolog\);\n      vrend_report_context_error\(sub_ctx->parent, VIRGL_ERROR_CTX_ILLEGAL_SHADER, 0\);\n)", r"""\1      shader->uwp_failed = true;
\2""", "errors 6")
rt = sub1(rt, r"\nstatic struct vrend_linked_shader_program \*add_shader_program\(", r"""
/* Shaders that do not work together: linking takes long, and would be tried again for every piece of every picture */
static struct { uint32_t vs, fs, gs; bool dual; } uwp_unlinked[256];
static unsigned uwp_n_unlinked;

static uint32_t uwp_shader_serial(struct vrend_shader *shader)
{
   static uint32_t last;

   if (shader && !shader->uwp_serial)
      shader->uwp_serial = ++last;
   return shader ? shader->uwp_serial : 0;
}

static bool uwp_link_failed(struct vrend_shader *vs, struct vrend_shader *fs, struct vrend_shader *gs, bool dual, bool set)
{
   const uint32_t v = uwp_shader_serial(vs), f = uwp_shader_serial(fs), g = uwp_shader_serial(gs);
   const unsigned n = MIN2(uwp_n_unlinked, ARRAY_SIZE(uwp_unlinked));

   for (unsigned i = 0; i < n; i++)
      if (uwp_unlinked[i].vs == v && uwp_unlinked[i].fs == f && uwp_unlinked[i].gs == g && uwp_unlinked[i].dual == dual)
         return true;
   if (set) {
      const unsigned i = uwp_n_unlinked++ % ARRAY_SIZE(uwp_unlinked);

      uwp_unlinked[i].vs = v;
      uwp_unlinked[i].fs = f;
      uwp_unlinked[i].gs = g;
      uwp_unlinked[i].dual = dual;
   }
   return false;
}
\g<0>""", "errors 7")
rt = sub1(rt, r"(         prog = add_shader_program\(sub_ctx,\n)", r"""         if (uwp_link_failed(vs, fs, gs, dual_src, false))
            return PROGRAMM_ERROR;
\1""", "errors 8")
rt = sub1(rt, r"(                                   separable\);\n         if \(!prog\))\n            return PROGRAMM_ERROR;", r"""\1 {
            uwp_link_failed(vs, fs, gs, dual_src, true);
            return PROGRAMM_ERROR;
         }""", "errors 9")

# ANGLE has no clearing of textures (GL_EXT_clear_texture), so the driver of the guest did it through a surface, which
# Mesa 25.2 does wrong.  Written here like a picture, that is right for every version.
rt = sub1(rt, r"\nint vrend_clear_texture\(struct vrend_context\* ctx,", r"""
static int uwp_clear_texture(struct vrend_context *ctx, struct vrend_resource *res, uint32_t level,
                             const struct pipe_box *box, const void *data);
static void uwp_clear_part(struct vrend_context *ctx, struct vrend_surface *surf, unsigned buffers,
                           const union pipe_color_union *color, unsigned dstx, unsigned dsty, unsigned width,
                           unsigned height);
\g<0>""", "clearing 1")
rt = sub1(rt, r"(?s)(\nint vrend_clear_texture\(struct vrend_context\* ctx,.*?\n\{\n   GLenum format, type;\n)", r"""\1
   if (!has_feature(feat_clear_texture))
      return uwp_clear_texture(ctx, res, level, box, data);
""", "clearing 2")
rt = sub1(rt, r"(?s)(\n   if \(render_condition_enabled == false\)\n      vrend_pause_render_condition\(ctx, true\);\n)(\n   glScissor\(dstx, dsty, width, height\);.*?\n   glBindFramebuffer\(GL_FRAMEBUFFER, ctx->sub->fb_id\);\n)(\n   if \(render_condition_enabled == false\)\n      vrend_pause_render_condition\(ctx, false\);\n\}\n)",
          r"""\1
   uwp_clear_part(ctx, surf, buffers, color, dstx, dsty, width, height);
\3
static void uwp_clear_part(struct vrend_context *ctx, struct vrend_surface *surf, unsigned buffers,
                           const union pipe_color_union *color, unsigned dstx, unsigned dsty, unsigned width,
                           unsigned height)
{
   struct vrend_sub_context *sub_ctx = ctx->sub;
   GLbitfield bits = 0;
\2}
""", "clearing 3")
rt = sub1(rt, r"(?s)(\nvoid vrend_clear_surface\(struct vrend_context \*ctx, uint32_t surf_handle,.*?\n   struct vrend_surface \*surf;\n)   GLbitfield bits = 0;\n", r"\1", "clearing 4")
rt = sub1(rt, r"\nint vrend_renderer_copy_transfer3d\(struct vrend_context \*ctx,", r"""
/* The depth and stencil of one pixel, as the guest keeps it */
static bool uwp_unpack_ds(enum virgl_formats f, const void *data, double *depth, unsigned *stencil)
{
   uint32_t v = *(const uint32_t *)data;

   switch (f) {
   case VIRGL_FORMAT_Z16_UNORM:
      *depth = (v & 0xffff) / 65535.0;
      return true;
   case VIRGL_FORMAT_Z32_UNORM:
      *depth = v / 4294967295.0;
      return true;
   case VIRGL_FORMAT_Z24X8_UNORM:
   case VIRGL_FORMAT_Z24_UNORM_S8_UINT:
      *depth = (v & 0xffffff) / 16777215.0;
      *stencil = v >> 24;
      return true;
   case VIRGL_FORMAT_X8Z24_UNORM:
   case VIRGL_FORMAT_S8_UINT_Z24_UNORM:
      *depth = (v >> 8) / 16777215.0;
      *stencil = v & 0xff;
      return true;
   case VIRGL_FORMAT_Z32_FLOAT:
   case VIRGL_FORMAT_Z32_FLOAT_S8X24_UINT:
      *depth = *(const float *)data;
      *stencil = ((const uint32_t *)data)[1] & 0xff;
      return true;
   case VIRGL_FORMAT_S8_UINT:
      *stencil = v & 0xff;
      return true;
   default:
      return false;
   }
}

static int uwp_clear_texture(struct vrend_context *ctx, struct vrend_resource *res, uint32_t level,
                             const struct pipe_box *box, const void *data)
{
   const enum virgl_formats f = res->base.format;
   const struct util_format_description *desc = util_format_description(f);
   const unsigned bw = util_format_get_blockwidth(f), bh = util_format_get_blockheight(f), bs = util_format_get_blocksize(f);
   struct vrend_transfer_info info;
   struct pipe_box part = *box;
   struct iovec iov;
   size_t row, rows;
   char *pixels;

   if (!resource_contains_box(res, box, level) || box->width <= 0 || box->height <= 0 || box->depth <= 0)
      return 0;
   if (vrend_format_is_ds(f) || res->base.nr_samples > 1) {
      struct vrend_surface surf = { .gl_id = res->gl_id, .format = f, .level = level, .nr_samples = res->base.nr_samples, .texture = res };
      union pipe_color_union color = { .f = { 0, 0, 0, 0 } };
      unsigned buffers = PIPE_CLEAR_COLOR0, stencil = 0;
      double depth = 0;

      if (vrend_format_is_ds(f)) {
         uwp_unpack_ds(f, data, &depth, &stencil);
         memcpy(color.ui, &depth, sizeof(depth));
         color.ui[3] = stencil;
         buffers = (util_format_has_depth(desc) ? PIPE_CLEAR_DEPTH : 0) | (util_format_has_stencil(desc) ? PIPE_CLEAR_STENCIL : 0);
      } else if (!vrend_format_can_render(f)) {
         return 0;
      }
      for (int i = 0; i < box->depth; i++) {
         surf.first_layer = surf.last_layer = box->z + i;
         uwp_clear_part(ctx, &surf, buffers, &color, box->x, box->y, box->width, box->height);
      }
      return 0;
   }

   /* in parts of not more than 1 MB */
   row = (size_t)DIV_ROUND_UP(box->width, bw) * bs;
   rows = MIN2(MAX2(row ? (1 << 20) / row : 1, 1), DIV_ROUND_UP(box->height, bh));
   pixels = malloc(row * rows);
   if (!pixels)
      return ENOMEM;
   for (size_t at = 0; at + bs <= row * rows; at += bs)
      memcpy(pixels + at, data, bs);
   iov.iov_base = pixels;
   iov.iov_len = row * rows;
   memset(&info, 0, sizeof(info));
   info.level = level;
   info.stride = row;
   info.layer_stride = row * rows;
   info.iovec = &iov;
   info.iovec_cnt = 1;
   info.box = &part;
   part.depth = 1;
   for (int z = 0; z < box->depth; z++) {
      for (int y = 0; y < box->height; y += part.height) {
         part.z = box->z + z;
         part.y = box->y + y;
         part.height = MIN2(box->height - y, (int)(rows * bh));
         vrend_renderer_transfer_write_iov(ctx, res, &iov, 1, &info);
      }
   }
   free(pixels);
   return 0;
}
\g<0>""", "clearing 5")
rt = sub1(rt, r"   if \(has_feature\(feat_clear_texture\)\)\n(      caps->v2\.capability_bits \|= VIRGL_CAP_CLEAR_TEXTURE;)", r"   if (has_feature(feat_clear_texture) || vrend_state.use_gles)\n\1", "clearing 6")
# the same with a function that every OpenGL ES 3 has
rt = sub1(rt, r"glFramebufferTexture3DOES\(GL_FRAMEBUFFER, attachment,\s*res->target, id, level, layer\);", r"glFramebufferTextureLayer(GL_FRAMEBUFFER, attachment, id, level, layer);", "3D textures")

# A function that ANGLE does not have: libepoxy ends the whole app then.  Now it is skipped, and the log has its name.
rt = sub1(rt, r"(?s)(\nint vrend_renderer_init\(.*?\n\{\n)", r"""
static uint64_t uwp_gl_nothing(void)
{
   return 0;
}

static epoxy_resolver_stub_t uwp_gl_missing(const char *name)
{
   virgl_error("The graphics library does not have %s: skipped\\n", name);
   return (epoxy_resolver_stub_t)uwp_gl_nothing;
}
\1   epoxy_set_resolver_failure_handler(uwp_gl_missing);
""", "missing functions")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)

dp = "virgl-src/src/vrend/vrend_decode.c"
dt = open(dp, encoding="utf-8", errors="replace").read()
dt = sub1(dt, r"         virgl_error\(\"context %d failed to dispatch %s: %d\\n\",\n\s*gdctx->base\.ctx_id, vrend_get_comand_name\(cmd\), ret\);\n         if \(ret == EINVAL\)\n            vrend_report_buffer_error\(gdctx->grctx, \*buf\);\n         return ret;\n",
          r"""         static unsigned uwp_failed;

         /* only this command is skipped, see vrend_report_context_error_internal() */
         if (++uwp_failed <= 40 || (uwp_failed & (uwp_failed - 1)) == 0)
            virgl_error("context %d failed to dispatch %s: %d (number %u)\\n",
                  gdctx->base.ctx_id, vrend_get_comand_name(cmd), ret, uwp_failed);
""", "errors 10")
open(dp, "w", encoding="utf-8", newline="\n").write(dt)
report.append("a command that does not work is skipped, and the program goes on; clearing of textures; missing functions")

# ---- Points larger than one pixel (glPointSize: particles, stars, map markers of older games) ----------------------
#
# OpenGL ES has no glPointSize, only a value that the vertex shader sets; virglrenderer drew all of them with 1 pixel.
rt = open(rp, encoding="utf-8", errors="replace").read()
rt = sub1(rt, r"(\n   GLfloat clip_plane_enabled;\n   GLint drawid_base;\n)(\};)", r"\1   GLfloat point_size;\n\2", "points 1")
rt = sub1(rt, r"(\n   if \(vrend_state\.use_gles && sub_ctx->ve && type == PIPE_SHADER_VERTEX\) \{\n)", r"""
   if (vrend_state.use_gles && type == PIPE_SHADER_VERTEX && sub_ctx->prim_mode == PIPE_PRIM_POINTS)
      key->vs.uwp_point_size = !sub_ctx->rs_state.point_size_per_vertex;
\1""", "points 2")
rt = sub1(rt, r"      /\* guest send invalid glPointSize parameter \*/\n      if \(!state->point_size_per_vertex &&\n\s*state->point_size != 1\.0f &&\n\s*state->point_size != 0\.0f\) \{\n\s*report_gles_warn\(ctx, GLES_WARN_POINT_SIZE\);\n      \}\n", r"""      const float uwp_size = state->point_size > 0 ? state->point_size : 1.0f;

      if (ctx->sub->sysvalue_data.point_size != uwp_size) {
         ctx->sub->sysvalue_data.point_size = uwp_size;
         ctx->sub->sysvalue_data_cookie++;
      }
""", "points 3")
rt = sub1(rt, r"(\n   sub->sysvalue_data\.winsys_adjust_y = 1\.f;\n)", r"\1   sub->sysvalue_data.point_size = 1.f;\n", "points 4")
# said for every piece of every picture otherwise
rt = sub1(rt, r"\n(\s*)virgl_error\(\"Dropping rendering due to missing shaders: %s\\n\", ctx->debug_name\);", r"""
\1if (uwp_error_shown(++ctx->uwp_errors))
\1   virgl_error("Dropping rendering due to missing shaders: %s\\n", ctx->debug_name);""", "errors 11", 2)
rt = sub1(rt, r"\n   virgl_error\(\"Failure to compile shader variants: %s\\n\", sub_ctx->parent->debug_name\);", r"""
   if (uwp_error_shown(++sub_ctx->parent->uwp_errors))
      virgl_error("Failure to compile shader variants: %s\\n", sub_ctx->parent->debug_name);""", "errors 12")
# only the lines of the pieces (glPolygonMode): an extension of ANGLE
rt = sub1(rt, r"\nstatic void vrend_hw_emit_rs\(struct vrend_context \*ctx\)\n\{\n", r"""
static bool uwp_polygon_mode(bool lines)
{
   static void (EPOXY_CALLSPEC *mode)(GLenum face, GLenum mode);
   static bool looked;

   if (!looked) {
      looked = true;
#ifdef HAVE_EPOXY_EGL_H
      if (epoxy_has_gl_extension("GL_ANGLE_polygon_mode"))
         mode = (void (EPOXY_CALLSPEC *)(GLenum, GLenum))eglGetProcAddress("glPolygonModeANGLE");
      else if (epoxy_has_gl_extension("GL_NV_polygon_mode"))
         mode = (void (EPOXY_CALLSPEC *)(GLenum, GLenum))eglGetProcAddress("glPolygonModeNV");
#endif
   }
   if (mode)
      mode(GL_FRONT_AND_BACK, lines ? GL_LINE : GL_FILL);
   return mode != NULL;
}
\g<0>""", "lines 1")
rt = sub1(rt, r"\n   if \(vrend_state\.use_gles == true\) \{\n      if \(state->fill_front != PIPE_POLYGON_MODE_FILL\) \{", r"""
   if (vrend_state.use_gles && uwp_polygon_mode(state->fill_front == PIPE_POLYGON_MODE_LINE && state->fill_back != PIPE_POLYGON_MODE_FILL)) {
      /* done */
   } else if (vrend_state.use_gles == true) {
      if (state->fill_front != PIPE_POLYGON_MODE_FILL) {""", "lines 2")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)

hp = "virgl-src/src/vrend/vrend_shader.h"
ht = open(hp, encoding="utf-8", errors="replace").read()
ht = sub1(ht, r"(\n         uint32_t fog_fixup_mask;\n)", r"\1         uint32_t uwp_point_size;      /* the size of points is the one of the state, see handle_vertex_proc_exit() */\n", "points 5")
open(hp, "w", encoding="utf-8", newline="\n").write(ht)

cp = "virgl-src/src/vrend/vrend_shader.c"
ct = open(cp, encoding="utf-8", errors="replace").read()
ct = sub1(ct, r"(\n   strbuf_append\(block, \"\\tint drawid_base;\\n\"\);\n)", r"""\1   strbuf_append(block, "\\tfloat point_size;\\n");
""", "points 6")
ct = sub1(ct, r"(\n    if \(!ctx->key->gs_present && !ctx->key->tes_present\)\n       emit_prescale\(glsl_strbufs\);\n)", r"""\1
    /* in the block of emit_prescale() */
    if (ctx->prog_type == TGSI_PROCESSOR_VERTEX && ctx->key->vs.uwp_point_size && !ctx->key->gs_present && !ctx->key->tes_present)
       emit_buf(glsl_strbufs, "gl_PointSize = point_size;\\n");
""", "points 7")
open(cp, "w", encoding="utf-8", newline="\n").write(ct)
report.append("points larger than one pixel")

# ---- Colours with sRGB numbers -------------------------------------------------------------------------------------
#
# Wine gives nearly every picture of a Direct3D 9 game a format with sRGB numbers and says for each use whether they are
# to be converted.  ANGLE on Direct3D 11 converts always, when reading and when writing: everything was too bright, and
# blending was wrong.  Here such pictures are kept with their numbers as they are, and only a use that wants the
# conversion gets it, in the shader.
rt = open(rp, encoding="utf-8", errors="replace").read()
rt = sub1(rt, r"\nstatic bool vrend_resource_supports_view\(", r"""
static bool uwp_linear_storage;

/* A use of a picture that wants the numbers converted, see uwp_keep_srgb_numbers() */
static inline bool uwp_convert_srgb(uint32_t format)
{
   return uwp_linear_storage && util_format_is_srgb(format);
}
\g<0>""", "sRGB 1")
rt = sub1(rt, r"(\n   vrend_check_texture_storage\(tex_conv_table\);\n)", r"""\1
   uwp_keep_srgb_numbers();
""", "sRGB 2")
rt = sub1(rt, r"\nstatic uint64_t uwp_gl_nothing\(void\)\n", r"""
bool uwp_gl3(void);
static void uwp_keep_srgb_numbers(void)
{
   uwp_linear_storage = vrend_state.use_gles && uwp_gl3() && !has_feature(feat_srgb_write_control) &&
                        !has_feature(feat_texture_view);
   if (!uwp_linear_storage)
      return;
   for (enum virgl_formats f = 0; f < VIRGL_FORMAT_MAX; f++) {
      enum virgl_formats l;

      if (tex_conv_table[f].format == VIRGL_FORMAT_NONE || !tex_conv_table[f].internalformat || !util_format_is_srgb((enum pipe_format)f))
         continue;
      l = (enum virgl_formats)util_format_linear((enum pipe_format)f);
      if (l == VIRGL_FORMAT_NONE || !tex_conv_table[l].internalformat)
         continue;
      tex_conv_table[f].internalformat = tex_conv_table[l].internalformat;
      tex_conv_table[f].glformat = tex_conv_table[l].glformat;
      tex_conv_table[f].gltype = tex_conv_table[l].gltype;
   }
}
\g<0>""", "sRGB 3")
# writing
rt = sub1(rt, r"\n      if \(util_format_is_srgb\(surf->format\) &&\n          !vrend_resource_supports_view\(surf->texture, surf->format\)\) \{", r"""
      if (uwp_convert_srgb(surf->format) ||
          (util_format_is_srgb(surf->format) &&
           !vrend_resource_supports_view(surf->texture, surf->format))) {""", "sRGB 4")
rt = sub1(rt, r"\n   if \(surf && util_format_is_srgb\(surf->format\) &&\n       !vrend_resource_supports_view\(surf->texture, surf->format\)\) \{", r"""
   if (surf && util_format_is_srgb(surf->format) &&
       (uwp_linear_storage || !vrend_resource_supports_view(surf->texture, surf->format))) {""", "sRGB 5")
# copying with different formats
rt = sub1(rt, r"(\n   if \(vrend_resource_needs_srgb_decode\(src_res, info->b\.src\.format\)\) \{\n)", r"""
   if (uwp_convert_srgb(info->b.src.format) != uwp_convert_srgb(info->b.dst.format) &&
       (info->b.mask & PIPE_MASK_RGBA)) {
      if (uwp_convert_srgb(info->b.src.format))
         info->needs_manual_srgb_decode = true;
      else
         info->needs_manual_srgb_encode = true;
      info->can_fbo_blit = false;
   }
\1""", "sRGB 6")
# reading
rt = sub1(rt, r"(\n      if \(view->emulated_rect\) \{\n         vrend_shader_sampler_views_mask_set\(key->sampler_views_emulated_rect_mask, i\);\n      \}\n)", r"""\1
      if (uwp_convert_srgb(view->format))
         vrend_shader_sampler_views_mask_set(key->sampler_views_uwp_srgb_mask, i);
""", "sRGB 7")
rt = sub1(rt, r"(\n      if \(shader_view->views\[index\] == view\) \{\n         return;\n      \}\n)", r"""
      if (shader_view->views[index] != view &&
          uwp_convert_srgb(view->format) != (shader_view->views[index] && uwp_convert_srgb(shader_view->views[index]->format))) {
         ctx->sub->shader_dirty = true;
         ctx->sub->cs_shader_dirty = true;
      }
\1""", "sRGB 8")
open(rp, "w", encoding="utf-8", newline="\n").write(rt)

ht = open(hp, encoding="utf-8", errors="replace").read()
ht = sub1(ht, r"(\n   uint64_t sampler_views_emulated_rect_mask\[VREND_SHADER_SAMPLER_VIEWS_MASK_LENGTH\];\n)", r"\1   uint64_t sampler_views_uwp_srgb_mask[VREND_SHADER_SAMPLER_VIEWS_MASK_LENGTH];\n", "sRGB 9")
open(hp, "w", encoding="utf-8", newline="\n").write(ht)

ct = open(cp, encoding="utf-8", errors="replace").read()
ct = sub1(ct, r"\nstatic void translate_tex\(struct dump_ctx \*ctx,", r"""
/* The numbers of an sRGB picture that was read, see uwp_keep_srgb_numbers().  Converted after the filter, as the
 * graphics cards of the time of Direct3D 9 did it. */
static void uwp_emit_srgb(struct dump_ctx *ctx, const struct tgsi_full_instruction *inst, const char *dst, const char *writemask)
{
   size_t n = strlen(dst), m = strlen(writemask);

   if (m && n > m && !strcmp(dst + n - m, writemask))
      n -= m;
   for (int i = 0; i < 3; i++) {
      const char c = "xyz"[i];

      if (inst->Dst[0].Register.WriteMask & (1 << i))
         emit_buff(&ctx->glsl_strbufs, "%.*s.%c = %.*s.%c <= 0.04045 ? %.*s.%c / 12.92 : pow((%.*s.%c + 0.055) / 1.055, 2.4);\\n",
                   (int)n, dst, c, (int)n, dst, c, (int)n, dst, c, (int)n, dst, c);
   }
}
\g<0>""", "sRGB 10")
ct = sub1(ct, r"(\n      translate_tex\(ctx, inst, &sinfo, &dinfo, srcs, dsts\[0\], writemask\);\n)", r"""\1      if (vrend_shader_sampler_views_mask_get(ctx->key->sampler_views_uwp_srgb_mask, sinfo.sreg_index) &&
          !dinfo.dst_override_no_wm[0] && inst->Instruction.Opcode != TGSI_OPCODE_TG4)
         uwp_emit_srgb(ctx, inst, dsts[0], writemask);
""", "sRGB 11")
open(cp, "w", encoding="utf-8", newline="\n").write(ct)
report.append("pictures with sRGB numbers are only converted if the program wants it")

# ---- A depth buffer that is larger than the picture ------------------------------------------------------------------
#
# Direct3D 9 games draw into small pictures (shadows, water, mirrors) with the depth buffer of the screen.  Direct3D 11
# refuses that, nothing was drawn.  Such a picture gets a depth buffer of its own size here.  It is not a copy: games
# clear the depth before they draw into another picture.
rt = open(rp, encoding="utf-8", errors="replace").read()
rh = "virgl-src/src/vrend/vrend_renderer.h"
rht = open(rh, encoding="utf-8", errors="replace").read()
rht = sub1(rht, r"(\n   uint32_t blob_id;\n   struct list_head head;\n   bool is_imported;\n)", r"""\1
   struct { GLuint id; uint32_t w, h; } uwp_depth[4];   /* see uwp_match_depth() */
   uint32_t uwp_n_depth;
""", "depth 1")
open(rh, "w", encoding="utf-8", newline="\n").write(rht)
rt = sub1(rt, r"(\n   uint8_t needs_manual_srgb_encode_bitmask;\n)", r"\1   GLuint uwp_depth;            /* the depth buffer in use is not that of zsurf, see uwp_match_depth() */\n", "depth 2")
rt = sub1(rt, r"(\nstatic void vrend_hw_set_zsurf_texture\(struct vrend_context \*ctx\)\n\{\n   struct vrend_surface \*surf = ctx->sub->zsurf;\n)", r"\1\n   ctx->sub->uwp_depth = 0;\n", "depth 3")
rt = sub1(rt, r"\nvoid vrend_set_framebuffer_state\(struct vrend_context \*ctx,", r"""
static GLuint uwp_depth_like(struct vrend_resource *z, uint32_t w, uint32_t h, bool *made)
{
   uint32_t i;
   GLint old = 0;

   for (i = 0; i < ARRAY_SIZE(z->uwp_depth); i++)
      if (z->uwp_depth[i].id && z->uwp_depth[i].w == w && z->uwp_depth[i].h == h)
         return z->uwp_depth[i].id;
   i = z->uwp_n_depth++ % ARRAY_SIZE(z->uwp_depth);
   if (z->uwp_depth[i].id)
      glDeleteTextures(1, &z->uwp_depth[i].id);
   glGetIntegerv(GL_TEXTURE_BINDING_2D, &old);
   glGenTextures(1, &z->uwp_depth[i].id);
   glBindTexture(GL_TEXTURE_2D, z->uwp_depth[i].id);
   glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
   glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
   glTexStorage2D(GL_TEXTURE_2D, 1, tex_conv_table[z->base.format].internalformat, w, h);
   glBindTexture(GL_TEXTURE_2D, old);
   z->uwp_depth[i].w = w;
   z->uwp_depth[i].h = h;
   *made = true;
   return z->uwp_depth[i].id;
}

static void uwp_match_depth(struct vrend_context *ctx)
{
   struct vrend_sub_context *sub_ctx = ctx->sub;
   struct vrend_surface *z = sub_ctx->zsurf, *c = NULL;
   bool made = false;
   GLuint want = 0;

   for (uint32_t i = 0; i < sub_ctx->nr_cbufs && !c; i++)
      c = sub_ctx->surf[i];
   if (z && c && z->texture && c->texture && tex_conv_table[z->texture->base.format].internalformat) {
      const uint32_t w = u_minify(c->texture->base.width0, c->level), h = u_minify(c->texture->base.height0, c->level);

      if (w != u_minify(z->texture->base.width0, z->level) || h != u_minify(z->texture->base.height0, z->level))
         want = uwp_depth_like(z->texture, w, h, &made);
   }
   if (want == sub_ctx->uwp_depth && !made)
      return;
   if (!want) {
      vrend_hw_set_zsurf_texture(ctx);
      return;
   }
   const struct util_format_description *desc = util_format_description(z->texture->base.format);

   glFramebufferTexture2D(GL_FRAMEBUFFER, util_format_has_depth(desc) ? util_format_has_stencil(desc) ? GL_DEPTH_STENCIL_ATTACHMENT :
                          GL_DEPTH_ATTACHMENT : GL_STENCIL_ATTACHMENT, GL_TEXTURE_2D, want, 0);
   sub_ctx->uwp_depth = want;
   if (made) {
      glDisable(GL_SCISSOR_TEST);
      sub_ctx->scissor_state_dirty = (1 << 0);
      vrend_clear_prepare(sub_ctx, NULL, PIPE_CLEAR_DEPTH | PIPE_CLEAR_STENCIL, NULL, 1.0, 0);
      glClear(GL_DEPTH_BUFFER_BIT | GL_STENCIL_BUFFER_BIT);
      vrend_clear_finish(sub_ctx, PIPE_CLEAR_DEPTH | PIPE_CLEAR_STENCIL);
      if (sub_ctx->rs_state.scissor)
         glEnable(GL_SCISSOR_TEST);
   }
}
\g<0>""", "depth 4")
rt = sub1(rt, r"(\n   vrend_hw_emit_framebuffer_state\(sub_ctx\);\n)(\n   if \(sub_ctx->nr_cbufs > 0 \|\| sub_ctx->zsurf\) \{\n      status = )", r"""\1
   if (vrend_state.use_gles)
      uwp_match_depth(ctx);
\2""", "depth 5")
rt = sub1(rt, r"(\nvoid vrend_renderer_resource_destroy\(struct vrend_resource \*res\)\n\{\n)", r"""\1   for (uint32_t i = 0; i < ARRAY_SIZE(res->uwp_depth); i++)
      if (res->uwp_depth[i].id)
         glDeleteTextures(1, &res->uwp_depth[i].id);
""", "depth 6")
rt = sub1(rt, r"\nstatic void vrend_hw_set_zsurf_texture\(struct vrend_context \*ctx\)\n", r"""
static void vrend_clear_prepare(struct vrend_sub_context *sub_ctx, struct vrend_surface *surf, unsigned buffers,
                                float *colorf, double depth, unsigned stencil);
static void vrend_clear_finish(struct vrend_sub_context *sub_ctx, unsigned buffers);
\g<0>""", "depth 7")

# ---- Reading and copying the depth -----------------------------------------------------------------------------------
#
# OpenGL ES cannot read the depth buffer (games look whether something is in front of the sun) and only copies it between
# equal formats.  Both are done with a shader here.
rt = sub1(rt, r"(\n      if \(src_res->base\.format != dst_res->base\.format\) \{\n)(         if \(!\(src_res->base\.format == PIPE_FORMAT_S8_UINT_Z24_UNORM &&)", r"""\1         if (vrend_state.use_gles)
            return false;
\2""", "depth 8")
rt = sub1(rt, r"\nstatic int vrend_renderer_transfer_send_iov\(struct vrend_context \*ctx,", r"""
static void vrend_renderer_prepare_blit_extra_info(struct vrend_context *ctx, struct vrend_resource *src_res,
                                                   struct vrend_resource *dst_res, struct vrend_blit_info *info);

static int uwp_read_depth(struct vrend_context *ctx, struct vrend_resource *res, const struct iovec *iov, int num_iovs,
                          const struct vrend_transfer_info *info)
{
   const enum virgl_formats f = res->base.format;
   const uint32_t bs = util_format_get_blocksize(f), w = info->box->width, h = info->box->height;
   const uint32_t stride = info->stride ? info->stride : w * bs, layer = info->layer_stride ? info->layer_stride : stride * h;
   struct vrend_renderer_resource_create_args args;
   struct vrend_resource *copy;
   GLint old_fbo = 0;
   float *values;
   char *line;

   if (!w || !h)
      return 0;
   memset(&args, 0, sizeof(args));
   args.width = w;
   args.height = h;
   args.depth = 1;
   args.array_size = 1;
   args.format = VIRGL_FORMAT_R32_FLOAT;
   args.target = PIPE_TEXTURE_2D;
   args.bind = VIRGL_BIND_RENDER_TARGET;
   copy = (struct vrend_resource *)CALLOC_STRUCT(vrend_texture);
   values = malloc((size_t)w * h * 4 * sizeof(float));
   line = malloc((size_t)w * bs);
   if (!copy || !values || !line) {
      free(copy);
      free(values);
      free(line);
      return ENOMEM;
   }
   vrend_renderer_resource_copy_args(&args, copy);
   if (vrend_resource_alloc_texture(copy, args.format, NULL)) {
      free(copy);
      free(values);
      free(line);
      return EINVAL;
   }
   glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &old_fbo);
   for (int z = 0; z < info->box->depth; z++) {
      struct pipe_blit_info b;

      memset(&b, 0, sizeof(b));
      b.src.level = info->level;
      b.src.box = *info->box;
      b.src.box.z += z;
      b.src.box.depth = 1;
      b.src.format = PIPE_FORMAT_Z32_FLOAT;   /* or the stencil would count, and the shader read whole numbers */
      b.dst.box.width = w;
      b.dst.box.height = h;
      b.dst.box.depth = 1;
      b.dst.format = (enum pipe_format)args.format;
      b.mask = PIPE_MASK_RGBA;
      b.filter = PIPE_TEX_FILTER_NEAREST;

      struct vrend_blit_info bi = { .b = b, .src_view = res->gl_id, .dst_view = copy->gl_id, .swizzle = { 0, 1, 2, 3 } };

      vrend_renderer_prepare_blit_extra_info(ctx, res, copy, &bi);
      bi.needs_swizzle = false;
      vrend_renderer_blit_gl(ctx, res, copy, &bi);
      vrend_sync_make_current(ctx->sub->gl_context);
      glPixelStorei(GL_PACK_ALIGNMENT, 4);
      glPixelStorei(GL_PACK_ROW_LENGTH, 0);
      do_readpixels(copy, 0, 0, 0, 0, 0, w, h, GL_RGBA, GL_FLOAT, (GLsizei)MIN2((size_t)w * h * 4 * sizeof(float), INT32_MAX), values);
      for (uint32_t y = 0; y < h; y++) {
         for (uint32_t x = 0; x < w; x++) {
            const double d = CLAMP(values[((size_t)y * w + x) * 4], 0.0f, 1.0f);
            const uint32_t d24 = (uint32_t)(d * 16777215.0 + 0.5);

            switch (f) {
            case VIRGL_FORMAT_Z16_UNORM:
               ((uint16_t *)line)[x] = (uint16_t)(d * 65535.0 + 0.5);
               break;
            case VIRGL_FORMAT_Z32_UNORM:
               ((uint32_t *)line)[x] = (uint32_t)(d * 4294967295.0);
               break;
            case VIRGL_FORMAT_X8Z24_UNORM:
            case VIRGL_FORMAT_S8_UINT_Z24_UNORM:
               ((uint32_t *)line)[x] = d24 << 8;
               break;
            case VIRGL_FORMAT_Z32_FLOAT:
               ((float *)line)[x] = values[((size_t)y * w + x) * 4];
               break;
            case VIRGL_FORMAT_Z32_FLOAT_S8X24_UINT:
               ((float *)line)[x * 2] = values[((size_t)y * w + x) * 4];
               ((uint32_t *)line)[x * 2 + 1] = 0;
               break;
            case VIRGL_FORMAT_Z24X8_UNORM:
            case VIRGL_FORMAT_Z24_UNORM_S8_UINT:
               ((uint32_t *)line)[x] = d24;
               break;
            default:
               memset(line + (size_t)x * bs, 0, bs);
               break;
            }
         }
         vrend_write_to_iovec(iov, num_iovs, info->offset + (uint64_t)z * layer + (uint64_t)y * stride, line, (size_t)w * bs);
      }
   }
   glBindFramebuffer(GL_FRAMEBUFFER, old_fbo);
   vrend_renderer_resource_destroy(copy);
   free(values);
   free(line);
   return 0;
}
\g<0>""", "depth 9")
rt = sub1(rt, r"(\n      if \(can_readpixels\)\n)(         ret = vrend_transfer_send_readpixels\(ctx, res, iov, num_iovs, info\);\n)", r"""
      if (vrend_state.use_gles && vrend_format_is_ds(res->base.format) && res->base.nr_samples <= 1)
         return uwp_read_depth(ctx, res, iov, num_iovs, info);
\1\2""", "depth 10")
# ---- the size of the graphics memory ----
# ANGLE does not tell it, and Wine then tells games that the card has 1024 MB.  Textures count for the memory limit of the
# app, so a game of about 2010 that uses all of it would end the app.  The app says how much there is (UWP_VIDEO_MB).
rt = sub1(rt, r"(\n   if \(!video_memory && has_feature\(feat_nvx_gpu_memory_info\)\)\n      glGetIntegerv\(GL_GPU_MEMORY_INFO_DEDICATED_VIDMEM_NVX, &video_memory\);\n)", r"""\1
#ifdef _WIN32
   if (!video_memory) {
      static bool said;
      char mb[16];
      const unsigned long n = GetEnvironmentVariableA("UWP_VIDEO_MB", mb, sizeof(mb));

      if (n > 0 && n < sizeof(mb))
         video_memory = atoi(mb);
      if (video_memory > 0 && !said) {
         said = true;
         fprintf(stderr, "graphics: Linux is told that the card has %d MB\\n", video_memory);
      }
   }
#endif
""", "graphics memory")
rt = sub1(rt, r"\nstatic uint32_t vrend_renderer_get_video_memory\(void\)\n\{", """
#ifdef _WIN32
__declspec(dllimport) unsigned long __stdcall GetEnvironmentVariableA(const char *, char *, unsigned long);
#endif
\\g<0>""", "graphics memory 2")
# ---- no waiting for the graphics card when a picture is copied ----
# The four corners of the picture are written to the same buffer each time.  Marked as static, ANGLE writes them to memory
# that the graphics card still reads for the copy before this one, so Direct3D waits until everything before that is drawn.
# Each picture of a game ends with such a copy.  Data that is used once goes another way, without waiting.
bp = "virgl-src/src/vrend/vrend_blitter.c"
bt = open(bp, encoding="utf-8", errors="replace").read()
bt = sub1(bt, r"glBufferData\(GL_ARRAY_BUFFER, sizeof\(blit_ctx->vertices\), blit_ctx->vertices, GL_STATIC_DRAW\);",
          "glBufferData(GL_ARRAY_BUFFER, sizeof(blit_ctx->vertices), blit_ctx->vertices, GL_STREAM_DRAW);", "corners of a copy")
open(bp, "w", encoding="utf-8", newline="\n").write(bt)
# ---- how many draws there are and what the work consists of, for the log (see native/tcg/times.py) ----
rt = sub1(rt, r"\nint vrend_draw_vbo\(struct vrend_context \*ctx,\n", "\n/* UWP: for the log */\nvolatile unsigned uwp_draws;\n\\g<0>", "draws 1")
rt = sub1(rt, r"(?s)(\nint vrend_draw_vbo\(struct vrend_context \*ctx,\n.*?\n   if \(ctx->in_error\)\n      return ENOTRECOVERABLE;\n)", r"\1\n   uwp_draws++;\n", "draws 2")
# A program (two shaders together) costs time when it is made (Direct3D compiles it, or it comes from the shader cache) and
# when it draws for the first time (its form for these vertices and this target; some drivers only start then).
rt = sub1(rt, r"\nstatic struct vrend_linked_shader_program \*add_shader_program\(struct vrend_sub_context \*sub_ctx,",
          "\nstatic struct vrend_linked_shader_program *uwp_make_program(struct vrend_sub_context *sub_ctx,", "programs 1")
rt = sub1(rt, r"(?s)(\nstatic struct vrend_linked_shader_program \*uwp_make_program\(.*?\n\}\n)", r"""\1
static struct vrend_linked_shader_program *add_shader_program(struct vrend_sub_context *sub_ctx,
                                                              struct vrend_shader *vs,
                                                              struct vrend_shader *fs,
                                                              struct vrend_shader *gs,
                                                              struct vrend_shader *tcs,
                                                              struct vrend_shader *tes,
                                                              bool separable)
{
   const long long from = uwp_gl_clock();
   struct vrend_linked_shader_program *sprog;
   unsigned us;

   uwp_gl_cmd = UWP_GL_PROGRAM;
   sprog = uwp_make_program(sub_ctx, vs, fs, gs, tcs, tes, separable);
   us = (unsigned)(uwp_gl_clock() - from);
   uwp_gl_made.n++;
   uwp_gl_made.us += us;
   uwp_gl_made.max = MAX2(uwp_gl_made.max, us);
   return sprog;
}
""", "programs 2")
rt = sub1(rt, r"(\n   bool reads_drawid;\n)(\};)", r"\1   bool uwp_drawn;\n\2", "programs 3")
rt = sub1(rt, r"(\n   vrend_use_program\(sub_ctx->prog\);\n)(\n   if \(has_feature\(feat_draw_parameters\) &&\n)", r"""\1
   if (!sub_ctx->prog->uwp_drawn) {
      sub_ctx->prog->uwp_drawn = true;
      uwp_gl_cmd = UWP_GL_FIRST;
   }
\2""", "programs 4")
hp = "virgl-src/src/vrend/vrend_renderer.h"
ht = open(hp, encoding="utf-8", errors="replace").read()
ht = sub1(ht, r"\nint vrend_draw_vbo\(struct vrend_context \*ctx,\n", """
/* UWP: what this library works on, for the log: the number of the command + 1, a new program, or its first draw */
#define UWP_GL_PROGRAM  100
#define UWP_GL_FIRST    101
extern volatile unsigned uwp_gl_cmd;
/* How many programs were made and drew for the first time, how long that took, and the longest (microseconds); and the
   same for other draws that took longer than 3 ms */
struct uwp_gl_count {
   unsigned n, us, max;
};
extern struct uwp_gl_count uwp_gl_made, uwp_gl_first, uwp_gl_slow;
long long uwp_gl_clock(void);
\\g<0>""", "programs 5")
open(hp, "w", encoding="utf-8", newline="\n").write(ht)
dt = open(dp, encoding="utf-8", errors="replace").read()
dt = sub1(dt, r"\nstatic int vrend_decode_ctx_submit_cmd\(struct virgl_context \*ctx,\n", r"""
volatile unsigned uwp_gl_cmd;
struct uwp_gl_count uwp_gl_made, uwp_gl_first, uwp_gl_slow;

#ifdef _WIN32
#include <windows.h>
long long uwp_gl_clock(void)
{
   static LARGE_INTEGER f;
   LARGE_INTEGER t;

   if (!f.QuadPart)
      QueryPerformanceFrequency(&f);
   QueryPerformanceCounter(&t);
   return t.QuadPart / f.QuadPart * 1000000 + t.QuadPart % f.QuadPart * 1000000 / f.QuadPart;
}
#else
#include <time.h>
long long uwp_gl_clock(void)
{
   struct timespec t;

   clock_gettime(CLOCK_MONOTONIC, &t);
   return t.tv_sec * 1000000ll + t.tv_nsec / 1000;
}
#endif
\g<0>""", "programs 6")
dt = sub1(dt, r"\n      ret = decode_table\[cmd\]\(gdctx->grctx, buf, len\);\n", r"""
      const unsigned uwp_made = uwp_gl_made.us;
      const long long uwp_from = cmd == VIRGL_CCMD_DRAW_VBO ? uwp_gl_clock() : 0;

      uwp_gl_cmd = cmd + 1;
      ret = decode_table[cmd](gdctx->grctx, buf, len);
      if (cmd == VIRGL_CCMD_DRAW_VBO) {
         const unsigned us = (unsigned)(uwp_gl_clock() - uwp_from) - (uwp_gl_made.us - uwp_made);
         struct uwp_gl_count *c = uwp_gl_cmd == UWP_GL_FIRST ? &uwp_gl_first : us > 3000 ? &uwp_gl_slow : NULL;

         if (c) {
            c->n++;
            c->us += us;
            if (us > c->max)
               c->max = us;
         }
      }
      uwp_gl_cmd = 0;
""", "programs 7")
open(dp, "w", encoding="utf-8", newline="\n").write(dt)
open(rp, "w", encoding="utf-8", newline="\n").write(rt)
report.append("depth: of the size of the picture, reading, copying between formats")

open("virgl-patch.txt", "w").write("\n".join(report) + "\n")
print("\n".join(report))
if changed == 0:
    sys.exit("PATCH FAILED: could not find or change the EGL extension check in virglrenderer")
