#!/bin/bash
# Speed comparison on the build machine: the same small Linux and CPU tests on the normal and the PGO engine,
# alternating (normal, PGO, normal, PGO, ...) so a busy moment on the machine hits both alike.
set -u
R=$(cygpath -m "$(pwd)")   # Windows-style path (D:/...): QEMU and the runner are Windows programs
OUT="$R/bench-results.txt"
: > "$OUT"
ENGINES=""
for e in normal pgo turbo; do [ -f "$R/$e/qemu.dll" ] && ENGINES="$ENGINES $e"; done
# "turbo2": Turbo again, with the translated code that the last start has saved (the app's "Faster starts")
case "$ENGINES" in *turbo*) ENGINES="$ENGINES turbo2";; esac
echo "engines to compare:$ENGINES"
run_one() {   # $1 = engine, $2 = round
    local dir=$1 store=""
    [ "$1" = turbo2 ] && dir=turbo && store="$R/codestore"
    local dll="$R/$dir/qemu.dll" ser="$R/serial-$1-$2.txt" BIOS="$R/$dir/pc-bios"
    [ -d "$BIOS" ] || BIOS="$R/normal/pc-bios"
    # as the app's "CPU tuning" does
    local cpu=max,-erms,-fsrm,-fsrs,-fzrm,-fsrc,-la57,-pku
    [ "$dir" = turbo ] && cpu=max,-la57,-pku,-3dnow,-3dnowext
    rm -f "$ser"
    ( cd tools && UWP_TB_STORE="${store:+$store-tests.bin}" ./pgo_runner.exe "$dll" "$R/out-$1-$2.txt" qemu-system-x86_64 -L "$BIOS" -M pc,usb=off,hpet=off \
        -accel tcg,thread=multi,tb-size=512 -cpu $cpu -smp 4 -m 1536 -nodefaults -display none -monitor none \
        -serial "file:$ser" -kernel vmlinuz -initrd initrd.gz -append "console=ttyS0 rdinit=/init quiet panic=-1" -no-reboot ) > "$R/runner-$1-$2.txt" 2>&1
    grep -a "^BENCH [a-z0-9]* [0-9.]*" "$ser" | sed "s/^BENCH /$1 $2 /" >> "$OUT" || echo "$1 $2 FAILED" >> "$OUT"
    tail -n 1 "$R/runner-$1-$2.txt"
    # real Firefox: first start and two more
    if [ -f tools/ff.cpio ]; then
        local fser="$R/serial-ff-$1-$2.txt"; rm -f "$fser"
        ( cd tools && UWP_TB_STORE="${store:+$store-firefox.bin}" timeout 900 ./pgo_runner.exe "$dll" "$R/out-ff-$1-$2.txt" qemu-system-x86_64 -L "$BIOS" -M pc,usb=off,hpet=off \
            -accel tcg,thread=multi,tb-size=512 -cpu $cpu -smp 4 -m 2560 -nodefaults -display none -monitor none \
            -serial "file:$fser" -kernel vmlinuz-ff -initrd small.cpio -drive file=ff.cpio,format=raw,if=virtio,readonly=on \
            -append "console=ttyS0 rdinit=/init rootfstype=ramfs quiet panic=-1 ffruns=3" -no-reboot ) > "$R/runner-ff-$1-$2.txt" 2>&1
        grep -a "^BENCH ff[0-9]* [0-9.]*" "$fser" | sed "s/^BENCH ff\([0-9]*\) \([0-9.]*\).*/$1 $2 firefox\1 \2/" >> "$OUT" || echo "$1 $2 FIREFOX FAILED" >> "$OUT"
    fi
}
# the first start fills the files: its times do not count
case "$ENGINES" in *turbo2*) run_one turbo2 0; sed -i '/^turbo2 0 /d' "$OUT";; esac
for round in 1 2 3; do
    for e in $ENGINES; do run_one $e $round; done
done
grep -a "^translations:" out-turbo2-*.txt out-ff-turbo2-*.txt; ls -l codestore*.bin
python - "$OUT" <<'PYEOF' | tee -a "$GITHUB_STEP_SUMMARY" "$OUT.summary"
import sys, collections, statistics
d = collections.defaultdict(lambda: collections.defaultdict(list))
order = []
for line in open(sys.argv[1]):
    p = line.split()
    if len(p) == 4 and p[3].replace('.', '', 1).isdigit():
        d[p[2]][p[0]].append(float(p[3]))
        if p[0] not in order: order.append(p[0])
names = {"normal": "10.0 normal", "pgo": "10.0 PGO", "turbo": "10.0 Turbo", "turbo2": "10.0 Turbo, from the 2nd start"}
print("## Speed comparison on the build machine (seconds, lower is better; median of 3 runs)\n")
print("| test | " + " | ".join(names.get(e, e) for e in order) + " |")
print("|---" * (len(order) + 1) + "|")
tot = collections.defaultdict(float)
for t in d:
    row = []
    for e in order:
        if d[t][e]:
            m = statistics.median(d[t][e]); row.append("%.2f" % m)
            if t != "boot": tot[e] += m
        else:
            row.append("-")
    print("| %s | %s |" % (t, " | ".join(row)))
base = tot.get("normal") or 0
print("| **all tests** | " + " | ".join("**%.2f**%s" % (tot[e], (" (%+.1f%%)" % ((tot[e] - base) / base * 100)) if base and e != "normal" else "") for e in order) + " |")
PYEOF
cat "$OUT.summary" >> "$OUT"
