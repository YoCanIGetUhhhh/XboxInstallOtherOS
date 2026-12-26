"""A gamepad for the virtual PC (native/qemu_gamepad.c -> qemu-src/hw/virtio/virtio-gamepad.c): -device virtio-gamepad-pci"""
import os
import shutil
import sys

here = os.path.dirname(os.path.abspath(__file__))
shutil.copy(os.path.join(here, "qemu_gamepad.c"), "qemu-src/hw/virtio/virtio-gamepad.c")
p = "qemu-src/hw/virtio/meson.build"
s = open(p).read()
a = "virtio_pci_ss.add(when: 'CONFIG_VIRTIO_INPUT', if_true: files('virtio-input-pci.c'))\n"
if s.count(a) != 1:
    sys.exit("patch_qemu_gamepad: the list of files in hw/virtio/meson.build was not found")
open(p, "w").write(s.replace(a, a.replace("'virtio-input-pci.c'", "'virtio-input-pci.c', 'virtio-gamepad.c'")))
print("patch_qemu_gamepad: OK")
