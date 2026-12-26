using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using Windows.Storage;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;

namespace XboxVmHost
{
    // Settings > Storage test. The app's own files are in LocalState, an area of about 30 GB. "Manage Dev Storage" enlarges
    // another drive (D:\DevelopmentFiles). Can the app keep the disks of machines there?  Files are opened with the same
    // functions of Windows as in the engine.  Everything the test makes is removed again.
    public sealed partial class MainPage : Page
    {
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "CreateFileW", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr StOpen(string path, uint access, uint share, IntPtr sec, uint how, uint flags, IntPtr template);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "CreateDirectoryW", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool StMakeDir(string path, IntPtr sec);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "RemoveDirectoryW", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool StRemoveDir(string path);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "DeleteFileW", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool StDelete(string path);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "WriteFile", SetLastError = true)]
        private static extern bool StWrite(IntPtr file, IntPtr data, uint size, out uint done, IntPtr overlapped);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "ReadFile", SetLastError = true)]
        private static extern bool StRead(IntPtr file, IntPtr data, uint size, out uint done, IntPtr overlapped);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "SetFilePointerEx", SetLastError = true)]
        private static extern bool StSeek(IntPtr file, long pos, IntPtr now, uint from);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "SetEndOfFile", SetLastError = true)]
        private static extern bool StSetEnd(IntPtr file);
        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "FlushFileBuffers", SetLastError = true)]
        private static extern bool StFlush(IntPtr file);
        [DllImport("api-ms-win-core-io-l1-1-1.dll", EntryPoint = "DeviceIoControl", SetLastError = true)]
        private static extern bool StControl(IntPtr file, uint code, IntPtr a, uint na, IntPtr b, uint nb, out uint done, IntPtr overlapped);

        private bool _storageTestBusy;
        private const double StGb = 1024.0 * 1024.0 * 1024.0;

        private async void StorageTestButton_Click(object sender, RoutedEventArgs e)
        {
            if (_storageTestBusy) return;
            _storageTestBusy = true;
            StorageTestButton.IsEnabled = false;
            string result;
            try { result = await Task.Run(() => RunStorageTest()); }
            catch (Exception ex) { result = "Storage test could not run: " + ex.GetType().Name + " - " + ex.Message; }
            SLog(result);
            StorageTestButton.IsEnabled = true;
            _storageTestBusy = false;
        }

        private static string StFree(string dir)
        {
            ulong a, t, f;
            if (!GetDiskFreeSpaceEx(dir, out a, out t, out f)) return "size not known (error " + Marshal.GetLastWin32Error() + ")";
            return (a / StGb).ToString("0.0") + " of " + (t / StGb).ToString("0.0") + " GB free";
        }

        private string RunStorageTest()
        {
            MemTestStep("=== STORAGE TEST (" + DateTime.Now.ToString("HH:mm:ss") + ", app " + AppVersionText() + ") ===");
            foreach (char c in "CDEFGHQSTUVXYZ")
            {
                ulong a, t, f;
                if (GetDiskFreeSpaceEx(c + ":\\", out a, out t, out f)) MemTestStep("Drive " + c + ": " + (a / StGb).ToString("0.0") + " of " + (t / StGb).ToString("0.0") + " GB free");
            }
            string own = ApplicationData.Current.LocalFolder.Path;
            string r1 = StTry("App area (LocalState)", own + "\\storagetest", null);
            string r2 = StTry("Dev storage (D:)", "D:\\DevelopmentFiles\\InstallOtherOS", "D:\\DevelopmentFiles");
            return "Storage test finished. App area: " + r1 + ". Dev storage: " + r2 + ". Press Export log and send the log.";
        }

        // One place: make a folder, a file, a big sparse file like the disk of a machine, and measure the speed.
        private string StTry(string name, string dir, string parent)
        {
            const long MB = 1024L * 1024L;
            const uint RW = 0xC0000000, Normal = 0x80, NoCache = 0x20000000;
            string file = dir + "\\test.img";
            IntPtr h = new IntPtr(-1), raw = IntPtr.Zero;
            bool made = false;
            Func<string, string> fail = s => { int err = Marshal.GetLastWin32Error(); string m = "NO - " + s + ", error " + err; MemTestStep(name + ": " + m); return m; };
            try
            {
                MemTestStep(name + ": " + StFree(parent ?? ApplicationData.Current.LocalFolder.Path));
                made = StMakeDir(dir, IntPtr.Zero);
                if (!made && Marshal.GetLastWin32Error() != 183) return fail("the folder cannot be made");
                h = StOpen(file, RW, 1, IntPtr.Zero, 2, Normal | NoCache, IntPtr.Zero);
                if (h == new IntPtr(-1)) return fail("no file can be made");

                uint n;
                bool sparse = StControl(h, 0x000900C4 /* FSCTL_SET_SPARSE */, IntPtr.Zero, 0, IntPtr.Zero, 0, out n, IntPtr.Zero);
                if (!sparse) MemTestStep(name + ": files that grow are not possible, error " + Marshal.GetLastWin32Error());
                raw = Marshal.AllocHGlobal((int)(2 * MB));
                IntPtr buf = new IntPtr((raw.ToInt64() + 4095) & ~4095L);
                for (int i = 0; i < MB / 8; i++) Marshal.WriteInt64(buf, i * 8, (i + 1) * 0x1234567890ABCDL);

                // 512 MB in pieces of 1 MB
                var w = Stopwatch.StartNew();
                for (int i = 0; i < 512; i++) if (!StWrite(h, buf, (uint)MB, out n, IntPtr.Zero) || n != MB) return fail("writing stopped at " + i + " MB");
                StFlush(h);
                double write = 512 / w.Elapsed.TotalSeconds;
                StSeek(h, 0, IntPtr.Zero, 0);
                w.Restart();
                for (int i = 0; i < 512; i++) if (!StRead(h, buf, (uint)MB, out n, IntPtr.Zero) || n != MB) return fail("reading stopped at " + i + " MB");
                double read = 512 / w.Elapsed.TotalSeconds;
                if (Marshal.ReadInt64(buf, 8000) != 1001 * 0x1234567890ABCDL) return fail("the data were wrong");
                // small pieces from everywhere, as Linux reads them
                var rnd = new Random(1);
                w.Restart();
                for (int i = 0; i < 2000; i++) { StSeek(h, rnd.Next(0, 131072) * 4096L, IntPtr.Zero, 0); if (!StRead(h, buf, 4096, out n, IntPtr.Zero) || n != 4096) return fail("reading small pieces stopped"); }
                double small = 2000 / w.Elapsed.TotalSeconds;

                // like the disk of a machine: 40 GB, with something at its end
                string big = "not tried";
                if (sparse)
                {
                    if (!StSeek(h, 40960 * MB, IntPtr.Zero, 0) || !StSetEnd(h)) big = "refused, error " + Marshal.GetLastWin32Error();
                    else if (!StSeek(h, 40000 * MB, IntPtr.Zero, 0) || !StWrite(h, buf, (uint)MB, out n, IntPtr.Zero)) big = "cannot write at 39 GB, error " + Marshal.GetLastWin32Error();
                    else { StFlush(h); big = "works"; }
                }
                string ok = "YES, write " + write.ToString("0") + " MB/s, read " + read.ToString("0") + " MB/s, small reads " + small.ToString("0") + " per second, 40 GB disk " + big;
                MemTestStep(name + ": " + ok);
                MemTestStep(name + ": with the 40 GB file " + StFree(parent ?? ApplicationData.Current.LocalFolder.Path));
                return ok;
            }
            finally
            {
                if (h != new IntPtr(-1)) MtCloseHandle(h);
                if (raw != IntPtr.Zero) Marshal.FreeHGlobal(raw);
                StDelete(file);
                if (made) StRemoveDir(dir);
            }
        }
    }
}
