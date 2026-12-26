/*
 * A gamepad for the virtual PC: -device virtio-gamepad-pci
 *
 * Linux sees an Xbox 360 controller, the kind that SDL, Steam and Wine know
 * without any settings.  It only needs the driver of the other virtio input
 * devices (virtio_input), which is in every current Linux.
 *
 * The app sends the state of the real controller with qemu_dll_pad(), see
 * native/uwp_display.c; uwp_pad_state() here sends what has changed to Linux.
 */
#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/main-loop.h"
#include "hw/pci/pci.h"
#include "hw/virtio/virtio.h"
#include "hw/virtio/virtio-input.h"
#include "hw/virtio/virtio-pci.h"
#include "qom/object.h"

#include "standard-headers/linux/input.h"

#define TYPE_VIRTIO_GAMEPAD     "virtio-gamepad-device"
OBJECT_DECLARE_SIMPLE_TYPE(VirtIOGamepad, VIRTIO_GAMEPAD)

#define PAD_AXES    8

struct VirtIOGamepad {
    VirtIOInput parent_obj;
    unsigned buttons;
    int axes[PAD_AXES];
};

static VirtIOGamepad *the_pad;

/* The bits of qemu_dll_pad(), from the lowest one */
static const unsigned short pad_buttons[] = {
    BTN_A, BTN_B, BTN_X, BTN_Y, BTN_TL, BTN_TR, BTN_SELECT, BTN_START,
    BTN_MODE, BTN_THUMBL, BTN_THUMBR,
};

/* Left stick, right stick, triggers, D-pad */
static const struct {
    unsigned short code;
    int min, max, fuzz, flat;
} pad_axes[PAD_AXES] = {
    { ABS_X, -32768, 32767, 16, 128 },
    { ABS_Y, -32768, 32767, 16, 128 },
    { ABS_RX, -32768, 32767, 16, 128 },
    { ABS_RY, -32768, 32767, 16, 128 },
    { ABS_Z, 0, 255, 0, 0 },
    { ABS_RZ, 0, 255, 0, 0 },
    { ABS_HAT0X, -1, 1, 0, 0 },
    { ABS_HAT0Y, -1, 1, 0, 0 },
};

static void pad_send(VirtIOGamepad *pad, unsigned type, unsigned code, int value)
{
    virtio_input_event event = {
        .type = cpu_to_le16(type),
        .code = cpu_to_le16(code),
        .value = cpu_to_le32(value),
    };

    virtio_input_send(VIRTIO_INPUT(pad), &event);
}

/*
 * The new state of the controller: @buttons as in pad_buttons[], @axes in the
 * order of pad_axes[].  In the main thread, with the lock of all devices.
 */
void uwp_pad_state(unsigned buttons, const int *axes);
void uwp_pad_state(unsigned buttons, const int *axes)
{
    VirtIOGamepad *pad = the_pad;
    bool any = false;

    /* Before the driver is there nothing would be sent, and the first real change must not get lost */
    if (!pad || !VIRTIO_INPUT(pad)->active) {
        return;
    }
    for (int i = 0; i < ARRAY_SIZE(pad_buttons); i++) {
        if ((buttons ^ pad->buttons) & (1u << i)) {
            pad_send(pad, EV_KEY, pad_buttons[i], buttons >> i & 1);
            any = true;
        }
    }
    for (int i = 0; i < PAD_AXES; i++) {
        int v = MAX(pad_axes[i].min, MIN(axes[i], pad_axes[i].max));

        if (v != pad->axes[i]) {
            pad_send(pad, EV_ABS, pad_axes[i].code, v);
            pad->axes[i] = v;
            any = true;
        }
    }
    pad->buttons = buttons;
    if (any) {
        pad_send(pad, EV_SYN, SYN_REPORT, 0);
    }
}

static void pad_config(VirtIOInput *vinput, uint8_t select, uint8_t subsel, const void *data, size_t size)
{
    virtio_input_config c = { .select = select, .subsel = subsel, .size = size };

    memcpy(&c.u, data, size);
    virtio_input_add_config(vinput, &c);
}

static void virtio_gamepad_init(Object *obj)
{
    static const char name[] = "Microsoft X-Box 360 pad";
    static const struct virtio_input_devids ids = {
        .bustype = const_le16(BUS_USB),
        .vendor = const_le16(0x045e),
        .product = const_le16(0x028e),
        .version = const_le16(0x0110),
    };
    static virtio_input_config none[] = { { /* end of list */ } };
    VirtIOInput *vinput = VIRTIO_INPUT(obj);
    uint8_t keys[KEY_CNT / 8] = { }, abs[ABS_CNT / 8] = { };
    int last = 0;

    virtio_input_init_config(vinput, none);
    pad_config(vinput, VIRTIO_INPUT_CFG_ID_NAME, 0, name, sizeof(name) - 1);
    pad_config(vinput, VIRTIO_INPUT_CFG_ID_DEVIDS, 0, &ids, sizeof(ids));
    for (int i = 0; i < ARRAY_SIZE(pad_buttons); i++) {
        keys[pad_buttons[i] / 8] |= 1 << pad_buttons[i] % 8;
        last = MAX(last, pad_buttons[i] / 8);
    }
    pad_config(vinput, VIRTIO_INPUT_CFG_EV_BITS, EV_KEY, keys, last + 1);
    last = 0;
    for (int i = 0; i < PAD_AXES; i++) {
        struct virtio_input_absinfo info = {
            .min = cpu_to_le32(pad_axes[i].min),
            .max = cpu_to_le32(pad_axes[i].max),
            .fuzz = cpu_to_le32(pad_axes[i].fuzz),
            .flat = cpu_to_le32(pad_axes[i].flat),
        };

        pad_config(vinput, VIRTIO_INPUT_CFG_ABS_INFO, pad_axes[i].code, &info, sizeof(info));
        abs[pad_axes[i].code / 8] |= 1 << pad_axes[i].code % 8;
        last = MAX(last, pad_axes[i].code / 8);
    }
    pad_config(vinput, VIRTIO_INPUT_CFG_EV_BITS, EV_ABS, abs, last + 1);
}

/* The driver starts or stops: nothing is pressed */
static void virtio_gamepad_change_active(VirtIOInput *vinput)
{
    VirtIOGamepad *pad = VIRTIO_GAMEPAD(vinput);

    pad->buttons = 0;
    memset(pad->axes, 0, sizeof(pad->axes));
    if (vinput->active) {
        fprintf(stderr, "gamepad: Linux uses it\n");
    }
}

static void virtio_gamepad_realize(DeviceState *dev, Error **errp)
{
    the_pad = VIRTIO_GAMEPAD(dev);
}

static void virtio_gamepad_unrealize(DeviceState *dev)
{
    the_pad = NULL;
}

static void virtio_gamepad_class_init(ObjectClass *klass, void *data)
{
    VirtIOInputClass *vic = VIRTIO_INPUT_CLASS(klass);

    vic->realize = virtio_gamepad_realize;
    vic->unrealize = virtio_gamepad_unrealize;
    vic->change_active = virtio_gamepad_change_active;
}

static const TypeInfo virtio_gamepad_info = {
    .name = TYPE_VIRTIO_GAMEPAD,
    .parent = TYPE_VIRTIO_INPUT,
    .instance_size = sizeof(VirtIOGamepad),
    .instance_init = virtio_gamepad_init,
    .class_init = virtio_gamepad_class_init,
};

/* ---------- on the PCI bus ---------- */

typedef struct VirtIOGamepadPCI {
    VirtIOPCIProxy parent_obj;
    VirtIOGamepad vdev;         /* at the place where virtio_input_pci_realize() looks for it */
} VirtIOGamepadPCI;

static void virtio_gamepad_pci_initfn(Object *obj)
{
    VirtIOGamepadPCI *pad = (VirtIOGamepadPCI *)VIRTIO_PCI(obj);

    virtio_instance_init_common(obj, &pad->vdev, sizeof(pad->vdev), TYPE_VIRTIO_GAMEPAD);
}

static const VirtioPCIDeviceTypeInfo virtio_gamepad_pci_info = {
    .generic_name = "virtio-gamepad-pci",
    .parent = "virtio-input-pci",
    .instance_size = sizeof(VirtIOGamepadPCI),
    .instance_init = virtio_gamepad_pci_initfn,
};

static void virtio_gamepad_register(void)
{
    type_register_static(&virtio_gamepad_info);
    virtio_pci_types_register(&virtio_gamepad_pci_info);
}

type_init(virtio_gamepad_register)
