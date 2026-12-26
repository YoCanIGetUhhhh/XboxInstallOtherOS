"""Disk files on Windows, applied to qemu-src after patch_qemu_extras.py (all engines).

- Space that Linux gives back (fstrim, deleted files, mkfs) is free on the Xbox again.  The disk files are sparse, and
  FSCTL_SET_ZERO_DATA takes a part out of such a file.  A disk from an old version, which has its full size, becomes sparse
  when it is opened.  Needs discard=unmap on the drive.
- "Write zeros" (mkfs and ext4 do that for a few hundred MB) goes the same way, so it takes no space either.
- When the storage of the app is full, the virtual machine pauses (that is what QEMU does with ENOSPC) and can go on when
  there is space again.  Before, Linux got a write error and made its disk read-only.  Windows takes writes to a sparse
  file into its cache even if there is no space for them and loses them later, so the free space is counted here: the last
  64 MB are never used.
"""

def patch(path, old, new, what):
    s = open(path).read()
    if s.count(old) != 1:
        raise SystemExit("patch_qemu_disk: could not find %s in %s (found %d)" % (what, path, s.count(old)))
    open(path, "w").write(s.replace(old, new, 1))
    print("patch_qemu_disk: %s OK" % what)

p = "qemu-src/block/file-win32.c"
patch(p, """    case QEMU_AIO_WRITE:
        count = handle_aiocb_rw(aiocb);
        if (count == aiocb->aio_nbytes) {
            ret = 0;
        } else {
            ret = -EINVAL;
        }
        break;
""", """    case QEMU_AIO_WRITE:
        if (!raw_room(aiocb->bs, aiocb->aio_offset, aiocb->aio_nbytes)) {
            ret = -ENOSPC;
            break;
        }
        count = handle_aiocb_rw(aiocb);
        raw_wrote(aiocb->bs, aiocb->aio_offset, aiocb->aio_nbytes);
        if (count == aiocb->aio_nbytes) {
            ret = 0;
        } else {
            DWORD e = GetLastError();

            ret = e == ERROR_DISK_FULL || e == ERROR_HANDLE_DISK_FULL ? -ENOSPC : -EIO;
        }
        break;
""", "a full storage")
patch(p, """    case QEMU_AIO_FLUSH:
        if (!FlushFileBuffers(aiocb->hfile)) {
            return -EIO;
        }
        break;
""", """    case QEMU_AIO_FLUSH:
        if (!FlushFileBuffers(aiocb->hfile)) {
            DWORD e = GetLastError();

            ret = e == ERROR_DISK_FULL || e == ERROR_HANDLE_DISK_FULL ? -ENOSPC : -EIO;
        } else {
            raw_flushed(aiocb->bs);
        }
        break;
""", "flush")
patch(p, """static int aio_worker(void *arg)
{
    RawWin32AIOData *aiocb = arg;
""", """#define RAW_ROOM_KEEP (64 * MiB)

/* A sparse file grows in pieces of 64 KB. */
static int64_t raw_cost(int64_t offset, int64_t bytes)
{
    return QEMU_ALIGN_UP(offset + bytes, 64 * KiB) - QEMU_ALIGN_DOWN(offset, 64 * KiB);
}

/*
 * UWP: is there room for this write?  Writes to a sparse file are accepted by the cache of Windows even if the storage is
 * full.  s->room is what may be written before somebody looks at the free space again, s->writing what other threads are
 * writing at the moment.
 */
static bool raw_room(BlockDriverState *bs, int64_t offset, int64_t bytes)
{
    BDRVRawState *s = bs->opaque;
    bool ok = true;
    int64_t others;

    if (!s->sparse) {
        return true;
    }
    bytes = raw_cost(offset, bytes);
    others = qatomic_fetch_add(&s->writing, bytes);
    if (qatomic_fetch_sub(&s->room, bytes) >= bytes) {
        return true;
    }
    qemu_mutex_lock(&s->room_lock);
    if (qatomic_read(&s->room) < bytes) {
        ULARGE_INTEGER avail;
        int64_t left = INT64_MAX;

        for (int i = 0; i < 2; i++) {
            if (!GetDiskFreeSpaceExW(s->dir, &avail, NULL, NULL)) {
                left = INT64_MAX;
                break;
            }
            /* what is in the cache of Windows or on its way has no place yet */
            left = MIN(avail.QuadPart, INT64_MAX) - (i ? 0 : s->unflushed) - others;
            if (left > 1 * GiB) {
                break;
            }
            if (!i) {
                FlushFileBuffers(s->hfile);
                s->unflushed = 0;
            }
        }
        if (left < RAW_ROOM_KEEP + bytes) {
            ok = false;
        } else {
            int64_t give = MIN(MAX(left - RAW_ROOM_KEEP, 16 * MiB), 256 * MiB) + bytes;

            s->unflushed += give;
            qatomic_set(&s->room, give - bytes);
        }
    }
    qemu_mutex_unlock(&s->room_lock);
    if (!ok) {
        qatomic_sub(&s->writing, bytes);
    }
    return ok;
}

static void raw_wrote(BlockDriverState *bs, int64_t offset, int64_t bytes)
{
    BDRVRawState *s = bs->opaque;

    if (s->sparse) {
        qatomic_sub(&s->writing, raw_cost(offset, bytes));
    }
}

static void raw_flushed(BlockDriverState *bs)
{
    BDRVRawState *s = bs->opaque;

    if (s->sparse) {
        qemu_mutex_lock(&s->room_lock);
        s->unflushed = MAX(qatomic_read(&s->room), 0);
        qemu_mutex_unlock(&s->room_lock);
    }
}

static int aio_worker(void *arg)
{
    RawWin32AIOData *aiocb = arg;
""", "counting the free space")
patch(p, """BlockDriver bdrv_file = {
""", """/* UWP: takes a part out of a sparse file, see native/patch_qemu_disk.py */
typedef struct RawWin32Zero {
    HANDLE hfile;
    int64_t offset, bytes;
} RawWin32Zero;

static int raw_zero_worker(void *opaque)
{
    RawWin32Zero *z = opaque;
    FILE_ZERO_DATA_INFORMATION info;
    DWORD n = 0;

    info.FileOffset.QuadPart = z->offset;
    info.BeyondFinalZero.QuadPart = z->offset + z->bytes;
    if (DeviceIoControl(z->hfile, FSCTL_SET_ZERO_DATA, &info, sizeof(info), NULL, 0, &n, NULL)) {
        return 0;
    }
    switch (GetLastError()) {
    case ERROR_DISK_FULL:
    case ERROR_HANDLE_DISK_FULL:
        return -ENOSPC;
    default:
        return -ENOTSUP;
    }
}

static int coroutine_fn raw_co_zero(BlockDriverState *bs, int64_t offset, int64_t bytes)
{
    BDRVRawState *s = bs->opaque;
    RawWin32Zero z = { .hfile = s->hfile, .offset = offset, .bytes = bytes };

    return s->sparse ? thread_pool_submit_co(raw_zero_worker, &z) : -ENOTSUP;
}

static int coroutine_fn raw_co_pdiscard(BlockDriverState *bs, int64_t offset, int64_t bytes)
{
    return raw_co_zero(bs, offset, bytes);
}

static int coroutine_fn raw_co_pwrite_zeroes(BlockDriverState *bs, int64_t offset, int64_t bytes,
                                             BdrvRequestFlags flags)
{
    return raw_co_zero(bs, offset, bytes);
}

BlockDriver bdrv_file = {
""", "functions")
patch(p, """    .bdrv_aio_flush     = raw_aio_flush,

    .bdrv_co_truncate   = raw_co_truncate,
    .bdrv_co_getlength  = raw_co_getlength,
    .bdrv_co_get_allocated_file_size
                        = raw_co_get_allocated_file_size,

    .create_opts        = &raw_create_opts,
""", """    .bdrv_aio_flush     = raw_aio_flush,
    .bdrv_co_pdiscard   = raw_co_pdiscard,
    .bdrv_co_pwrite_zeroes = raw_co_pwrite_zeroes,

    .bdrv_co_truncate   = raw_co_truncate,
    .bdrv_co_getlength  = raw_co_getlength,
    .bdrv_co_get_allocated_file_size
                        = raw_co_get_allocated_file_size,

    .create_opts        = &raw_create_opts,
""", "table")
patch(p, """    QEMUWin32AIOState *aio;
} BDRVRawState;
""", """    QEMUWin32AIOState *aio;
    /* UWP: see raw_room() */
    bool sparse;
    QemuMutex room_lock;
    int64_t room, writing, unflushed;
    wchar_t *dir;
} BDRVRawState;
""", "field")
patch(p, """    if (use_aio) {
        s->aio = win32_aio_init();
        if (s->aio == NULL) {
            CloseHandle(s->hfile);
            error_setg(errp, "Could not initialize AIO");
""", """    if (!use_aio && (flags & BDRV_O_RDWR) && (flags & BDRV_O_UNMAP)) {
        DWORD n = 0;

        s->sparse = DeviceIoControl(s->hfile, FSCTL_SET_SPARSE, NULL, 0, NULL, 0, &n, NULL);
        if (s->sparse) {
            g_autofree char *dir = g_path_get_dirname(filename);

            bs->supported_zero_flags = BDRV_REQ_MAY_UNMAP | BDRV_REQ_NO_FALLBACK;
            s->dir = g_utf8_to_utf16(dir, -1, NULL, NULL, NULL);
            qemu_mutex_init(&s->room_lock);
        }
        info_report("disk file %s: space that Linux frees goes back to the Xbox: %s", filename,
                    s->sparse ? "yes" : "no");
    }

    if (use_aio) {
        s->aio = win32_aio_init();
        if (s->aio == NULL) {
            CloseHandle(s->hfile);
            error_setg(errp, "Could not initialize AIO");
""", "sparse")
patch(p, """    CloseHandle(s->hfile);
    if (bs->open_flags & BDRV_O_TEMPORARY) {
        unlink(bs->filename);
    }
""", """    CloseHandle(s->hfile);
    if (s->sparse) {
        qemu_mutex_destroy(&s->room_lock);
        g_free(s->dir);
    }
    if (bs->open_flags & BDRV_O_TEMPORARY) {
        unlink(bs->filename);
    }
""", "close")
patch(p, """#include "qemu/iov.h"
#include "qobject/qdict.h"
""", """#include "qemu/iov.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "qobject/qdict.h"
""", "header")
