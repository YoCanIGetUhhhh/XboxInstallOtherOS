"""Sound: add QEMU audio driver "xaudio2" (native/qemu_xaudio2audio.c -> qemu-src/audio/xaudio2audio.c).

Registers the new driver name with QEMU's option system (qapi/audio.json) and the two places in audio/ that
list every driver. The sound itself is played by native/uwp_audio.c, linked into qemu.dll.
Run from the folder that contains qemu-src.
"""
import os
import shutil
import sys

root = "qemu-src/"


def edit(path, old, new, what):
    t = open(root + path, encoding="utf-8").read()
    if t.count(old) != 1:
        sys.exit("PATCH FAILED (audio %s): found %d times in %s" % (what, t.count(old), path))
    open(root + path, "w", encoding="utf-8", newline="\n").write(t.replace(old, new))


here = os.path.dirname(os.path.abspath(__file__))
shutil.copy(os.path.join(here, "qemu_xaudio2audio.c"), root + "audio/xaudio2audio.c")

edit("qapi/audio.json", "  'data': [ 'none',\n", "  'data': [ 'none',\n            'xaudio2',\n", "enum")
edit("qapi/audio.json", "    'none':      'AudiodevGenericOptions',\n",
     "    'none':      'AudiodevGenericOptions',\n    'xaudio2':   'AudiodevGenericOptions',\n", "union")
edit("audio/audio_template.h", "    case AUDIODEV_DRIVER_NONE:\n        return dev->u.none.TYPE;\n",
     "    case AUDIODEV_DRIVER_NONE:\n        return dev->u.none.TYPE;\n"
     "    case AUDIODEV_DRIVER_XAUDIO2:\n        return dev->u.xaudio2.TYPE;\n", "template")
edit("audio/audio.c", "        CASE(NONE, none, );\n", "        CASE(NONE, none, );\n        CASE(XAUDIO2, xaudio2, );\n", "pdos")
# QEMU 11 has two more driver lists in audio.c (audio_get_pdo_out / audio_get_pdo_in). A driver missing from
# them makes QEMU stop at start-up (abort() in audio_validate_opts): that was the QEMU 11.2 crash on the Xbox.
a = open(root + "audio/audio.c", encoding="utf-8").read()
for d in ("out", "in"):
    old = "    case AUDIODEV_DRIVER_NONE:\n        return dev->u.none.%s;\n" % d
    if old in a:
        edit("audio/audio.c", old, old + "    case AUDIODEV_DRIVER_XAUDIO2:\n        return dev->u.xaudio2.%s;\n" % d,
             "pdo_" + d)
        print("QEMU 11 driver list audio_get_pdo_%s: xaudio2 added" % d)
edit("audio/meson.build", "  'noaudio.c',\n", "  'noaudio.c',\n  'xaudio2audio.c',\n", "meson")
print("QEMU audio driver xaudio2 added")

# ---------- the sound card of the virtual machine: a thread of its own (native/qemu_sound.c) ----------
if not open(root + "VERSION").read().startswith("10.0"):
    print("sound thread: only for QEMU 10.0, nothing changed")
    sys.exit(0)
shutil.copy(os.path.join(here, "qemu_sound.c"), root + "hw/audio/uwp-sound.c")
shutil.copy(os.path.join(here, "qemu_sound.h"), root + "include/hw/audio/uwp-sound.h")
edit("hw/audio/meson.build", "if_true: files('intel-hda.c', 'hda-codec.c'))", "if_true: files('intel-hda.c', 'hda-codec.c', 'uwp-sound.c'))", "meson, sound thread")

HDA = "hw/audio/hda-codec.c"
edit(HDA, '#include "audio/audio.h"\n', '#include "audio/audio.h"\n#include "hw/audio/uwp-sound.h"\n', "header")
edit(HDA, "    QEMUTimer *buft;\n    int64_t buft_start;\n};\n", "    QEMUTimer *buft;\n    int64_t buft_start;\n    UwpSound *sound;    /* the thread that does all of this instead */\n};\n", "field")
edit(HDA, "static void hda_audio_set_running(HDAAudioStream *st, bool running)\n{\n", """static bool hda_sound_fetch(void *opaque, uint8_t *buf, uint32_t len)
{
    HDAAudioStream *st = opaque;

    return hda_codec_xfer(&st->state->hda, st->stream, true, buf, len);
}

static void hda_audio_set_running(HDAAudioStream *st, bool running)
{
""", "fetch")
edit(HDA, "    trace_hda_audio_running(st->node->name, st->stream, st->running);\n", """    trace_hda_audio_running(st->node->name, st->stream, st->running);
    if (st->sound) {
        uwp_sound_run(st->sound, running);
        return;
    }
""", "start and stop")
edit(HDA, "    left = left * 255 / QEMU_HDA_AMP_STEPS;\n", """    if (st->sound) {
        uwp_sound_volume(st->sound, left * 256 / QEMU_HDA_AMP_STEPS, right * 256 / QEMU_HDA_AMP_STEPS);
        return;
    }

    left = left * 255 / QEMU_HDA_AMP_STEPS;
""", "volume")
edit(HDA, "    if (st->output) {\n        if (use_timer) {\n            cb = hda_audio_output_cb;\n", """    if (st->sound) {
        uwp_sound_format(st->sound, st->as.freq, st->as.nchannels);
        return;
    }
    if (st->output) {
        if (use_timer) {
            cb = hda_audio_output_cb;
""", "format")
edit(HDA, "                st->output = true;\n", "                st->output = true;\n                st->sound = uwp_sound_new(hda_sound_fetch, st);\n", "a new stream")

INPUT = "ui/input.c"        # to tell a volume that the user has switched off from one that was off from the start
edit(INPUT, '#include "system/runstate.h"\n', '#include "system/runstate.h"\n#include "hw/audio/uwp-sound.h"\n', "header")
edit(INPUT, "    replay_input_event(src, evt);\n}\n", """    if (evt->type == INPUT_EVENT_KIND_KEY || evt->type == INPUT_EVENT_KIND_BTN) {
        uwp_sound_press();
    }

    replay_input_event(src, evt);
}
""", "a key or a button")

CARD = "hw/audio/intel-hda.c"
edit(CARD, "    int64_t wall_base_ns;\n", "    int64_t wall_base_ns;\n    QEMUBH *irq_bh;         /* for a stream that another thread moves on, see native/patch_qemu_audio.py */\n    uint32_t irq_streams;\n", "fields")
edit(CARD, "static bool intel_hda_xfer(HDACodecDevice *dev, uint32_t stnr, bool output,\n", """static void intel_hda_irq_bh(void *opaque)
{
    IntelHDAState *d = opaque;
    uint32_t streams = qatomic_xchg(&d->irq_streams, 0);

    for (int i = 0; i < 8; i++) {
        if ((streams & (1 << i)) && (d->st[i].ctl & 0x02)) {
            d->st[i].ctl |= (1 << 26); /* buffer completion interrupt */
        }
    }
    intel_hda_update_irq(d);
}

static bool intel_hda_xfer(HDACodecDevice *dev, uint32_t stnr, bool output,
""", "interrupt")
c = open(root + CARD, encoding="utf-8").read()
i = c.index("static bool intel_hda_xfer(")
f = c[i:c.index("\n}\n", i)]
g = f
for a, b in (("    const MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;\n",
              "    /* Only memory: the thread of the sound comes here without the lock of all devices */\n    const MemTxAttrs attrs = { .memory = true };\n"),
             ("    if (irq) {\n", "    if (irq && !bql_locked()) {\n        qatomic_or(&d->irq_streams, 1 << (st - d->st));\n        qemu_bh_schedule(d->irq_bh);\n    } else if (irq) {\n")):
    if g.count(a) != 1:
        sys.exit("PATCH FAILED (audio, sound card): found %d times: %s" % (g.count(a), a))
    g = g.replace(a, b)
open(root + CARD, "w", encoding="utf-8", newline="\n").write(c.replace(f, g))
edit(CARD, "    hda_codec_bus_init(DEVICE(pci), &d->codecs, sizeof(d->codecs),\n", "    d->irq_bh = qemu_bh_new(intel_hda_irq_bh, d);\n    hda_codec_bus_init(DEVICE(pci), &d->codecs, sizeof(d->codecs),\n", "new card")
edit(CARD, "    IntelHDAState *d = INTEL_HDA(pci);\n\n    msi_uninit(&d->pci);\n", "    IntelHDAState *d = INTEL_HDA(pci);\n\n    qemu_bh_delete(d->irq_bh);\n    msi_uninit(&d->pci);\n", "end of the card")
if '#include "qemu/main-loop.h"\n' not in open(root + CARD, encoding="utf-8").read():
    edit(CARD, '#include "qemu/module.h"\n', '#include "qemu/module.h"\n#include "qemu/main-loop.h"\n', "header of the card")
print("sound thread added")
