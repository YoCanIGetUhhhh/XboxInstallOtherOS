"""Builds a gzip'd initramfs (newc cpio) straight from Alpine's minirootfs tarball plus our /init, without
   unpacking it on Windows (keeps symlinks and file modes exactly). Usage: make_initrd.py rootfs.tar.gz init.sh out.gz [more.tar ...]"""
import gzip, io, stat, sys, tarfile

src, init_path, out_path = sys.argv[1:4]
entries = []
ino = [1000]

def add(name, mode, data=b"", rdev=(0, 0)):
    ino[0] += 1
    entries.append((name.lstrip("./") or ".", mode, data, rdev, ino[0]))

for part in [src] + sys.argv[4:]:
  with tarfile.open(part, "r:*") as t:
    for m in t.getmembers():
        name = m.name
        if name in (".", "./"):
            continue
        if m.isdir():
            add(name, stat.S_IFDIR | (m.mode & 0o7777))
        elif m.issym():
            add(name, stat.S_IFLNK | 0o777, m.linkname.encode())
        elif m.isfile() or m.islnk():
            f = t.extractfile(m)
            add(name, stat.S_IFREG | (m.mode & 0o7777), f.read() if f else b"")
names = {e[0] for e in entries}
for d in ("dev", "proc", "sys", "tmp"):
    if d not in names:
        add(d, stat.S_IFDIR | 0o755)
add("dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1))
add("dev/null", stat.S_IFCHR | 0o666, rdev=(1, 3))
add("init", stat.S_IFREG | 0o755, open(init_path, "rb").read().replace(b"\r\n", b"\n"))

buf = io.BytesIO()
def pad(n):
    buf.write(b"\0" * ((4 - n % 4) % 4))
def entry(name, mode, data, rdev, inode):
    nb = name.encode() + b"\0"
    hdr = "070701" + "".join("%08X" % v for v in (inode, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(nb), 0))
    buf.write(hdr.encode()); buf.write(nb); pad(110 + len(nb))
    buf.write(data); pad(len(data))
for e in entries:
    entry(*e)
entry("TRAILER!!!", 0, b"", (0, 0), 0)
with gzip.open(out_path, "wb", compresslevel=6) as g:
    g.write(buf.getvalue())
print("initrd: %d entries, %d bytes uncompressed" % (len(entries), buf.tell()))
