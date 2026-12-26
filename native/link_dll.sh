#!/bin/bash
# Turns the compiled QEMU into qemu.dll (run from the repository root, after "Build QEMU").
# FLAVOR = label shown in the app's log (normal / pgo). EXTRA_LINK = extra linker flags (the PGO training build).
set -e
cd qemu-src/build
gcc -O2 -c -o uwp_entry.o ../../native/uwp_entry.c
gcc -O2 -c -o uwp_shim.o ../../native/uwp_shim.c
gcc -O2 -DUWP_FLAVOR="\"${FLAVOR:-normal}\"" -c -o uwp_jit.o ../../native/uwp_jit.c
gcc -O2 -c -o uwp_d3d.o ../../native/uwp_d3d.c
gcc -O2 -c -o uwp_audio.o ../../native/uwp_audio.c
python ../../native/compile_like_qemu.py ../../native/uwp_display.c uwp_display.o
# QEMU's own build left the egl-headless display out (no object file for it), so compile it here the same way.
python ../../native/compile_like_qemu.py ../ui/egl-headless.c egl_headless.o || echo "NOTE: egl-headless.c did not compile"
ls -l egl_headless.o || true
rm -f qemu-system-x86_64.exe
ninja -d keeprsp qemu-system-x86_64.exe || echo "NOTE: exe link failed again (expected); continuing with the DLL link"
ls -l qemu-system-x86_64.exe.rsp
echo "Start of the response file:"; head -c 1500 qemu-system-x86_64.exe.rsp; echo
python - <<'PYEOF'
import re, os
s = open("qemu-system-x86_64.exe.rsp").read()
s2, n = re.subn(r'(?:"-o"|-o)\s+"?qemu-system-x86_64\.exe"?', '-shared -o qemu.dll uwp_entry.o uwp_shim.o uwp_jit.o uwp_display.o uwp_d3d.o uwp_audio.o', s)
print("replacements:", n)
if n != 1:
    raise SystemExit("could not find the -o option in the response file")
# libintl (linked in statically) needs iconv, and the configure step did not add it.
import subprocess
wa = subprocess.check_output(["cygpath", "-m", os.environ["WINDOWSAPP_LIB"]]).decode().strip()
# WindowsApp.lib goes last, so it only supplies what nothing else does (VirtualAllocFromApp and friends).
s2 = s2.rstrip() + ("\n" + os.environ["EXTRA_LINK"] if os.environ.get("EXTRA_LINK") else "") + "\n-Wl,--wrap=exit\n-Wl,-Bstatic\n-liconv\n-Wl,-Bdynamic\n\"" + wa + "\"\n"
# QEMU's build did not compile the egl-headless display; we compiled it ourselves (egl_headless.o).
extra = ["egl_headless.o"] if os.path.exists("egl_headless.o") else []
allnames = []
for root, dirs, files in os.walk("."):
    for f in files:
        if ("egl" in f or "virtio-gpu" in f or "virtio-vga" in f) and f.endswith((".obj", ".o")):
            allnames.append(f)
print("extra objects for the link:", extra)
open("forced-objects.txt", "w").write(" ".join(extra) + "\n\nall candidates: " + " ".join(sorted(allnames)) + "\n")
open("qemu-dll-plain.rsp", "w").write(s2)
s2 = "\n".join('"%s"' % x for x in extra) + "\n" + s2
open("qemu-dll.rsp", "w").write(s2)
PYEOF
set +e
# Link winpthreads into qemu.dll instead of shipping libwinpthread-1.dll (the newer one imports a function an
# Xbox app may not use). Without the import libraries the linker takes the static libwinpthread.a / libpthread.a.
rm -f "$MSYSTEM_PREFIX/lib/libwinpthread.dll.a" "$MSYSTEM_PREFIX/lib/libpthread.dll.a"
cc -m64 @qemu-dll.rsp > dll-link.log 2>&1
rc=$?
set -e
if [ $rc -ne 0 ]; then
  echo "FORCED-OBJECT LINK FAILED (code $rc); linking again without the forced objects"
  echo "FORCED-OBJECT LINK FAILED (code $rc), fell back to a plain link" > forced-link-status.txt
  cc -m64 @qemu-dll-plain.rsp
else
  echo "forced-object link OK" > forced-link-status.txt
fi
ls -l qemu.dll
