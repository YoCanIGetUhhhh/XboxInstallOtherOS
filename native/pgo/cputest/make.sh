#!/bin/bash
# Builds cputest.cpio.gz (needs a real x86-64 CPU with AVX2, FMA and SHA, gcc and root for the device node)
set -e
cd "$(dirname "$0")"
gcc -O2 -static -s -w -o cputest cputest.c
./cputest gen > /dev/null
for b in 64 32; do      # without the instructions whose last digits depend on the CPU
    gcc -O1 -m$b -static -s -o looptest$b looptest.c
    gcc -O1 -m$b -static -s -w -no-pie -fno-pie $([ $b = 64 ] && echo -mno-red-zone) -pthread -o flowtest$b flowtest.c; ./flowtest$b > /dev/null
    j="gcc -O1 -m$b -static -s -w -o jcctest$b jcctest.c"; $j -DWANT64=0 -DWANT32=0; w=$(./jcctest$b | sed -n 's/^loop //p')
    $j -DWANT64=$w -DWANT32=$w; ./jcctest$b > /dev/null
    gcc -O1 -m$b -static -s -w -o condtest$b condtest.c; ./condtest$b > /dev/null
    gcc -O1 -m$b -msse2 -static -s -w -DNOTRANS -o x87test$b x87test.c; ./x87test$b hgen x87-$b.ref 20000 2026
done
gcc -O2 -static -s -w -pthread -o stktest64 stktest.c; ./stktest64 > /dev/null
gcc -O2 -static -s -w -pthread -o spacetest64 spacetest.c; ./spacetest64 5 20 > /dev/null
gcc -O2 -static -s -w -o dirtest64 dirtest.c; dtotal=20000 ./dirtest64 gen > /dev/null
gcc -O2 -m32 -msse2 -static -s -w -o dirtest32 dirtest.c; dtotal=20000 ./dirtest32 gen > /dev/null
d=$(mktemp -d); mkdir -p $d/dev $d/proc; cp cputest $d/init; mv int.ref simd.ref x87-64.ref x87-32.ref x87test64 x87test32 looptest64 looptest32 flowtest64 flowtest32 jcctest64 jcctest32 condtest64 condtest32 stktest64 dirtest64 dirtest32 spacetest64 dir.ref dir32.ref $d/; mknod $d/dev/console c 5 1
(cd $d; find . | cpio -o -H newc --quiet) | gzip -9n > cputest.cpio.gz
rm -rf $d cputest; ls -l cputest.cpio.gz
