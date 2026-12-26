"""Packs Node.js (JavaScript, the same kind of engine a browser uses) for the small training Linux.
Node comes from the npm registry (pinned version, checked), its C library from Debian packages (checked against the
package list). Everything is read inside Python, nothing is run here. Usage: make_node_tar.py web.js out.tar [mirror suite]"""
import base64, hashlib, io, lzma, sys, tarfile, urllib.request

web, out_path = sys.argv[1:3]
mirror = sys.argv[3] if len(sys.argv) > 3 else "http://deb.debian.org/debian"
suite = sys.argv[4] if len(sys.argv) > 4 else "stable"
NODE = "https://registry.npmjs.org/node-linux-x64/-/node-linux-x64-22.24.0.tgz"
NODE_SHA512 = "vZYPlB3Ivt4JXaj4/JyQy3FOgL8BrEwEoNMhjDA5NgzfkuuoYq3alI41jqdAMjOXbTp1Uc4mLtkU4YJFeVkKIw=="

def get(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception as e:
            err = e
    sys.exit("download failed: %s (%s)" % (url, err))

def deb_files(data):
    """The data.tar.* member of a .deb (an 'ar' archive)."""
    pos = 8
    while pos < len(data):
        name = data[pos:pos + 16].decode().strip().rstrip("/")
        size = int(data[pos + 48:pos + 58])
        body = data[pos + 60:pos + 60 + size]
        if name.startswith("data.tar"):
            if name.endswith(".zst"):
                import zstandard
                body = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(body)).read()
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        pos += 60 + size + (size & 1)
    sys.exit("no data.tar in package")

out = tarfile.open(out_path, "w")
def add(name, data, mode=0o755):
    t = tarfile.TarInfo(name); t.size = len(data); t.mode = mode
    out.addfile(t, io.BytesIO(data))
def adddir(name):
    t = tarfile.TarInfo(name); t.type = tarfile.DIRTYPE; t.mode = 0o755
    out.addfile(t)

for d in ("lib64", "glibc"):
    adddir(d)

tgz = get(NODE)
if base64.b64encode(hashlib.sha512(tgz).digest()).decode() != NODE_SHA512:
    sys.exit("the Node.js download does not match its checksum")
with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as t:
    add("glibc/node", t.extractfile("package/bin/node").read())

pk = {}
for block in lzma.decompress(get("%s/dists/%s/main/binary-amd64/Packages.xz" % (mirror, suite))).decode().split("\n\n"):
    f = dict(l.split(": ", 1) for l in block.split("\n") if ": " in l and not l.startswith(" "))
    if f.get("Package") in ("libc6", "libgcc-s1", "libstdc++6"):
        pk[f["Package"]] = f
want = {"libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0", "librt.so.1", "libgcc_s.so.1", "libstdc++.so.6"}
got = set()
for name, f in pk.items():
    deb = get("%s/%s" % (mirror, f["Filename"]))
    if hashlib.sha256(deb).hexdigest() != f["SHA256"]:
        sys.exit("checksum mismatch: " + name)
    t = deb_files(deb)
    for m in t.getmembers():
        base = m.name.rsplit("/", 1)[-1]
        if base in want and "/gconv/" not in m.name and (m.isfile() or m.issym()) and base not in got:
            add("glibc/" + base, t.extractfile(m).read()); got.add(base)
        if base == "ld-linux-x86-64.so.2" and m.isfile() and "ld" not in got:
            add("lib64/ld-linux-x86-64.so.2", t.extractfile(m).read()); got.add("ld")
missing = (want | {"ld"}) - got
if missing:
    sys.exit("missing from the packages: " + ", ".join(sorted(missing)))
add("usr/bin/node", b'#!/bin/sh\nexec /lib64/ld-linux-x86-64.so.2 --library-path /glibc /glibc/node "$@"\n')
add("web.js", open(web, "rb").read().replace(b"\r\n", b"\n"), 0o644)
out.close()
print("packed Node.js for the training Linux:", ", ".join(sorted(got)))
