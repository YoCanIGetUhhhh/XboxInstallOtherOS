"""Builds an (uncompressed) boot image with a real program, e.g. Firefox, from Debian/Ubuntu packages.
Packages are read in memory and written into the image; nothing is unpacked or run on the build machine.
Usage: make_deb_initrd.py out.cpio init.sh mirror suites components pkg1,pkg2,... [file=path-in-image ...]"""
import gzip, hashlib, io, lzma, os, re, stat, sys, tarfile, urllib.request

out_path, init_path, mirror, suites, comps, pkgs = sys.argv[1:7]
extra = [a.split("=", 1) for a in sys.argv[7:]]
CACHE = os.environ.get("DEB_CACHE", "deb-cache"); os.makedirs(CACHE, exist_ok=True)
SKIP = {"debconf", "dpkg", "perl-base", "perl", "systemd", "udev", "adwaita-icon-theme", "humanity-icon-theme", "ubuntu-mono",
        "hicolor-icon-theme", "librsvg2-common", "libgtk-3-bin", "at-spi2-core", "ucf", "init-system-helpers", "dconf-gsettings-backend",
        "gsettings-desktop-schemas", "sensible-utils", "lsb-release", "python3", "gtk-update-icon-cache", "debianutils", "passwd",
        "adduser", "libicu66", "coreutils", "procps", "xul-ext-ubufox", "systemd-sysv", "libpam-systemd"} - set(pkgs.split(","))

def get(url, sha=None):
    p = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest())
    if not os.path.exists(p):
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=180) as r:
                    data = r.read()
                break
            except Exception as e:
                err = e
        else:
            sys.exit("download failed: %s (%s)" % (url, err))
        open(p, "wb").write(data)
    data = open(p, "rb").read()
    if sha and hashlib.sha256(data).hexdigest() != sha:
        os.remove(p); sys.exit("checksum mismatch: " + url)
    return data

index, provides = {}, {}
for suite in suites.split(","):
    for comp in comps.split(","):
        raw = lzma.decompress(get("%s/dists/%s/%s/binary-amd64/Packages.xz" % (mirror, suite, comp))).decode()
        for block in raw.split("\n\n"):
            f = dict(l.split(": ", 1) for l in block.split("\n") if ": " in l and l[0] != " ")
            if "Package" in f:
                index[f["Package"]] = f           # later suites (updates) win
                for v in re.findall(r"[a-z0-9.+-]+(?= |,|$|\()", f.get("Provides", "")):
                    provides.setdefault(v, f["Package"])
want, todo = [], pkgs.split(",")
while todo:
    p = todo.pop(0)
    p = p if p in index else provides.get(p)
    if not p or p in want or p in SKIP:
        continue
    want.append(p)
    for dep in (index[p].get("Pre-Depends", "") + "," + index[p].get("Depends", "")).split(","):
        alts = [re.sub(r"[\s(:].*", "", a.strip()) for a in dep.split("|") if a.strip()]
        if alts and not any(a in want for a in alts):
            todo.append(alts[0])
print(len(want), "packages:", " ".join(want))

entries = {}
def put(name, mode, data=b"", rdev=(0, 0)):
    entries[name] = (mode, data, rdev)
for d in ("usr", "usr/bin", "usr/sbin", "usr/lib", "usr/lib64", "dev", "proc", "sys", "tmp", "etc", "root", "run", "var"):
    put(d, stat.S_IFDIR | 0o755)
for l in ("bin", "sbin", "lib", "lib64"):
    put(l, stat.S_IFLNK | 0o777, ("usr/" + l).encode())
def fix(n):
    n = re.sub(r"^(\./)+|^/+", "", n).rstrip("/")
    return "usr/" + n if re.match(r"(bin|sbin|lib|lib64)(/|$)", n) else n

def data_tar(deb):
    pos = 8
    while pos < len(deb):
        name = deb[pos:pos + 16].decode().strip().rstrip("/"); size = int(deb[pos + 48:pos + 58])
        body = deb[pos + 60:pos + 60 + size]
        if name.startswith("data.tar"):
            if name.endswith(".zst"):
                import zstandard
                body = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(body)).read()
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        pos += 60 + size + (size & 1)

for p in want:
    t = data_tar(get("%s/%s" % (mirror, index[p]["Filename"]), index[p]["SHA256"]))
    for m in t.getmembers():
        n = fix(m.name)
        if not n or n == "." or re.match(r"usr/share/(doc|man|locale|lintian|info|bug|icons)(/|$)", n):
            continue
        if m.isdir():
            if n not in entries:
                put(n, stat.S_IFDIR | 0o755)
        elif m.issym():
            put(n, stat.S_IFLNK | 0o777, m.linkname.encode())
        elif m.islnk():
            put(n, *entries[fix(m.linkname)][:2])
        elif m.isfile():
            put(n, stat.S_IFREG | (m.mode & 0o755), t.extractfile(m).read())
for src, dst in extra:
    put(dst, stat.S_IFREG | 0o755, open(src, "rb").read())
put("init", stat.S_IFREG | 0o755, open(init_path, "rb").read().replace(b"\r\n", b"\n"))
put("dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1)); put("dev/null", stat.S_IFCHR | 0o666, rdev=(1, 3))

with open(out_path, "wb") as o:
    pos = 0
    def w(b):
        global pos
        o.write(b); pos += len(b)
    ino = 1000
    def entry(name, mode, data, rdev):
        global ino
        ino += 1; nb = name.encode() + b"\0"
        w(("070701" + "".join("%08X" % v for v in (ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(nb), 0))).encode())
        w(nb); w(b"\0" * (-pos % 4)); w(data); w(b"\0" * (-pos % 4))
    def parents(n):
        while "/" in n:
            n = n.rsplit("/", 1)[0]
            yield n
    for n in list(entries):
        for q in parents(n):
            if q not in entries:
                put(q, stat.S_IFDIR | 0o755)
    for n in sorted(entries, key=lambda n: (n.count("/"), n)):
        entry(n, *entries[n])
    entry("TRAILER!!!", 0, b"", (0, 0))
print("image: %d entries, %.0f MB" % (len(entries), pos / 1e6))
