#!/bin/busybox sh
/bin/busybox mkdir -p /usr/bin /proc /sys /dev /tmp
/bin/busybox --install -s /bin 2>/dev/null
export PATH=/bin:/usr/bin
mount -t proc proc /proc; mount -t sysfs sys /sys; mount -t devtmpfs dev /dev 2>/dev/null
exec > /dev/console 2>&1
mkdir /r; mount -t ramfs r /r; cd /r; cpio -idmu < /dev/vda 2>/dev/null
mount -t proc proc /r/proc; mount -t sysfs sys /r/sys; mount -t devtmpfs dev /r/dev
exec chroot /r /init
