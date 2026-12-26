#!/bin/bash
# Builds the video decoders for the engine as static libraries (run from the repository root in the MSYS2 UCRT64 shell):
#   FFmpeg (LGPL 2.1 or later): only the decoders for H.264, VP9 and JPEG;  dav1d (BSD): AV1
# "libs":  builds both into video-libs/ (skipped if they are there already, from the cache)
# "glue":  compiles uwp_vdec.c and uwp_av1.c (needs virgl-src for the structures of the guest) into video-libs/lib/libuwpvdec.a
# "link":  adds all of it to the link line of virglrenderer, after its installation
set -eo pipefail
FF=n7.1.1; DV=1.5.3
R=$PWD; OUT=$R/video-libs
# WINAPI_FAMILY_APP: only functions of Windows that an app of the Xbox may use
CF="-O3 -march=znver2 -mtune=znver2 -DWINAPI_FAMILY=WINAPI_FAMILY_APP"
case "$1" in
libs)
  if [ -e "$OUT/done-$FF-$DV" ]; then echo "video decoders: from the cache"; ls -l "$OUT/lib"; exit 0; fi
  rm -rf "$OUT" ffmpeg-src dav1d-src; mkdir -p "$OUT"
  git clone -q --depth 1 --branch $FF https://github.com/FFmpeg/FFmpeg.git ffmpeg-src
  git clone -q --depth 1 --branch $DV https://github.com/videolan/dav1d.git dav1d-src
  # Firefox gives up a decoder whose pictures come late: while Linux is busy, these threads go before the virtual CPUs.
  P='    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL);'
  sed -i "s|^    pthread_t \*h = (pthread_t\*)arg;|&\n$P|" ffmpeg-src/compat/w32pthreads.h
  sed -i "s|^    pthread_t \*const t = data;|&\n$P|" dav1d-src/src/win32/thread.c
  grep -q ABOVE_NORMAL ffmpeg-src/compat/w32pthreads.h && grep -q ABOVE_NORMAL dav1d-src/src/win32/thread.c
  cd ffmpeg-src
  ./configure --prefix="$OUT" --disable-everything --disable-programs --disable-doc --disable-avdevice --disable-avformat --disable-swscale \
    --disable-swresample --disable-avfilter --disable-postproc --disable-network --disable-autodetect --disable-debug --enable-static --disable-shared \
    --enable-w32threads --enable-decoder=h264,vp9,mjpeg --extra-cflags="$CF" || { tail -n 30 ffbuild/config.log; exit 1; }
  make -j4 install > make.log 2>&1 || { tail -n 40 make.log; exit 1; }
  cd ../dav1d-src
  CFLAGS="$CF" meson setup b --default-library=static -Denable_tools=false -Denable_tests=false -Dbuildtype=release --prefix="$OUT" --libdir=lib
  ninja -C b install
  mkdir -p "$OUT/dav1d-headers"
  find src include b -name "*.h" -exec cp --parents {} "$OUT/dav1d-headers" \;
  cd ..
  touch "$OUT/done-$FF-$DV"; ls -l "$OUT/lib";;
glue)
  D=$OUT/dav1d-headers; T=$OUT/obj; mkdir -p "$T"
  gcc $CF -Wall -I"$OUT/include" -c -o "$T/uwp_vdec.o" native/video/uwp_vdec.c
  gcc $CF -Wall -I"$D/b" -I"$D" -I"$D/include" -I"$D/b/include" -I"$D/include/dav1d" -Ivirgl-src/src -Inative/video -c -o "$T/uwp_av1.o" native/video/uwp_av1.c
  rm -f "$OUT/lib/libuwpvdec.a"; ar rcs "$OUT/lib/libuwpvdec.a" "$T/uwp_vdec.o" "$T/uwp_av1.o"; ls -l "$OUT/lib/libuwpvdec.a";;
link)
  P=$MSYSTEM_PREFIX/lib/pkgconfig/virglrenderer.pc
  sed -i "s|^Libs:.*|& -L$(cygpath -m "$OUT")/lib -luwpvdec -lavcodec -lavutil -ldav1d|" "$P"
  cat "$P";;
esac
