#!/bin/bash
# Smoke test of the finished qemu.dll on the build machine: boots the small test Linux with the same devices the
# Xbox app uses in "Auto" screen mode (where QEMU 11.2 crashed on the Xbox). Variant A has the app's XAudio2 sound; if A
# fails, B (no sound device) and C (sound card, silent backend) narrow it down, then A runs again under gdb, which shows
# the exact function of a crash. Usage (repository root, after pgo-tools exist): bash native/pgo/smoke.sh <engine label>
set -u
L=$1
R=$(cygpath -m "$PWD")
DLL="$R/qemu-src/build/qemu.dll"; BIOS="$R/qemu-src/pc-bios"
OUT="$R/smoke-$L.txt"; : > "$OUT"
cd pgo-tools
dd if=/dev/zero of=smoke.img bs=1M count=64 2>/dev/null
result=FAIL
# as the app's "CPU tuning" does
CPU=max,-erms,-fsrm,-fsrs,-fzrm,-fsrc,-la57,-pku
case "$L" in turbo*) CPU=max,-la57,-pku,-3dnow,-3dnowext;; esac
run() {   # $1 = variant, rest = sound arguments
    local v=$1; shift
    rm -f smoke-serial.txt smoke-out.txt gdb.txt
    echo "=== engine $L, variant $v ($*)" >> "$OUT"
    local t0=$(date +%s)
    # $DEBUGGER: empty for the test itself.  The Turbo engine's memory table uses access violations as a normal thing
    # (native/tcg/flat.py), where the debugger would stop, so the second try after a failure runs without the table.
    timeout 900 "${DEBUGGER[@]}" ./pgo_runner.exe "$DLL" "$R/pgo-tools/smoke-out.txt" qemu-system-x86_64 -L "$BIOS" -M pc,usb=off,hpet=off \
        -accel tcg,thread=multi,tb-size=512 -cpu $CPU -smp 3 -m 1536 -nodefaults -monitor none -serial file:smoke-serial.txt \
        -display none -device VGA,edid=on,xres=1280,yres=720 \
        -drive file=smoke.img,format=raw,if=none,id=hd0,cache=writeback -object iothread,id=io0 \
        -device virtio-blk-pci,drive=hd0,serial=VM1,iothread=io0 -netdev user,id=n0 -device virtio-net-pci,netdev=n0,romfile=,addr=0x10 \
        -device virtio-tablet-pci "$@" -kernel vmlinuz -initrd initrd.gz -append "console=ttyS0 rdinit=/init quiet panic=-1" -no-reboot \
        > gdb.txt 2>&1
    local secs=$(( $(date +%s) - t0 ))
    if grep -aq "BENCH-END" smoke-serial.txt 2>/dev/null; then
        echo "RESULT: PASS - Linux booted and ran its tests in ${secs}s" >> "$OUT"; result=PASS
        grep -a "^timers:\|^memory" smoke-out.txt 2>/dev/null >> "$OUT"
        grep -a "^BENCH " smoke-serial.txt | tr '\n' ' ' >> "$OUT"; echo >> "$OUT"
    else
        echo "RESULT: FAIL after ${secs}s" >> "$OUT"
        echo "--- QEMU's own messages:" >> "$OUT"; tail -n 25 smoke-out.txt >> "$OUT" 2>/dev/null
        echo "--- end of the test Linux's screen:" >> "$OUT"; tail -c 1500 smoke-serial.txt >> "$OUT" 2>/dev/null; echo >> "$OUT"
        echo "--- debugger (crash location):" >> "$OUT"; grep -a -v "^\[New Thread\|^\[Thread .* exited\|^warning: \(Could not\|Error\)" gdb.txt | tail -n 45 >> "$OUT"
    fi
    echo >> "$OUT"
}
DEBUGGER=()
run A-xaudio2 -audiodev xaudio2,id=snd0 -device intel-hda -device hda-output,audiodev=snd0
if [ "$result" = FAIL ]; then
    echo "::warning::Engine $L does not start Linux with the devices of the app"
    run B-no-sound
    run C-sound-card-silent -audiodev none,id=snd0 -device intel-hda -device hda-output,audiodev=snd0
    DEBUGGER=(env UWP_FLAT=0 gdb -q -batch -ex "set pagination off" -ex "set print thread-events off" -ex run -ex "bt 25" -ex "info registers rip" --args)
    run A-in-debugger -audiodev xaudio2,id=snd0 -device intel-hda -device hda-output,audiodev=snd0
fi
# Turbo has its own code generator changes: compare 60000 random programs with the results of a real CPU
case "$L" in turbo*)
    # "saved": with the code that the first start has written to a file, see native/tcg/store.c.inc
    rm -f codestore.bin
    # "no table": without the table of the memory's pages, see native/tcg/flat.py ("Fast memory access" in the app), and
    # without the exact timer, see native/patch_qemu_timer.py
    for run in 1 3 "3 fill" "3 saved" "3 saved" "3 no table"; do
        smp=${run%% *}; store=""; table=""; timer=""
        case "$run" in *fill|*saved) store="$R/pgo-tools/codestore.bin";; *table) table=0; timer=0;; esac
        rm -f cputest-serial.txt cputest-out.txt
        UWP_FLAT="$table" UWP_TIMER="$timer" UWP_TB_STORE="$store" timeout 600 ./pgo_runner.exe "$DLL" "$R/pgo-tools/cputest-out.txt" qemu-system-x86_64 -L "$BIOS" -M pc,usb=off,hpet=off \
            -accel tcg,thread=multi,tb-size=512 -cpu $CPU -smp $smp -m 1024 -nodefaults -display none -monitor none -serial file:cputest-serial.txt \
            -kernel vmlinuz -initrd "$R/native/pgo/cputest/cputest.cpio.gz" -append "console=ttyS0 quiet loglevel=3 panic=-1 $([ $smp = 1 ] || echo mitigations=off)" -no-reboot > /dev/null 2>&1
        r=$(grep -a "^CPUTEST" cputest-serial.txt 2>/dev/null | tr -d '\r')
        echo "=== CPU test with $run virtual CPU(s): ${r:-CPUTEST FAIL (no result)}" >> "$OUT"
        grep -a "^translations:\|^memory\|^timers:" cputest-out.txt 2>/dev/null >> "$OUT"
        [ -z "$table" ] && { grep -qa "^memory table: on" cputest-out.txt 2>/dev/null || echo "::warning::Engine $L does not use the memory table"; }
        grep -qa "^translations:.*damaged" cputest-out.txt 2>/dev/null && echo "::warning::Engine $L could not use all of its saved code"
        grep -a "TEST\|^speed   4096\|^speed  a sleep" cputest-serial.txt 2>/dev/null >> "$OUT"
        if [ "$r" != "CPUTEST PASS" ]; then
            echo "::warning::CPU test failed on engine $L with $run virtual CPU(s)"
            grep -a -A12 "^DIFF" cputest-serial.txt 2>/dev/null | head -n 60 >> "$OUT"
            tail -c 1200 cputest-serial.txt >> "$OUT" 2>/dev/null; tail -n 15 cputest-out.txt >> "$OUT" 2>/dev/null
        fi
    done;;
esac
cat "$OUT"
{ echo "### Smoke test: engine $L"; echo '```'; cat "$OUT"; echo '```'; } >> "$GITHUB_STEP_SUMMARY"
exit 0
