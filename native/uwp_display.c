/* A screen, keyboard and mouse for QEMU inside the Xbox app.
 *
 * QEMU normally shows the virtual PC's screen with its own window (SDL, GTK ...).
 * That is not possible in an Xbox app, so this file plugs in a tiny "display" that
 * only copies the virtual screen into a memory buffer. The app (C#) reads that buffer
 * about 30 times a second and draws it. Keys and mouse movement go the other way:
 * the app calls the functions at the bottom, which queue the events for QEMU.
 *
 * "Fast screen" (UWP_FAST_SCREEN=1): a thread of its own sends the changed parts of the
 * picture straight to the app's panel, as soon as they are there. That saves two copies of
 * the whole picture and the waiting for the app's next look.  See screen_thread().
 *
 * This file is compiled inside the QEMU build (same headers and flags as QEMU's own
 * ui/console.c), see native/compile_like_qemu.py.
 */
#include "qemu/osdep.h"
#include "qemu/thread.h"
#include "qemu/main-loop.h"
#include "ui/console.h"
#include "ui/input.h"
#include "ui/surface.h"

#define EXPORT __attribute__((dllexport))

#define MAX_W 2560
#define MAX_H 1600

/* ---------- screen ---------- */

static DisplayChangeListener g_dcl;
static DisplaySurface *g_surface;
static bool g_dirty;

static QemuMutex g_frame_lock;
static uint32_t *g_frame;       /* finished picture, tightly packed, BGRA, alpha forced to 255 */
static int g_frame_w, g_frame_h;
static int g_frame_seq;         /* goes up every time the picture changes */
static volatile int g_ready;    /* 1 once everything below is set up */

/* ---------- fast screen ---------- */

/* native/uwp_d3d.c */
int uwp_soft_resize(int w, int h);
void uwp_soft_update(const void *src, int stride, int x, int y, int w, int h);
int uwp_soft_show(void);
const char *uwp_d3d_error(void);
/* native/uwp_jit.c */
int uwp_env(const char *name, char *out, int cap);
/* native/uwp_entry.c */
extern void *uwp_panel;
extern volatile long uwp_direct_frames;
extern volatile int uwp_direct_w, uwp_direct_h, uwp_snap_req;

static bool g_fast;
static QemuMutex g_surface_lock;    /* the surface does not go away while the thread reads it */
static QemuMutex g_change_lock;     /* the fields below */
static QemuCond g_change_cond;
static int g_x0, g_y0, g_x1, g_y1;  /* the part of the picture that has changed; empty if g_x1 is 0 */
static bool g_pointer_changed;
static int g_pointer_x, g_pointer_y;
static bool g_pointer_on;
static QEMUCursor *g_pointer;       /* a copy of its own; also its reference count belongs to g_change_lock */

/*
 * The mouse pointer of the virtual PC is not part of the picture with the cards that have their own (virtio).  With a
 * mouse there is the pointer of the Xbox at the same place, which is always faster, so this one is not drawn.  The app
 * asks for it when the pointer is moved with the controller.
 */
volatile int uwp_draw_pointer;

EXPORT void qemu_dll_draw_pointer(int on)
{
    uwp_draw_pointer = on;
    if (g_ready && g_fast) {
        qemu_mutex_lock(&g_change_lock);
        g_pointer_changed = true;
        qemu_cond_signal(&g_change_cond);
        qemu_mutex_unlock(&g_change_lock);
    }
}

static void pointer_put(QEMUCursor *c)
{
    if (c) {
        qemu_mutex_lock(&g_change_lock);
        cursor_unref(c);
        qemu_mutex_unlock(&g_change_lock);
    }
}

static void fast_changed(int x, int y, int w, int h)
{
    qemu_mutex_lock(&g_change_lock);
    if (g_x1) {
        g_x0 = MIN(g_x0, x);
        g_y0 = MIN(g_y0, y);
        g_x1 = MAX(g_x1, x + w);
        g_y1 = MAX(g_y1, y + h);
    } else {
        g_x0 = x;
        g_y0 = y;
        g_x1 = x + w;
        g_y1 = y + h;
    }
    qemu_cond_signal(&g_change_cond);
    qemu_mutex_unlock(&g_change_lock);
}

/* Send a part of the surface to the graphics card, cut to the size of the picture. */
static void fast_update(DisplaySurface *s, int x0, int y0, int x1, int y1)
{
    x0 = MAX(x0, 0);
    y0 = MAX(y0, 0);
    x1 = MIN(x1, surface_width(s));
    y1 = MIN(y1, surface_height(s));
    if (x1 > x0 && y1 > y0) {
        uwp_soft_update((uint8_t *)surface_data(s) + (size_t)y0 * surface_stride(s) + x0 * 4,
                        surface_stride(s), x0, y0, x1 - x0, y1 - y0);
    }
}

/* The pointer over the picture (colours already multiplied with alpha, like X11 and Windows send them) */
static void fast_pointer(DisplaySurface *s, QEMUCursor *c, int px, int py)
{
    int x0 = MAX(px, 0), y0 = MAX(py, 0);
    int x1 = MIN(px + c->width, surface_width(s)), y1 = MIN(py + c->height, surface_height(s));
    g_autofree uint32_t *buf = NULL;

    if (x1 <= x0 || y1 <= y0) {
        return;
    }
    buf = g_malloc((size_t)(x1 - x0) * (y1 - y0) * 4);
    for (int y = y0; y < y1; y++) {
        const uint32_t *below = (uint32_t *)((uint8_t *)surface_data(s) + (size_t)y * surface_stride(s)) + x0;
        const uint32_t *p = c->data + (size_t)(y - py) * c->width + (x0 - px);
        uint32_t *out = buf + (size_t)(y - y0) * (x1 - x0);

        for (int x = 0; x < x1 - x0; x++) {
            unsigned a = p[x] >> 24;
            uint32_t v = 0;

            for (int k = 0; k < 24; k += 8) {
                unsigned b = (p[x] >> k & 255) + (below[x] >> k & 255) * (255 - a) / 255;

                v |= MIN(b, 255u) << k;
            }
            out[x] = v;
        }
    }
    uwp_soft_update(buf, (x1 - x0) * 4, x0, y0, x1 - x0, y1 - y0);
}

static void *screen_thread(void *opaque)
{
    int w = 0, h = 0;                       /* size of the picture on the graphics card */
    int px = 0, py = 0, pw = 0, ph = 0;     /* where the pointer is in it */
    bool told = false;

#ifdef _WIN32
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL);
#endif
    for (;;) {
        int x0, y0, x1, y1, nx, ny;
        bool pointer_changed, resize;
        QEMUCursor *c;
        DisplaySurface *s;

        qemu_mutex_lock(&g_change_lock);
        while (!g_x1 && !g_pointer_changed) {
            qemu_cond_wait(&g_change_cond, &g_change_lock);
        }
        x0 = g_x0;
        y0 = g_y0;
        x1 = g_x1;
        y1 = g_y1;
        g_x1 = 0;
        pointer_changed = g_pointer_changed;
        g_pointer_changed = false;
        c = uwp_draw_pointer && g_pointer_on && g_pointer ? cursor_ref(g_pointer) : NULL;
        nx = g_pointer_x;
        ny = g_pointer_y;
        qemu_mutex_unlock(&g_change_lock);

        qemu_mutex_lock(&g_surface_lock);
        s = g_surface;
        resize = s && surface_bytes_per_pixel(s) == 4 && (surface_width(s) != w || surface_height(s) != h);
        if (resize) {
            w = surface_width(s);
            h = surface_height(s);
        }
        qemu_mutex_unlock(&g_surface_lock);
        if (resize) {
            if (!uwp_soft_resize(w, h)) {
                pointer_put(c);
                break;
            }
            if (!told) {
                fprintf(stderr, "fast screen: %s\n", uwp_d3d_error());
                told = true;
            }
            x0 = y0 = 0;
            x1 = w;
            y1 = h;
            pw = 0;
        }

        qemu_mutex_lock(&g_surface_lock);
        s = g_surface;
        if (!s || surface_bytes_per_pixel(s) != 4 || surface_width(s) != w || surface_height(s) != h) {
            /* There is another one already: its first update comes, see uwp_gfx_switch(). */
            qemu_mutex_unlock(&g_surface_lock);
            pointer_put(c);
            continue;
        }
        if (x1) {
            fast_update(s, x0, y0, x1, y1);
        }
        if (pw && (pointer_changed || (x1 && x0 < px + pw && x1 > px && y0 < py + ph && y1 > py))) {
            fast_update(s, px, py, px + pw, py + ph);
            pw = 0;
        }
        if (c && !pw) {
            px = nx;
            py = ny;
            pw = c->width;
            ph = c->height;
            fast_pointer(s, c, px, py);
        }
        qemu_mutex_unlock(&g_surface_lock);
        pointer_put(c);

        if (!uwp_soft_show()) {
            break;
        }
        uwp_direct_w = w;
        uwp_direct_h = h;
        uwp_direct_frames++;
    }

    fprintf(stderr, "fast screen: %s; back to the normal way\n", uwp_d3d_error());
    qatomic_set(&g_fast, false);
    qatomic_set(&g_dirty, true);
    uwp_direct_frames = 0;                  /* tells the app to show its own copy again */
    return NULL;
}

static void uwp_gfx_switch(DisplayChangeListener *dcl, DisplaySurface *new_surface)
{
    if (g_fast) {
        qemu_mutex_lock(&g_surface_lock);
        g_surface = new_surface;
        qemu_mutex_unlock(&g_surface_lock);
        if (new_surface) {
            fast_changed(0, 0, surface_width(new_surface), surface_height(new_surface));
        }
        return;
    }
    g_surface = new_surface;
    g_dirty = true;
}

static void uwp_gfx_update(DisplayChangeListener *dcl, int x, int y, int w, int h)
{
    if (g_fast) {
        fast_changed(x, y, w, h);
        return;
    }
    g_dirty = true;
}

static void uwp_mouse_set(DisplayChangeListener *dcl, int x, int y, bool on)
{
    qemu_mutex_lock(&g_change_lock);
    g_pointer_changed |= uwp_draw_pointer && (x != g_pointer_x || y != g_pointer_y || on != g_pointer_on);
    g_pointer_x = x;
    g_pointer_y = y;
    g_pointer_on = on;
    if (g_pointer_changed) {
        qemu_cond_signal(&g_change_cond);
    }
    qemu_mutex_unlock(&g_change_lock);
}

static void uwp_cursor_define(DisplayChangeListener *dcl, QEMUCursor *cursor)
{
    QEMUCursor *c = cursor_alloc(cursor->width, cursor->height);

    if (!c) {
        return;
    }
    c->hot_x = cursor->hot_x;
    c->hot_y = cursor->hot_y;
    memcpy(c->data, cursor->data, (size_t)c->width * c->height * 4);
    qemu_mutex_lock(&g_change_lock);
    cursor_unref(g_pointer);
    g_pointer = c;
    g_pointer_changed |= uwp_draw_pointer != 0;
    if (g_pointer_changed) {
        qemu_cond_signal(&g_change_cond);
    }
    qemu_mutex_unlock(&g_change_lock);
}

/* Only accept the 32-bit format we copy from; QEMU's VGA converts for us otherwise. */
static bool uwp_check_format(DisplayChangeListener *dcl, pixman_format_code_t format)
{
    return format == PIXMAN_x8r8g8b8;
}

static void uwp_refresh(DisplayChangeListener *dcl)
{
    DisplaySurface *s;
    int w, h, y, x, stride;
    const uint8_t *src;

    graphic_hw_update(dcl->con);

    s = g_surface;
    if (g_fast) {
        /* Only for a screenshot of the app, or if the thread has given up */
        if (!uwp_snap_req || !s) {
            return;
        }
        uwp_snap_req = 0;
    } else if (!g_dirty || !s) {
        return;
    }
    g_dirty = false;

    if (surface_bytes_per_pixel(s) != 4) {
        return;
    }
    w = surface_width(s);
    h = surface_height(s);
    if (w > MAX_W) {
        w = MAX_W;
    }
    if (h > MAX_H) {
        h = MAX_H;
    }
    stride = surface_stride(s);
    src = surface_data(s);

    qemu_mutex_lock(&g_frame_lock);
    for (y = 0; y < h; y++) {
        const uint32_t *row = (const uint32_t *)(src + (size_t)y * stride);
        uint32_t *out = g_frame + (size_t)y * w;
        for (x = 0; x < w; x++) {
            out[x] = row[x] | 0xFF000000u;
        }
    }
    g_frame_w = w;
    g_frame_h = h;
    g_frame_seq++;
    qemu_mutex_unlock(&g_frame_lock);
}

static const DisplayChangeListenerOps g_dcl_ops = {
    .dpy_name          = "xbox-uwp",
    .dpy_refresh       = uwp_refresh,
    .dpy_gfx_update    = uwp_gfx_update,
    .dpy_gfx_switch    = uwp_gfx_switch,
    .dpy_gfx_check_format = uwp_check_format,
    .dpy_mouse_set     = uwp_mouse_set,
    .dpy_cursor_define = uwp_cursor_define,
};

/* ---------- keyboard and mouse ---------- */

enum { EV_KEY = 1, EV_MOUSE = 2, EV_ABS = 3, EV_PAD = 4 };

typedef struct UwpEvent {
    int type;
    int a, b, c, d;   /* key: a = key number, b = down.  mouse: a = dx, b = dy, c = wheel, d = buttons.
                         gamepad: a = buttons, b and c = sticks (x low, y high half), d = triggers and D-pad */
} UwpEvent;

#define QUEUE_SIZE 2048
static UwpEvent g_queue[QUEUE_SIZE];
static int g_q_head, g_q_tail;
static QemuMutex g_q_lock;
static QEMUBH *g_input_bh;
static int g_buttons_down;      /* buttons QEMU has been told are pressed (1 left, 2 right, 4 middle) */

static void queue_push(const UwpEvent *ev)
{
    int next;
    if (!g_ready) {
        return;
    }
    qemu_mutex_lock(&g_q_lock);
    next = (g_q_tail + 1) % QUEUE_SIZE;
    if (next != g_q_head) {         /* drop the event if the queue is full */
        g_queue[g_q_tail] = *ev;
        g_q_tail = next;
    }
    qemu_mutex_unlock(&g_q_lock);
    qemu_bh_schedule(g_input_bh);
}

static void set_button(int mask, InputButton btn, int want)
{
    bool now = (g_buttons_down & mask) != 0;
    if (want && !now) {
        qemu_input_queue_btn(NULL, btn, true);
        g_buttons_down |= mask;
    } else if (!want && now) {
        qemu_input_queue_btn(NULL, btn, false);
        g_buttons_down &= ~mask;
    }
}

void uwp_pad_state(unsigned buttons, const int *axes);     /* in qemu_gamepad.c */

/* Runs inside QEMU's own thread, so it is safe to talk to the input system here. */
static void input_bh(void *opaque)
{
    for (;;) {
        UwpEvent ev;

        qemu_mutex_lock(&g_q_lock);
        if (g_q_head == g_q_tail) {
            qemu_mutex_unlock(&g_q_lock);
            break;
        }
        ev = g_queue[g_q_head];
        g_q_head = (g_q_head + 1) % QUEUE_SIZE;
        qemu_mutex_unlock(&g_q_lock);

        if (ev.type == EV_KEY) {
            qemu_input_event_send_key_number(NULL, ev.a, ev.b != 0);
            qemu_input_event_sync();
        } else if (ev.type == EV_ABS) {
            /* a = x, b = y, both 0..32767 across the whole virtual screen */
            qemu_input_queue_abs(NULL, INPUT_AXIS_X, ev.a, 0, 32767);
            qemu_input_queue_abs(NULL, INPUT_AXIS_Y, ev.b, 0, 32767);
            set_button(1, INPUT_BUTTON_LEFT, ev.d & 1);
            set_button(2, INPUT_BUTTON_RIGHT, ev.d & 2);
            set_button(4, INPUT_BUTTON_MIDDLE, ev.d & 4);
            if (ev.c > 0) {
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_UP, true);
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_UP, false);
            } else if (ev.c < 0) {
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_DOWN, true);
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_DOWN, false);
            }
            qemu_input_event_sync();
        } else if (ev.type == EV_PAD) {
            const int axes[8] = {
                (int16_t)ev.b, ev.b >> 16, (int16_t)ev.c, ev.c >> 16,
                ev.d & 255, ev.d >> 8 & 255, (ev.d >> 16 & 3) - 1, (ev.d >> 18 & 3) - 1,
            };

            uwp_pad_state(ev.a, axes);
        } else if (ev.type == EV_MOUSE) {
            if (ev.a) {
                qemu_input_queue_rel(NULL, INPUT_AXIS_X, ev.a);
            }
            if (ev.b) {
                qemu_input_queue_rel(NULL, INPUT_AXIS_Y, ev.b);
            }
            set_button(1, INPUT_BUTTON_LEFT, ev.d & 1);
            set_button(2, INPUT_BUTTON_RIGHT, ev.d & 2);
            set_button(4, INPUT_BUTTON_MIDDLE, ev.d & 4);
            if (ev.c > 0) {
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_UP, true);
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_UP, false);
            } else if (ev.c < 0) {
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_DOWN, true);
                qemu_input_queue_btn(NULL, INPUT_BUTTON_WHEEL_DOWN, false);
            }
            qemu_input_event_sync();
        }
    }
}

/* ---------- start-up hook (called from QEMU's main loop start, see build.yml) ---------- */

void uwp_after_init(void)
{
    QemuConsole *con;

    qemu_mutex_init(&g_frame_lock);
    qemu_mutex_init(&g_q_lock);
    g_frame = g_malloc0((size_t)MAX_W * MAX_H * 4);
    g_q_head = g_q_tail = 0;
    g_buttons_down = 0;
    g_frame_seq = 0;
    g_input_bh = qemu_bh_new(input_bh, NULL);

    qemu_mutex_init(&g_surface_lock);
    qemu_mutex_init(&g_change_lock);
    qemu_cond_init(&g_change_cond);

    con = qemu_console_lookup_by_index(0);
    if (con && qemu_console_is_graphic(con)) {
        static QemuThread thread;
        char fast[8];

        if (uwp_panel && uwp_env("UWP_FAST_SCREEN", fast, sizeof(fast)) && fast[0] == '1') {
            g_fast = true;
            /* For the parts that QEMU has to look for itself, such as the text at the start */
            g_dcl.update_interval = 16;
            qemu_thread_create(&thread, "screen", screen_thread, NULL, QEMU_THREAD_DETACHED);
        }
        g_dcl.con = con;
        g_dcl.ops = &g_dcl_ops;
        register_displaychangelistener(&g_dcl);
        fprintf(stderr, "uwp_display: screen attached\n");
    } else {
        fprintf(stderr, "uwp_display: this virtual PC has no screen (no VGA device)\n");
    }
    g_ready = 1;
}

/* ---------- functions the app calls ---------- */

/* Copies the newest picture into dst (BGRA, w*h*4 bytes) if it changed since *seq.
   Returns 1 when dst now holds a new picture, 0 when nothing changed. */
EXPORT int qemu_dll_get_frame(uint8_t *dst, int cap_bytes, int *w, int *h, int *seq)
{
    int result = 0;

    if (!g_ready || !dst || !w || !h || !seq) {
        return 0;
    }
    qemu_mutex_lock(&g_frame_lock);
    if (g_frame_seq != *seq && g_frame_w > 0 && g_frame_h > 0 &&
        (size_t)g_frame_w * g_frame_h * 4 <= (size_t)cap_bytes) {
        memcpy(dst, g_frame, (size_t)g_frame_w * g_frame_h * 4);
        *w = g_frame_w;
        *h = g_frame_h;
        *seq = g_frame_seq;
        result = 1;
    }
    qemu_mutex_unlock(&g_frame_lock);
    return result;
}

/* key_number: PC scan code (set 1); keys with an 0xE0 prefix have 0x80 added.  down: 1 pressed, 0 released. */
EXPORT void qemu_dll_key(int key_number, int down)
{
    UwpEvent ev = { EV_KEY, key_number, down, 0, 0 };
    queue_push(&ev);
}

/* dx, dy: how far the mouse moved.  wheel: >0 up, <0 down.  buttons: 1 left, 2 right, 4 middle (held now). */
EXPORT void qemu_dll_mouse(int dx, int dy, int wheel, int buttons)
{
    UwpEvent ev = { EV_MOUSE, dx, dy, wheel, buttons };
    queue_push(&ev);
}

/* x, y: where the pointer is, 0..32767 across the whole virtual screen (for the virtio-tablet device).
   wheel: >0 up, <0 down.  buttons: 1 left, 2 right, 4 middle (held now). */
EXPORT void qemu_dll_abs(int x, int y, int wheel, int buttons)
{
    UwpEvent ev = { EV_ABS, x, y, wheel, buttons };
    queue_push(&ev);
}

/* The Xbox controller as a gamepad of the virtual PC (-device virtio-gamepad-pci).
   buttons: 1 A, 2 B, 4 X, 8 Y, 16 LB, 32 RB, 64 View, 128 Menu, 256 Xbox button, 512 left stick, 1024 right stick.
   Sticks -32768..32767 (down and right are positive), triggers 0..255, D-pad -1..1. */
EXPORT void qemu_dll_pad(int buttons, int lx, int ly, int rx, int ry, int lt, int rt, int hx, int hy)
{
    UwpEvent ev = {
        EV_PAD, buttons, (int)((lx & 0xffffu) | (unsigned)ly << 16), (int)((rx & 0xffffu) | (unsigned)ry << 16),
        (lt & 255) | (rt & 255) << 8 | ((hx + 1) & 3) << 16 | ((hy + 1) & 3) << 18
    };
    queue_push(&ev);
}
