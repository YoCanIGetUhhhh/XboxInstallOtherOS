#!/bin/busybox sh
/bin/busybox --install -s /usr/bin 2>/dev/null
mount -t proc proc /proc; mount -t sysfs sys /sys; mount -t devtmpfs dev /dev 2>/dev/null
mkdir -p /tmp /dev/shm /root /run; mount -t tmpfs tmp /tmp; mount -t tmpfs shm /dev/shm
exec > /dev/console 2>&1
export HOME=/root PATH=/usr/bin:/usr/sbin MOZ_HEADLESS=1
ldconfig 2>/dev/null; fc-cache 2>/dev/null
echo "BENCH boot $(cut -d' ' -f1 /proc/uptime)"
N=$(sed -n 's/.*ffruns=\([0-9]*\).*/\1/p' /proc/cmdline); [ -n "$N" ] || N=3
for i in $(seq $N); do
  a=$(cut -d' ' -f1 /proc/uptime); firefox --headless --screenshot /tmp/t.png file:///ff.html > /tmp/ff.log 2>&1; b=$(cut -d' ' -f1 /proc/uptime)
  echo "BENCH ff$i $(awk -v a=$a -v b=$b 'BEGIN{printf "%.2f", b-a}') size $(stat -c %s /tmp/t.png 2>/dev/null)"
  [ -s /tmp/t.png ] || { tail -5 /tmp/ff.log; }
  rm -f /tmp/t.png
done
echo BENCH-END
poweroff -f
