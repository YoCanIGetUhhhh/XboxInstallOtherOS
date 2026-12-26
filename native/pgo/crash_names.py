"""crash_names.py crash.txt syms.txt : names for the addresses in qemu.dll (syms.txt: nm -n)"""
import bisect, re, sys
S = []
for l in open(sys.argv[2], errors="replace"):
    f = l.split()
    if len(f) == 3: S.append((int(f[0], 16), f[2]))
S.sort(); A = [a for a, _ in S]; base = min(a for a, _ in S) & ~0xffffff if S else 0
for a, n in S:
    if n == "__ImageBase": base = a
for l in open(sys.argv[1], errors="replace"):
    m = re.search(r"qemu\.dll\+0x([0-9a-f]+)", l)
    if m and S:
        for b in (base, S[0][0] & ~0xffff):
            i = bisect.bisect_right(A, b + int(m[1], 16)) - 1
            if i >= 0 and b + int(m[1], 16) - A[i] < 1 << 20: l = l.rstrip() + "  %s+0x%x\n" % (S[i][1], b + int(m[1], 16) - A[i]); break
    sys.stdout.write(l)
