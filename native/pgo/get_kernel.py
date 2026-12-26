"""Gets a Linux kernel with a built-in virtio disk driver (Ubuntu 24.04's generic kernel): get_kernel.py out mirror suite
Needs the zstd program (part of the MSYS2 tools)."""
import hashlib, io, lzma, re, subprocess, sys, tarfile, urllib.request
out, mirror, suite = sys.argv[1:4]
def get(u):
    for n in range(4):
        try:
            with urllib.request.urlopen(u, timeout=180) as r:
                return r.read()
        except Exception as e:
            err = e
    sys.exit("download failed: %s (%s)" % (u, err))
idx = {}
for comp in ("main",):
    for b in lzma.decompress(get("%s/dists/%s/%s/binary-amd64/Packages.xz" % (mirror, suite, comp))).decode().split("\n\n"):
        f = dict(l.split(": ", 1) for l in b.split("\n") if ": " in l and l[0] != " ")
        if re.fullmatch(r"linux-image-unsigned-6\.8\.0-\d+-generic", f.get("Package", "")):
            idx[int(re.search(r"6\.8\.0-(\d+)", f["Package"])[1])] = f
f = idx[max(idx)]; deb = get("%s/%s" % (mirror, f["Filename"]))
if hashlib.sha256(deb).hexdigest() != f["SHA256"]:
    sys.exit("checksum mismatch")
pos = 8
while pos < len(deb):
    name = deb[pos:pos + 16].decode().strip().rstrip("/"); size = int(deb[pos + 48:pos + 58])
    if name.startswith("data.tar"):
        body = deb[pos + 60:pos + 60 + size]
        if name.endswith(".zst"):
            body = subprocess.run(["zstd", "-dc"], input=body, stdout=subprocess.PIPE, check=True).stdout
        t = tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        for m in t:
            if "/boot/vmlinuz" in "/" + m.name.lstrip("./"):
                open(out, "wb").write(t.extractfile(m).read()); print(f["Package"], f["Version"], m.name); sys.exit(0)
    pos += 60 + size + (size & 1)
sys.exit("no kernel in " + f["Filename"])
