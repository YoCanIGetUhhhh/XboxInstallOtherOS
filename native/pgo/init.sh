#!/bin/sh
# Runs inside the small training/benchmark Linux. Each test prints "BENCH <name> <seconds>".
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev 2>/dev/null
mkdir -p /tmp && mount -t tmpfs tmp /tmp
exec > /dev/console 2>&1
up() { cut -d' ' -f1 /proc/uptime; }
run() {
    name=$1; shift
    s=$(up)
    sh -c "$*" > /dev/null 2>&1
    e=$(up)
    echo "BENCH $name $(awk -v a="$s" -v b="$e" 'BEGIN { printf "%.2f", b - a }')"
}
echo "BENCH boot $(up)"
run md5      'dd if=/dev/zero bs=1M count=200 | md5sum'
run md5x4    'for i in 1 2 3 4; do (dd if=/dev/zero bs=1M count=100 | md5sum) & done; wait'
run sha256   'dd if=/dev/zero bs=1M count=64 | sha256sum'
run gzip     'dd if=/dev/urandom bs=1M count=16 | gzip -c | gzip -dc | md5sum'
run sort     'seq 1 300000 | sort -r | md5sum'
run shell    'i=0; while [ $i -lt 150000 ]; do i=$((i+1)); done'
run spawn    'for i in $(seq 1 400); do /bin/true; done'
run tar      'tar -cf - /bin /lib /usr /etc | gzip -c | md5sum'
run awk      'seq 1 200000 | awk "{ s += \$1 * \$1 } END { print s }"'
# JavaScript in the same kind of engine a browser uses (only if it was packed into this Linux)
if [ -x /usr/bin/node ]; then
    run jsstart 'node -e 0'
    node /web.js 1
fi
echo "BENCH-END"
sync
poweroff -f
