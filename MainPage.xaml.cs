using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Windows.Devices.Input;
using Windows.Gaming.Input;
using Windows.Storage;
using Windows.Storage.Pickers;
using Windows.System;
using Windows.System.Profile;
using Windows.UI;
using Windows.UI.Core;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;
using Windows.UI.Xaml.Media;
using Windows.UI.Xaml.Media.Imaging;

namespace XboxVmHost
{
    public sealed partial class MainPage : Page
    {
        // Every log line is also saved to a file straight away, so if the app
        // crashes we can read how far it got the next time it starts.
        private static string LogPath
        {
            get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "checks.log"); }
        }

        private static string FlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "running.flag"); } }
        private static string CrashPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "crash.txt"); } }
        private static string NetFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "net.on"); } }
        private static bool NetOn { get { try { return File.Exists(NetFlagPath); } catch { return false; } } }
        // Shared folder: LocalState\shared shows up inside Linux as a read-only drive labelled SHARED.
        private static string SharedDir { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "shared"); } }
        private static string SharedFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "shared.on"); } }
        private static bool SharedOn { get { try { return File.Exists(SharedFlagPath); } catch { return false; } } }
        // PC access: forwards port 2222 on the Xbox to port 22 (SSH) inside Linux, for SSH / FileZilla (SFTP).
        private static string PcFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "pcaccess.on"); } }
        private static bool PcOn { get { try { return File.Exists(PcFlagPath); } catch { return false; } } }
        // Sound: an Intel HD Audio card in Linux, played on the Xbox through XAudio2 (QEMU driver "xaudio2").
        private static string SoundFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "sound.on"); } }
        private static bool SoundOn { get { try { return File.Exists(SoundFlagPath); } catch { return false; } } }
        // Capture everything: crash logger inside qemu.dll + QEMU debug messages + memory readings, all written to disk as they happen.
        private static string CaptureFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "capture.on"); } }
        private static bool CaptureOn { get { try { return File.Exists(CaptureFlagPath); } catch { return false; } } }
        private static string CrashLogPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "crashlogger.txt"); } }
        private static string QemuDebugPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "qemu-debug.txt"); } }
        private DateTime _lastMemSample = DateTime.MinValue;
        // Build #49 switches: engine (normal / PGO), CPU pinning, shader cache.
        // PGO engine and CPU pinning are the defaults (measured faster); these files record a choice to turn them OFF.
        // Engines in the package (file name without .dll, label, own firmware folder). The first one present is the default.
        private static readonly string[][] EngineList = {
            new[] { "qemu_turbo", "QEMU 10.0 Turbo, recommended", "" },
            new[] { "qemu_pgo", "QEMU 10.0 PGO, previous", "" },
            new[] { "qemu_normal", "QEMU 10.0 normal", "" },
        };
        private static string EngineFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "engine.cfg"); } }
        private static string InstallDir { get { return Windows.ApplicationModel.Package.Current.InstalledLocation.Path; } }
        private static List<string[]> AvailableEngines
        {
            get
            {
                var l = new List<string[]>();
                try { foreach (var e in EngineList) if (File.Exists(Path.Combine(InstallDir, e[0] + ".dll"))) l.Add(e); } catch { }
                return l;
            }
        }
        private static string[] CurrentEngine
        {
            get
            {
                var av = AvailableEngines;
                if (av.Count == 0) return null;
                try { string c = File.ReadAllText(EngineFlagPath).Trim(); foreach (var e in av) if (e[0] == c) return e; } catch { }
                return av[0];
            }
        }
        private static string EngineLabel { get { var e = CurrentEngine; return e == null ? "single engine" : e[1]; } }
        private static string PinFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "pin.off"); } }
        private static string ShaderOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "shadercache.off"); } }
        private static string ShaderCacheDir { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "shadercache"); } }
        private static bool PinOn { get { try { return !File.Exists(PinFlagPath); } catch { return true; } } }
        // Fast guest clock: with the HPET timer present, Linux keeps the TSC as its clock, so reading the time is a quick
        // in-program call. Without it Linux falls back to the acpi_pm timer and every time reading becomes a slow emulated
        // port access (measured 8-130x slower per call under QEMU TCG).
        private static string HpetOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "hpet.off"); } }
        private static bool HpetOn { get { try { return !File.Exists(HpetOffFlagPath); } catch { return true; } } }
        // CPU tuning for emulation: hide CPU features that make Linux and its programs pick paths QEMU emulates slowly.
        //  erms/fsrm/fsrs/fzrm/fsrc: "fast REP MOVSB/STOSB" - Linux and glibc then copy and clear memory one byte per
        //    emulated step; without them they use 8-32 byte moves (measured 3-20x faster copies, -15% on the benchmark).
        //  la57: 5-level page tables - one more level on every page walk (measured ~15-20% slower page faults and fork).
        //  pku: protection keys - QEMU empties its whole TLB on every WRPKRU (used by some browser JITs).
        // The Turbo engine copies and clears whole pages at once for REP MOVSB/STOSB, so there the first group stays visible.
        //  3dnow: Turbo runs x87, MMX, SSE and AVX directly on the CPU, but today's CPUs no longer have 3DNow; old games then use SSE.
        private static string CpuTuneSuffix
        {
            get
            {
                var e = CurrentEngine;
                return (e != null && e[0] == "qemu_turbo" ? ",-3dnow,-3dnowext" : ",-erms,-fsrm,-fsrs,-fzrm,-fsrc") + ",-la57,-pku";
            }
        }
        private static string CpuTuneOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "cputune.off"); } }
        private static bool CpuTuneOn { get { try { return !File.Exists(CpuTuneOffFlagPath); } catch { return true; } } }
        private static bool ShaderCacheOn { get { try { return !File.Exists(ShaderOffFlagPath); } catch { return true; } } }
        // Smooth graphics (GPU screen modes): Linux goes on while the GPU works, and does not wait for a timer after each picture.
        private static string GpuSmoothOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "gpusmooth.off"); } }
        private static bool GpuSmoothOn { get { try { return !File.Exists(GpuSmoothOffFlagPath); } catch { return true; } } }
        // Graphics in a thread of its own (GPU screen modes): network, clock, sound and input do not wait for the pictures
        // any more (native/patch_qemu_gputhread.py). Off: all in one thread, as in 1.2.106 and older.
        private static string GpuThreadOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "gputhread.off"); } }
        private static bool GpuThreadOn { get { try { return !File.Exists(GpuThreadOffFlagPath); } catch { return true; } } }
        // OpenGL 3 for Linux (GPU screen modes): the virtual graphics card offers OpenGL 3.0 and OpenGL ES 3.0, so Firefox draws
        // with the GPU of the Xbox by itself. Off: OpenGL 2.1, as in 1.2.102 and older (native/patch_virgl_for_angle.py).
        private static string Gl3OffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "gl3.off"); } }
        private static bool Gl3On { get { try { return !File.Exists(Gl3OffFlagPath); } catch { return true; } } }
        // Video decoding (GPU screen modes): the virtual graphics card can decode H.264, VP9 and AV1 videos. Real decoders on the
        // Xbox's own processor do that, not the emulated one, and the pictures do not pass through the memory of Linux
        // (native/video). Off: Linux decodes videos by itself, as in 1.2.103 and older.
        private static string VideoOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "video.off"); } }
        private static bool VideoOn { get { try { return !File.Exists(VideoOffFlagPath); } catch { return true; } } }
        // Fast screen (the screen sizes without GPU): the virtio screen card, which tells the engine what has changed and has a
        // mouse pointer of its own, and an own thread that shows the picture at once (native/uwp_display.c, uwp_soft_* in
        // uwp_d3d.c). Off: the standard VGA card and the picture through the app's page, as in 1.2.102 and older.
        private static string FastScreenOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "fastscreen.off"); } }
        private static bool FastScreenOn { get { try { return !File.Exists(FastScreenOffFlagPath); } catch { return true; } } }
        // Fast memory access: the Turbo engine looks up where a page of Linux's memory is in one big table, and lets the CPU
        // find accesses over the end of a page. That needs exceptions, so the engine counts starts that ended within 30
        // seconds in the .mark file: after two in a row it does not use the table until this switch is pressed again.
        private static string FastMemOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "fastmem.off"); } }
        private static string FastMemMarkPath
        {
            get
            {
                var v = Windows.ApplicationModel.Package.Current.Id.Version;
                return Path.Combine(ApplicationData.Current.LocalFolder.Path, "fastmem-" + v.Major + "." + v.Minor + "." + v.Build + "." + v.Revision + ".mark");
            }
        }
        private static bool FastMemOn { get { try { return !File.Exists(FastMemOffFlagPath); } catch { return true; } } }
        private static bool FastMemFailed { get { try { return File.Exists(FastMemMarkPath) && string.CompareOrdinal(File.ReadAllText(FastMemMarkPath), "2") >= 0; } catch { return false; } } }
        // Direct translation: the Turbo engine turns simple code of the guest straight into code of the Xbox (tcg/direct.py).
        private static string DirectOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "direct.off"); } }
        private static bool DirectOn { get { try { return !File.Exists(DirectOffFlagPath); } catch { return true; } } }
        // Faster starts: the Turbo engine writes the code it has translated to a file and uses it again the next time, so
        // Linux and programs that were opened before do not have to be translated again (more than a third of a first start).
        private static string CodeStoreOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "codestore.off"); } }
        private static string CodeStorePath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "codestore.bin"); } }
        private static bool CodeStoreOn { get { try { return !File.Exists(CodeStoreOffFlagPath); } catch { return true; } } }
        private static long CodeStoreMb { get { try { return File.Exists(CodeStorePath) ? new FileInfo(CodeStorePath).Length / 1048576 : 0; } catch { return 0; } } }
        private DateTime _vmStartedAt;
        private long _peakMemMb;
        private DateTime _lastPeakSample = DateTime.MinValue;
        private long _notedMemMb;           // last value written to the log file, so a log after a crash shows how much memory was used

        [DllImport("qemu.dll", EntryPoint = "qemu_router_engine")]
        private static extern IntPtr qemu_router_engine();
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_build_info")]
        private static extern IntPtr qemu_dll_build_info();

        private static string EngineText()
        {
            string r = null, b = null;
            try { r = Marshal.PtrToStringAnsi(qemu_router_engine()); } catch { }
            try { b = Marshal.PtrToStringAnsi(qemu_dll_build_info()); } catch { }
            if (r == null && b == null) return "normal (older engine without a name)";
            return (r ?? "single engine") + (b != null ? " [" + b + "]" : "");
        }

        private static string SwitchText()
        {
            return "engine " + EngineLabel + ", pin CPUs " + (PinOn ? "on" : "off") + ", shader cache " + (ShaderCacheOn ? "on" : "off") + ", fast clock " + (HpetOn ? "on" : "off") + ", CPU tuning " + (CpuTuneOn ? "on" : "off") + ", fast screen " + (FastScreenOn ? "on" : "off") + ", OpenGL 3 " + (Gl3On ? "on" : "off") + ", video decoding " + (VideoOn ? "on" : "off") + ", controller " + (PadOn ? "on" : "off") + ", faster starts " + (CodeStoreOn ? "on" : "off") + ", smooth graphics " + (GpuSmoothOn ? "on" : "off") + ", graphics thread " + (GpuThreadOn ? "on" : "off") + ", direct translation " + (DirectOn ? "on" : "off") + ", fast memory access " + (!FastMemOn ? "off" : FastMemFailed ? "off after failed starts" : "on");
        }
        private const long SharedSmallBytes = 480L * 1024 * 1024;  // up to here: the normal ~500 MB FAT16 drive (as in 1.2.59)
        private const long SharedMaxBytes = 1950L * 1024 * 1024;   // up to here: the big ~2 GB FAT16 drive (vvfat big=on, our patch)

        public MainPage()
        {
            this.InitializeComponent();
            // The engine is picked once, on the first call into qemu.dll, so it is set before anything else.
            try { var ce = CurrentEngine; SetEnvVar("UWP_ENGINE", ce != null ? ce[0] : "qemu_pgo"); } catch { }
            NewMemoryDefaults();
            // The log box follows the newest line: whenever the text grows (after layout), jump to the bottom.
            LogText.SizeChanged += (s, e) =>
            {
                try { LogScroller.UpdateLayout(); LogScroller.ChangeView(null, LogScroller.ScrollableHeight, null, true); } catch { }
            };
            string shown = "";
            try
            {
                // A leftover "running" file means the last run never reached its normal end: the app crashed.
                if (File.Exists(FlagPath))
                {
                    var sb = new StringBuilder();
                    sb.Append("!!! THE APP CLOSED UNEXPECTEDLY DURING THE LAST RUN !!!\n");
                    sb.Append("It was starting: ").Append(File.ReadAllText(FlagPath)).Append("\n");
                    try { if (File.Exists(LogPath)) sb.Append("--- app steps ---\n").Append(ReadLogTail(LogPath)); } catch { }
                    try { if (File.Exists(QemuOutPath)) sb.Append("--- QEMU messages (last thing it said before the crash) ---\n").Append(ReadSharedText(QemuOutPath)); } catch { }
                    try { if (File.Exists(CrashLogPath)) sb.Append("--- crash logger ---\n").Append(ReadSharedText(CrashLogPath)).Append("\n"); } catch { }
                    try { if (File.Exists(QemuDebugPath)) sb.Append("--- QEMU debug messages (end) ---\n").Append(ReadLogTail(QemuDebugPath)).Append("\n"); } catch { }
                    File.WriteAllText(CrashPath, sb.ToString());
                    File.Delete(FlagPath);
                    // After a real crash (not just a closed app) start without the saved code, in case it was the reason.
                    try { if (File.Exists(CrashLogPath) && new FileInfo(CrashLogPath).Length > 0 && ReadSharedText(CrashLogPath).Contains("0xC0000")) File.Delete(CodeStorePath); } catch { }
                }
                if (File.Exists(CrashPath)) shown = ReadLogTail(CrashPath);
                else
                {
                    string old = null;
                    try { if (File.Exists(LogPath)) old = ReadLogTail(LogPath); } catch { }
                    try { if (File.Exists(QemuOutPath)) old = (old ?? "") + "--- QEMU messages ---\n" + ReadSharedText(QemuOutPath) + "\n"; } catch { }
                    if (!string.IsNullOrEmpty(old)) shown = "=== LOG FROM LAST RUN ===\n" + old;
                }
            }
            catch (Exception ex) { shown = "(could not read the last log: " + ex.Message + ")"; }
            LogText.Text = string.IsNullOrEmpty(shown) ? "Ready.\n" : shown + "\n";
            ScrollLogToEnd();
            try { Directory.CreateDirectory(SharedDir); } catch { }
            // 1.2.70 named the extra disks vmdisk-2.img / vmdisk-3.img; from 1.2.71 they are VM2.img / VM3.img.
            for (int n = 2; n <= 3; n++)
            {
                try
                {
                    string oldp = Path.Combine(ApplicationData.Current.LocalFolder.Path, "vmdisk-" + n + ".img");
                    string newp = Path.Combine(ApplicationData.Current.LocalFolder.Path, "VM" + n + ".img");
                    if (File.Exists(oldp) && !File.Exists(newp)) File.Move(oldp, newp);
                }
                catch { }
            }
            try { VersionText.Text = "Version " + AppVersionText(); } catch { }
            CleanParts();
            OwnSettings(VmSlot);
            RefreshStatus();
            NameOldMachines();
            InitVm();
            this.Loaded += (s, e) =>
            {
                FocusFirstButton(); StartMarquee();
                // The window itself reports the pointer wherever it is, even over empty parts of the page.
                try
                {
                    Window.Current.CoreWindow.PointerMoved += (cw, a) =>
                    {
                        try
                        {
                            if (_vmActive) return;
                            var inv = PenguinGrid.TransformToVisual(Window.Current.Content).Inverse;
                            if (inv != null) PenguinLook(inv.TransformPoint(a.CurrentPoint.Position));
                        }
                        catch { }
                    };
                }
                catch { }
            };
            // handledEventsToo = true, so buttons and the log box (which mark pointer moves as handled) do not stop the eyes following.
            this.AddHandler(UIElement.PointerMovedEvent, new Windows.UI.Xaml.Input.PointerEventHandler((s, e) =>
            {
                try { if (!_vmActive) PenguinLook(e.GetCurrentPoint(PenguinGrid).Position); } catch { }
            }), true);
        }

        // Puts the highlight on the first usable button so the controller / arrow keys work straight away.
        private void FocusFirstButton()
        {
            try
            {
                Control c = BootDiskButton.IsEnabled ? BootDiskButton : MachineButton;
                c.Focus(FocusState.Keyboard);
            }
            catch { }
        }

        // The messages again, in place of the list of machines
        private void ShowLog()
        {
            MachinePart.Visibility = Visibility.Collapsed;
            LogPart.Visibility = Visibility.Visible;
        }

        private void ResetLog()
        {
            LogText.Text = "";
            try { File.Delete(LogPath); } catch { }
        }

        private void Log(string line)
        {
            LogText.Text += line + "\n";
            try { File.AppendAllText(LogPath, line + "\n"); } catch { }
            ScrollLogToEnd();
        }

        // Settings page messages: shown under "Pick ISO file" and written to the log.
        private void SLog(string line)
        {
            Log(line);
            if (!string.IsNullOrWhiteSpace(line) && !line.StartsWith("===")) { try { SettingsMsg.Text = line; MachineMsg.Text = line; } catch { } }
        }

        // The log box always shows the newest line (scrolls after the new text has been laid out).
        private void ScrollLogToEnd()
        {
            try
            {
                var _ = Dispatcher.RunAsync(Windows.UI.Core.CoreDispatcherPriority.Low, () =>
                {
                    try { LogScroller.ChangeView(null, LogScroller.ExtentHeight, null, true); } catch { }
                });
            }
            catch { }
        }

        // The penguin's pupils look toward the pointer (positions are in the penguin picture's own pixels).
        private void PenguinLook(Windows.Foundation.Point p)
        {
            try
            {
                MovePupil(PupilLT, 220, 125, p);
                MovePupil(PupilRT, 295, 123, p);
            }
            catch { }
        }

        private static void MovePupil(CompositeTransform t, double cx, double cy, Windows.Foundation.Point p)
        {
            double dx = p.X - cx, dy = p.Y - cy;
            double d = Math.Sqrt(dx * dx + dy * dy);
            if (d < 1) { t.TranslateX = 0; t.TranslateY = 0; return; }
            double f = Math.Min(1.0, d / 150.0);
            t.TranslateX = dx / d * 3.5 * f;
            t.TranslateY = dy / d * 5.5 * f;
        }

        // Easter egg: tapping the penguin's foot plays a short clip full screen (with sound), then returns to the menu.
        // Hint: the penguin's pupils open wide while the pointer is over the foot.
        private void EggFoot_Entered(object sender, Windows.UI.Xaml.Input.PointerRoutedEventArgs e) { Dilate(1.4, 2500); }
        private void EggFoot_Exited(object sender, Windows.UI.Xaml.Input.PointerRoutedEventArgs e) { Dilate(1.0, 250); }

        private void Dilate(double scale, int ms)
        {
            try
            {
                var sb = new Windows.UI.Xaml.Media.Animation.Storyboard();
                foreach (var t in new CompositeTransform[] { PupilLT, PupilRT })
                {
                    foreach (string prop in new string[] { "ScaleX", "ScaleY" })
                    {
                        var a = new Windows.UI.Xaml.Media.Animation.DoubleAnimation { To = scale, Duration = new Duration(TimeSpan.FromMilliseconds(ms)), EnableDependentAnimation = true,
                            EasingFunction = new Windows.UI.Xaml.Media.Animation.SineEase { EasingMode = Windows.UI.Xaml.Media.Animation.EasingMode.EaseInOut } };
                        Windows.UI.Xaml.Media.Animation.Storyboard.SetTarget(a, t);
                        Windows.UI.Xaml.Media.Animation.Storyboard.SetTargetProperty(a, prop);
                        sb.Children.Add(a);
                    }
                }
                sb.Begin();
            }
            catch { }
        }

        private bool _eggHooked;
        private DateTime _eggStart;
        private DispatcherTimer _eggWatchdog;

        private void EggFoot_Tapped(object sender, Windows.UI.Xaml.Input.TappedRoutedEventArgs e)
        {
            try
            {
                if (_vmActive || EggGrid.Visibility == Visibility.Visible) return;
                e.Handled = true;
                if (EggVideo.MediaPlayer == null) EggVideo.SetMediaPlayer(new Windows.Media.Playback.MediaPlayer());
                var mp = EggVideo.MediaPlayer;
                if (!_eggHooked)
                {
                    _eggHooked = true;
                    mp.MediaEnded += async (s, a) => await Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () => EggEnd());
                    mp.MediaFailed += async (s, a) => await Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () =>
                    {
                        Log("Video failed: " + a.Error + " " + a.ErrorMessage);
                        EggEnd();
                    });
                }
                mp.Volume = 1.0;
                mp.IsMuted = false;
                mp.AutoPlay = true;
                _eggStart = DateTime.UtcNow;
                EggGrid.Visibility = Visibility.Visible;
                mp.Source = Windows.Media.Core.MediaSource.CreateFromUri(new Uri("ms-appx:///Assets/mutahar_laugh.mp4"));
                mp.Play();
                if (_eggWatchdog == null)
                {
                    _eggWatchdog = new DispatcherTimer { Interval = TimeSpan.FromSeconds(12) };
                    _eggWatchdog.Tick += (s, a) => EggEnd();
                }
                _eggWatchdog.Stop(); _eggWatchdog.Start();
            }
            catch (Exception ex) { Log("Video error: " + ex.GetType().Name + ": " + ex.Message); EggEnd(); }
        }

        private void EggEnd()
        {
            try { if (_eggWatchdog != null) _eggWatchdog.Stop(); } catch { }
            try { if (EggVideo.MediaPlayer != null) { EggVideo.MediaPlayer.Pause(); EggVideo.MediaPlayer.Source = null; } } catch { }
            EggGrid.Visibility = Visibility.Collapsed;
            FocusFirstButton();
        }

        private void EggGrid_Tapped(object sender, Windows.UI.Xaml.Input.TappedRoutedEventArgs e)
        {
            if ((DateTime.UtcNow - _eggStart).TotalSeconds > 1.5) EggEnd();
        }

        // Status lines that are too long for their box slide slowly sideways so the whole text can be read.
        private DispatcherTimer _marqueeTimer;
        private readonly Dictionary<ScrollViewer, int> _marqPause = new Dictionary<ScrollViewer, int>();
        private readonly Dictionary<ScrollViewer, bool> _marqAtEnd = new Dictionary<ScrollViewer, bool>();

        private void StartMarquee()
        {
            if (_marqueeTimer != null) return;
            var list = new ScrollViewer[] { StatusDiskScroll, StatusIsoScroll, StatusSpeedScroll };
            foreach (var sv in list) { _marqPause[sv] = 50; _marqAtEnd[sv] = false; }
            _marqueeTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(40) };
            _marqueeTimer.Tick += (s, e) =>
            {
                foreach (var sv in list)
                {
                    try
                    {
                        double max = sv.ExtentWidth - sv.ViewportWidth;
                        if (max <= 1) { if (sv.HorizontalOffset > 0) sv.ChangeView(0, null, null, true); continue; }
                        int p = _marqPause[sv];
                        if (p > 0) { _marqPause[sv] = p - 1; continue; }
                        double off = sv.HorizontalOffset;
                        if (off >= max - 0.5)
                        {
                            if (!_marqAtEnd[sv]) { _marqAtEnd[sv] = true; _marqPause[sv] = 50; }
                            else { sv.ChangeView(0, null, null, true); _marqAtEnd[sv] = false; _marqPause[sv] = 50; }
                        }
                        else sv.ChangeView(Math.Min(max, off + 1.5), null, null, true);
                    }
                    catch { }
                }
            };
            _marqueeTimer.Start();
        }

        // Process environment (read by qemu.dll): picks which ANGLE files the GPU mode loads.
        [DllImport("api-ms-win-core-processenvironment-l1-1-0.dll", EntryPoint = "SetEnvironmentVariableW", CharSet = CharSet.Unicode)]
        private static extern bool SetEnvVar(string name, string value);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_set_panel")]
        private static extern void qemu_dll_set_panel(IntPtr panel);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_set_panel_size")]
        private static extern void qemu_dll_set_panel_size(int w, int h, float sx, float sy);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_request_snapshot")]
        private static extern void qemu_dll_request_snapshot();

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_attach_panel")]
        private static extern int qemu_dll_attach_panel();

        private bool _panelAttached;
        private int _attachResult;

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_direct_info")]
        private static extern int qemu_dll_direct_info(out int w, out int h);

        private int _directCount;
        private int _snapW, _snapH;       // size of the last screenshot copy in GPU direct
        private int _framesAfterDirect;   // normal (copied) pictures that arrived after GPU direct started
        private IntPtr _panelPtr = IntPtr.Zero;

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_main")]
        private static extern int qemu_dll_main(IntPtr outfile, int argc, IntPtr argv);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_hmp", CharSet = CharSet.Ansi)]
        private static extern int qemu_dll_hmp([MarshalAs(UnmanagedType.LPStr)] string cmd, StringBuilder outText, int cap, int timeoutMs);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_stop")]
        private static extern void qemu_dll_stop();
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_sound_test")]
        private static extern void qemu_dll_sound_test();

        private string QemuOutPath
        {
            get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "qemu-out.txt"); }
        }

        // QEMU's text output file stays open inside the C runtime after QEMU finishes,
        // so it has to be opened in a mode that allows another writer to still have it open.
        // Only the END of a log is read (the GPU mode can write many megabytes, and a huge text in the log box
        // made the app crash when Linux stopped and again every time the app was opened).
        private const int MaxLogChars = 60000;

        private static string ReadSharedText(string path)
        {
            using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                return ReadTail(fs);
        }

        private static string ReadLogTail(string path)
        {
            using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                return ReadTail(fs);
        }

        private static string ReadTail(FileStream fs)
        {
            bool cut = fs.Length > MaxLogChars;
            if (cut) fs.Seek(-MaxLogChars, SeekOrigin.End);
            using (var sr = new StreamReader(fs))
            {
                string s = sr.ReadToEnd();
                if (!cut) return s;
                int nl = s.IndexOf('\n');
                if (nl >= 0 && nl < 2000) s = s.Substring(nl + 1);
                return "(... earlier lines left out, the file is " + (fs.Length / 1024) + " KB ...)\n" + s;
            }
        }

        private bool _qemuUsed;

        // =====================================================================
        // The virtual PC's screen, keyboard, mouse
        // =====================================================================
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_get_frame")]
        private static extern int qemu_dll_get_frame(byte[] dst, int capBytes, out int w, out int h, ref int seq);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_key")]
        private static extern void qemu_dll_key(int keyNumber, int down);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_draw_pointer")]
        private static extern void qemu_dll_draw_pointer(int on);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_abs")]
        private static extern void qemu_dll_abs(int x, int y, int wheel, int buttons);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_mouse")]
        private static extern void qemu_dll_mouse(int dx, int dy, int wheel, int buttons);

        private bool _vmActive;
        private volatile bool _vmDone;
        private volatile int _vmResult = -999;
        private Thread _vmThread;
        private DispatcherTimer _vmTimer;
        private byte[] _frameBuf;
        private int _lastW, _lastH;
        private int _frameSeq;
        private WriteableBitmap _bitmap;
        private volatile bool _stopAsked;
        private bool _safeStop;             // Linux was asked to switch itself off
        private DateTime _stopAskedAt;
        private bool _gotFrame;
        private CoreCursor _savedCursor;
        private bool _vmInitDone;
        private readonly Dictionary<VirtualKey, int> _vkMap = new Dictionary<VirtualKey, int>();

        private int _mouseButtons;     // 1 left, 2 right, 4 middle (from the USB mouse)

        private void InitVm()
        {
            if (_vmInitDone) return;
            _vmInitDone = true;
            try
            {
                // Fallback table, used only when the keyboard does not report scan codes.
                string[] rows = { "qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890" };
                int[] firsts = { 0x10, 0x1E, 0x2C, 0x02 };
                for (int r = 0; r < rows.Length; r++)
                    for (int i = 0; i < rows[r].Length; i++)
                        _vkMap[(VirtualKey)char.ToUpper(rows[r][i])] = firsts[r] + i;
                _vkMap[VirtualKey.Escape] = 0x01;
                _vkMap[VirtualKey.Back] = 0x0E;
                _vkMap[VirtualKey.Tab] = 0x0F;
                _vkMap[VirtualKey.Enter] = 0x1C;
                _vkMap[VirtualKey.Space] = 0x39;
                _vkMap[VirtualKey.Shift] = 0x2A;
                _vkMap[VirtualKey.Control] = 0x1D;
                _vkMap[VirtualKey.Menu] = 0x38;
                _vkMap[VirtualKey.Up] = 0xC8;
                _vkMap[VirtualKey.Left] = 0xCB;
                _vkMap[VirtualKey.Right] = 0xCD;
                _vkMap[VirtualKey.Down] = 0xD0;
                _vkMap[VirtualKey.Delete] = 0xD3;
                for (int f = 0; f < 10; f++) _vkMap[(VirtualKey)((int)VirtualKey.F1 + f)] = 0x3B + f;
                _vkMap[VirtualKey.F11] = 0x57;
                _vkMap[VirtualKey.F12] = 0x58;

                CoreWindow cw = Window.Current.CoreWindow;
                cw.Dispatcher.AcceleratorKeyActivated += VmAccelerator;
                cw.PointerMoved += VmPointerMoved;
                cw.PointerPressed += VmPointerChanged;
                cw.PointerReleased += VmPointerChanged;
                cw.PointerWheelChanged += VmPointerWheel;
                MouseDevice.GetForCurrentView().MouseMoved += VmMouseMoved;
                SystemNavigationManager.GetForCurrentView().BackRequested += VmBackRequested;

                try { VmGrid.PointerMoved += VmGridPointerMoved; } catch { }
                try { VmGrid.PointerPressed += VmGridButtons; VmGrid.PointerReleased += VmGridButtons; } catch { }
                try { VmGrid.PointerWheelChanged += VmGridWheel; } catch { }

                _vmTimer = new DispatcherTimer();
                _vmTimer.Interval = TimeSpan.FromMilliseconds(16);
                _vmTimer.Tick += VmTick;
            }
            catch (Exception ex)
            {
                try { File.AppendAllText(LogPath, "InitVm failed: " + ex.Message + "\n"); } catch { }
            }
        }

        // ---- status panel ----
        // Virtual RAM, chosen with the RAM button and remembered in ram.cfg. 640 is the safe default.
        private static readonly int[] RamChoices = { 640, 1024, 2048, 2816, 3072, 3584, 3840, 4096 };
        private static string RamCfgPath { get { return OwnCfg("ram.cfg"); } }
        private static int VmRamMb
        {
            get
            {
                try
                {
                    int v;
                    if (File.Exists(RamCfgPath) && int.TryParse(File.ReadAllText(RamCfgPath).Trim(), out v) && Array.IndexOf(RamChoices, v) >= 0)
                        return (v > 640 && AppLimitMb() < 1500) ? 640 : v;   // big sizes only when the Xbox allows them
                }
                catch { }
                // With 5120 MB for the app: 2816 MB for Linux and 768 MB for translated code. Linux Mint 27 with Firefox 162 made
                // its translations again and again in 512 MB, and with 3584 MB of RAM Firefox needed all of the app's memory (1.2.102).
                return AppLimitMb() >= 4500 ? 2816 : 640;
            }
        }

        // 1.2.112 recommends 2816 MB of RAM and 768 MB for translated code instead of 3072 and 512. A file with the old numbers comes
        // from pressing the button all the way round, so it goes once. Who chooses them again keeps them.
        private static void NewMemoryDefaults()
        {
            try
            {
                string done = Local("defaults-112.cfg");
                if (File.Exists(done) || AppLimitMb() < 4500) return;
                if (File.Exists(TbCfgPath) && File.ReadAllText(TbCfgPath).Trim() == "512") File.Delete(TbCfgPath);
                for (int slot = 1; slot <= MachinesMax; slot++)
                {
                    string f = OwnCfgOf("ram.cfg", slot);
                    if (File.Exists(f) && File.ReadAllText(f).Trim() == "3072") File.Delete(f);
                }
                File.WriteAllText(done, "1");
            }
            catch { }
        }

        private void RamButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                int i = Array.IndexOf(RamChoices, VmRamMb);
                File.WriteAllText(RamCfgPath, RamChoices[(i + 1) % RamChoices.Length].ToString());
            }
            catch { }
            RefreshStatus();
        }

        // =====================================================================
        // Settings: CPU type, code cache size, number of CPUs, disk type, screen size.
        // Each is remembered in its own small file. Defaults are the settings that are known to work.
        // =====================================================================
        private static readonly string[] CpuChoices = { "qemu64", "Nehalem", "Haswell-noTSX", "max" };
        private static readonly int[] TbChoices = { 64, 128, 256, 512, 768, 1024 };
        private static readonly int[] CpuCountChoices = { 1, 2, 3, 4, 5, 6 };
        private static string CpuCfgPath { get { return OwnCfg("cpu.cfg"); } }
        private static string TbCfgPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "tb.cfg"); } }
        private static string SmpCfgPath { get { return OwnCfg("smp.cfg"); } }

        private static string VmCpuModel
        {
            get
            {
                try
                {
                    if (File.Exists(CpuCfgPath))
                    {
                        string v = File.ReadAllText(CpuCfgPath).Trim();
                        if (Array.IndexOf(CpuChoices, v) >= 0) return v;
                    }
                }
                catch { }
                return "max";   // default from 1.2.61: same speed as qemu64 on the Xbox, runs more programs
            }
        }

        private static int VmTbMb
        {
            get
            {
                try
                {
                    int v;
                    if (File.Exists(TbCfgPath) && int.TryParse(File.ReadAllText(TbCfgPath).Trim(), out v) && Array.IndexOf(TbChoices, v) >= 0) return v;
                }
                catch { }
                // Firefox start test (1.2.61/62): 128 MB 27.2 s, 256 MB 21.2 s, 512 MB 15.6 s. The other half of this: see VmRamMb.
                long lim = AppLimitMb();
                return lim >= 4500 ? (VmRamMb <= 2816 ? 768 : 512) : (lim >= 1500 ? 256 : 128);
            }
        }

        private static int VmCpus
        {
            get
            {
                try
                {
                    int v;
                    if (File.Exists(SmpCfgPath) && int.TryParse(File.ReadAllText(SmpCfgPath).Trim(), out v) && Array.IndexOf(CpuCountChoices, v) >= 0) return v;
                }
                catch { }
                return 3;   // measured best on a Series X: the app gets 3 full cores (2, 4, 6); 3 CPUs pinned beat 4 (md5 5% faster, Firefox equal)
            }
        }

        // Disk type: 0 = IDE (the old safe way), 1 = virtio (faster), 2 = virtio with unsafe cache (fast installs only).
        private static readonly string[] DiskModeNames = { "IDE (safe)", "Virtio (fast)", "Virtio, fast install (unsafe)" };
        private static string DiskModeCfgPath { get { return OwnCfg("diskmode.cfg"); } }
        private static int VmDiskMode
        {
            get
            {
                try
                {
                    int v;
                    if (File.Exists(DiskModeCfgPath) && int.TryParse(File.ReadAllText(DiskModeCfgPath).Trim(), out v) && v >= 0 && v < DiskModeNames.Length) return v;
                }
                catch { }
                return 1;   // Virtio (fast) is the default from 1.2.61
            }
        }

        // Screen size the virtual graphics card asks Linux to use. "Auto" lets Linux choose.
        private static readonly string[] ScreenChoices = { "Auto", "1280x720", "1024x768", "800x600", "GPU", "GPU (new ANGLE)", "GPU direct (new ANGLE)" };
        private static string ScreenCfgPath { get { return OwnCfg("screen.cfg"); } }
        private static string VmScreen
        {
            get
            {
                try
                {
                    if (File.Exists(ScreenCfgPath))
                    {
                        string v = File.ReadAllText(ScreenCfgPath).Trim();
                        if (v == "GPU test") v = "GPU"; // name used by the test builds
                        if (Array.IndexOf(ScreenChoices, v) >= 0) return v;
                    }
                }
                catch { }
                return "GPU direct (new ANGLE)";
            }
        }

        // GPU modes: the resolution the virtual graphics card offers Linux as its preferred one (EDID). "Auto" = Linux picks.
        private static readonly string[] GpuResChoices = { "Auto", "1920x1080", "1600x900", "1280x720" };
        private static string GpuResCfgPath { get { return OwnCfg("gpures.cfg"); } }
        private static string VmGpuRes
        {
            get
            {
                try
                {
                    if (File.Exists(GpuResCfgPath))
                    {
                        string v = File.ReadAllText(GpuResCfgPath).Trim();
                        if (Array.IndexOf(GpuResChoices, v) >= 0) return v;
                    }
                }
                catch { }
                return "1280x720";   // default from the next build: 16:9 fills the TV, best fullscreen glmark2 (186 vs Auto 181, 1080p 116)
            }
        }

        private void GpuResButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(GpuResCfgPath, GpuResChoices[(Array.IndexOf(GpuResChoices, VmGpuRes) + 1) % GpuResChoices.Length]); } catch { }
            RefreshStatus();
        }

        private static string SpeedText
        {
            get { return VmCpuModel + ", " + VmCpus + (VmCpus == 1 ? " CPU" : " CPUs") + ", cache " + VmTbMb + " MB, disk " + DiskModeNames[VmDiskMode] + ", screen " + VmScreen; }
        }

        private void SpeedSettingsButton_Click(object sender, RoutedEventArgs e)
        {
            MainGrid.Visibility = Visibility.Collapsed;
            SettingsGrid.Visibility = Visibility.Visible;
            RefreshStatus();
            try { CpuModelButton.Focus(FocusState.Keyboard); } catch { }
            var _u = Dispatcher.RunAsync(CoreDispatcherPriority.Low, UpdateRightScroll);
        }

        // Escape, or B on the controller, also goes back from the Settings page.
        private void SettingsGrid_KeyDown(object sender, Windows.UI.Xaml.Input.KeyRoutedEventArgs e)
        {
            if (e.Key == Windows.System.VirtualKey.Escape || e.Key == Windows.System.VirtualKey.GamepadB)
            {
                e.Handled = true;
                SpeedBackButton_Click(sender, e);
            }
        }

        // Always-visible scroll bar for the right-hand settings column (the built-in one hides itself on Xbox).
        private void SettingsRightScroll_ViewChanged(object sender, ScrollViewerViewChangedEventArgs e) { UpdateRightScroll(); }
        private void SettingsRightScroll_SizeChanged(object sender, SizeChangedEventArgs e) { UpdateRightScroll(); }

        private void UpdateRightScroll()
        {
            try
            {
                var sv = SettingsRightScroll;
                double ext = sv.ExtentHeight, vp = sv.ViewportHeight, track = sv.ActualHeight;   // not the bar's own height: that is 0 while the bar is hidden
                if (ext <= vp + 1 || track <= 0)
                {
                    RightScrollTrack.Visibility = Visibility.Collapsed;
                    MoreBelowBox.Visibility = Visibility.Collapsed;
                    return;
                }
                RightScrollTrack.Visibility = Visibility.Visible;
                double th = Math.Max(30, track * vp / ext);
                double top = (track - th) * sv.VerticalOffset / (ext - vp);
                RightScrollThumb.Height = th;
                RightScrollThumb.Margin = new Thickness(0, Math.Max(0, Math.Min(track - th, top)), 0, 0);
                MoreBelowBox.Visibility = sv.VerticalOffset < ext - vp - 4 ? Visibility.Visible : Visibility.Collapsed;
            }
            catch { }
        }

        private void SpeedBackButton_Click(object sender, RoutedEventArgs e)
        {
            SettingsGrid.Visibility = Visibility.Collapsed;
            MainGrid.Visibility = Visibility.Visible;
            RefreshStatus();
            try { SpeedSettingsButton.Focus(FocusState.Keyboard); } catch { }
        }

        private void CpuModelButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(CpuCfgPath, CpuChoices[(Array.IndexOf(CpuChoices, VmCpuModel) + 1) % CpuChoices.Length]); } catch { }
            RefreshStatus();
        }

        private void TbButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(TbCfgPath, TbChoices[(Array.IndexOf(TbChoices, VmTbMb) + 1) % TbChoices.Length].ToString()); } catch { }
            RefreshStatus();
        }

        private void CpusButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(SmpCfgPath, CpuCountChoices[(Array.IndexOf(CpuCountChoices, VmCpus) + 1) % CpuCountChoices.Length].ToString()); } catch { }
            RefreshStatus();
        }

        private void DiskModeButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(DiskModeCfgPath, ((VmDiskMode + 1) % DiskModeNames.Length).ToString()); } catch { }
            RefreshStatus();
        }

        private void ScreenSizeButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.WriteAllText(ScreenCfgPath, ScreenChoices[(Array.IndexOf(ScreenChoices, VmScreen) + 1) % ScreenChoices.Length]); } catch { }
            RefreshStatus();
        }

        private void SpeedResetButton_Click(object sender, RoutedEventArgs e)
        {
            try { File.Delete(CpuCfgPath); } catch { }
            try { File.Delete(TbCfgPath); } catch { }
            try { File.Delete(SmpCfgPath); } catch { }
            try { File.Delete(DiskModeCfgPath); } catch { }
            try { File.Delete(ScreenCfgPath); } catch { }
            try { File.Delete(GpuResCfgPath); } catch { }
            try { File.Delete(EngineFlagPath); File.Delete(PinFlagPath); File.Delete(ShaderOffFlagPath); File.Delete(RamCfgPath); File.Delete(HpetOffFlagPath); File.Delete(PadOffFlagPath); File.Delete(CpuTuneOffFlagPath); File.Delete(CodeStoreOffFlagPath); File.Delete(GpuSmoothOffFlagPath); File.Delete(GpuThreadOffFlagPath); File.Delete(Gl3OffFlagPath); File.Delete(VideoOffFlagPath); File.Delete(FastMemOffFlagPath); File.Delete(FastMemMarkPath); File.Delete(DirectOffFlagPath); File.Delete(FastScreenOffFlagPath); } catch { }
            try { File.Delete(Path.Combine(ApplicationData.Current.LocalFolder.Path, "engine.pgo")); File.Delete(Path.Combine(ApplicationData.Current.LocalFolder.Path, "pin.on")); } catch { }
            RefreshStatus();
        }

        // The number of the chosen machine: its disk, saved state and settings. See Machines.cs.
        // Machine 1 keeps the original file names (vmdisk.img, media.img, vmstate.*), so nothing has to be moved.
        private static string SlotCfgPath { get { return Local("slot.cfg"); } }
        private static int VmSlot
        {
            get
            {
                try
                {
                    int v;
                    if (File.Exists(SlotCfgPath) && int.TryParse(File.ReadAllText(SlotCfgPath).Trim(), out v) && v >= 1 && v <= MachinesMax) return v;
                }
                catch { }
                return 1;
            }
        }
        private static string SlotSuffix { get { int s = VmSlot; return s == 1 ? "" : "-" + s; } }
        private static string VmName { get { return "VM" + VmSlot; } }      // also the serial number of the disk in Linux
        private static string DiskPath { get { return DiskPathOf(VmSlot); } }

        // Second "storage" disk (shows up in Linux as /dev/sdb), from older versions
        private static string MediaPath { get { return Local("media" + SlotSuffix + ".img"); } }

        private static string SizeText(string path)
        {
            try
            {
                long len = new FileInfo(path).Length;
                long virt = Qcow2Size(path);
                if (virt > 0) return (virt / (1024L * 1024L * 1024L)) + " GB, old 1.2.73 type - delete it";
                long used = UsedBytes(path);
                string u = used >= 0 && used < len - 64L * 1024 * 1024 ? ", uses " + GbText(used) : "";
                return (len / (1024L * 1024L * 1024L)) + " GB" + u;
            }
            catch { return "?"; }
        }

        private static string GbText(long bytes)
        {
            return (bytes / (1024.0 * 1024.0 * 1024.0)).ToString("0.0") + " GB";
        }

        // A disk counts as created only if the file has something in it (1.2.72 could leave a 0-byte file behind).
        private static bool DiskExists(string path)
        {
            try { return File.Exists(path) && new FileInfo(path).Length > 0; } catch { return false; }
        }

        // Grow-as-needed disks use QEMU's qcow2 format. Returns the disk size Linux sees, or 0 if the file is not qcow2 (a plain raw disk).
        private static long Qcow2Size(string path)
        {
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    var h = new byte[32];
                    if (fs.Read(h, 0, 32) != 32) return 0;
                    if (h[0] != 0x51 || h[1] != 0x46 || h[2] != 0x49 || h[3] != 0xFB) return 0;
                    long size = 0;
                    for (int i = 24; i < 32; i++) size = (size << 8) | h[i];
                    return size;
                }
            }
            catch { return 0; }
        }

        [DllImport("api-ms-win-core-io-l1-1-1.dll", EntryPoint = "DeviceIoControl", SetLastError = true)]
        private static extern bool DeviceIoControl(Microsoft.Win32.SafeHandles.SafeFileHandle h, uint code, IntPtr inBuf, uint inSize,
            IntPtr outBuf, uint outSize, out uint returned, IntPtr overlapped);

        [DllImport("api-ms-win-core-file-l2-1-0.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool GetFileInformationByHandleEx(Microsoft.Win32.SafeHandles.SafeFileHandle h, int infoClass, byte[] buf, uint size);

        // Space the file really takes on the Xbox (a sparse disk only takes what Linux has written). -1 = unknown.
        private static long UsedBytes(string path)
        {
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    var b = new byte[24];   // FILE_STANDARD_INFO: AllocationSize comes first
                    if (!GetFileInformationByHandleEx(fs.SafeFileHandle, 1, b, 24)) return -1;
                    return BitConverter.ToInt64(b, 0);
                }
            }
            catch { return -1; }
        }

        // New disks are plain raw files (the type QEMU on the Xbox handles; 1.2.73's qcow2 disks crashed it), marked "sparse"
        // so Windows does not reserve the whole size: the file only takes space as Linux writes. If sparse is refused,
        // the disk is made full size the old way. Returns true when it is sparse.
        private static bool CreateRawDisk(string path, long size)
        {
            bool sparse = false;
            using (var fs = new FileStream(path, FileMode.CreateNew, FileAccess.ReadWrite))
            {
                uint n;
                try { sparse = DeviceIoControl(fs.SafeFileHandle, 0x000900C4 /* FSCTL_SET_SPARSE */, IntPtr.Zero, 0, IntPtr.Zero, 0, out n, IntPtr.Zero); }
                catch { sparse = false; }
                fs.SetLength(size);
            }
            return sparse;
        }

        [DllImport("api-ms-win-core-file-l1-1-0.dll", EntryPoint = "GetDiskFreeSpaceExW", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool GetDiskFreeSpaceEx(string dir, out ulong freeForCaller, out ulong total, out ulong totalFree);

        // Free space the app itself can use (the developer storage), not the 750+ GB the Xbox shows for games.
        private static long _storageTotal;
        private static long FreeBytes()
        {
            try
            {
                ulong a, t, f;
                if (GetDiskFreeSpaceEx(ApplicationData.Current.LocalFolder.Path, out a, out t, out f)) { _storageTotal = (long)t; return (long)a; }
            }
            catch { }
            return -1;
        }

        private static string FreeText()
        {
            long b = FreeBytes();
            return b < 0 ? "unknown" : _storageTotal > 0 ? (b / (1024.0 * 1024.0 * 1024.0)).ToString("0.0") + " of " + GbText(_storageTotal) : GbText(b);
        }

        private void RefreshStatus()
        {
            try
            {
                Machine chosen = ChosenMachine();
                string title = chosen == null ? "none yet" : chosen.Title;
                FileInfo iso = OwnIso(chosen);
                StatusIso.Text = iso == null ? "none"
                    : iso.Name + "  (" + (iso.Length / (1024 * 1024)) + " MB)";
                bool haveDisk = DiskExists(DiskPath);
                bool haveMedia = File.Exists(MediaPath);
                StatusDisk.Text = !haveDisk ? "none yet"
                    : SizeText(DiskPath) + (haveMedia ? " + " + SizeText(MediaPath) + " storage disk" : "");
                bool onDev = haveDisk ? InDev(DiskPath) : BestArea();
                StatusDisk.Text += "   (" + AreaName(onDev) + ": " + AreaText(onDev) + " free)";
                MachineButton.Content = chosen == null ? "Machine: none yet  (press to make one)" : "Machine: " + title + "  (press to choose)";
                BootDiskButton.Content = chosen == null ? "Start" : "Start " + title;
                StatusRam.Text = VmRamMb + " MB   (Xbox app limit " + AppLimitMb() + " MB)";
                StatusNet.Text = (NetOn ? "ON (NAT, 10.0.2.15)" : "off") + (NetOn && PcOn ? ", PC access on port 2222" : "")
                    + (SharedOn ? ", shared folder on" : "");
                StatusSpeed.Text = SpeedText;
                CpuModelButton.Content = "CPU type: " + VmCpuModel + " (press to change)";
                TbButton.Content = "Code cache: " + VmTbMb + " MB (press to change)";
                CpusButton.Content = "Number of CPUs: " + VmCpus + " (press to change)";
                DiskModeButton.Content = "Disk type: " + DiskModeNames[VmDiskMode] + " (press to change)";
                ScreenSizeButton.Content = "Screen size: " + VmScreen + " (press to change)";
                GpuResButton.Content = "GPU resolution: " + VmGpuRes + " (press to change)";
                SpeedNote.Text = _qemuUsed
                    ? "QEMU has already run since the app opened. Close the app and open it again to use new settings."
                    : "Defaults are the recommended settings. Change ONE setting at a time."
                      + (chosen == null ? "" : " Memory, CPUs, disk type and screen are only for the machine " + title + ", the rest is for all machines.");
                RamButton.Content = "Virtual RAM: " + VmRamMb + " MB (press to change)";
                NetToggleButton.Content = NetOn ? "Network: ON (press to turn off)" : "Network: off (press to turn on)";
                PcAccessButton.Content = PcOn ? "PC access (SSH port 2222): ON (press to turn off)" : "PC access (SSH port 2222): off (press to turn on)";
                int nEng = AvailableEngines.Count;
                EngineButton.Content = nEng <= 1 ? "Engine: this build has one engine" : "Engine: " + EngineLabel + " (press to change)";
                EngineButton.IsEnabled = nEng > 1;
                PinButton.Content = PinOn ? "Pin CPUs to cores: ON (press to turn off)" : "Pin CPUs to cores: off (press to turn on)";
                CpuTuneButton.Content = CpuTuneOn ? "CPU tuning for emulation: ON (press to turn off)" : "CPU tuning for emulation: off (press to turn on)";
                HpetButton.Content = HpetOn ? "Fast guest clock (HPET): ON (press to turn off)" : "Fast guest clock (HPET): off (press to turn on)";
                PadButton.Content = PadOn ? "Controller in Linux: ON (press to turn off)" : "Controller in Linux: off (press to turn on)";
                CodeStoreButton.Content = CodeStoreOn ? "Faster starts: ON (press to turn off)" : "Faster starts: off (press to turn on)";
                ClearCodeStoreButton.Content = "Clear saved code (" + CodeStoreMb + " MB)";
                ClearCodeStoreButton.IsEnabled = !_qemuUsed && CodeStoreMb > 0;
                FastScreenButton.Content = FastScreenOn ? "Fast screen: ON (press to turn off)" : "Fast screen: off (press to turn on)";
                Gl3Button.Content = Gl3On ? "OpenGL 3 for Linux: ON (press to turn off)" : "OpenGL 3 for Linux: off (press to turn on)";
                VideoButton.Content = VideoOn ? "Video decoding by the Xbox: ON (press to turn off)" : "Video decoding by the Xbox: off (press to turn on)";
                GpuSmoothButton.Content = GpuSmoothOn ? "Smooth graphics: ON (press to turn off)" : "Smooth graphics: off (press to turn on)";
                GpuThreadButton.Content = GpuThreadOn ? "Graphics thread: ON (press to turn off)" : "Graphics thread: off (press to turn on)";
                DirectButton.Content = DirectOn ? "Direct translation: ON (press to turn off)" : "Direct translation: off (press to turn on)";
                FastMemButton.Content = !FastMemOn ? "Fast memory access: off (press to turn on)" : FastMemFailed ? "Fast memory access: off after 2 failed starts (press to try again)" : "Fast memory access: ON (press to turn off)";
                ShaderCacheButton.Content = ShaderCacheOn ? "Shader cache: ON (press to turn off)" : "Shader cache: off (press to turn on)";
                CaptureButton.Content = CaptureOn ? "Capture everything: ON (press to turn off)" : "Capture everything: off (press to turn on)";
                SoundButton.Content = SoundOn ? "Sound: ON (press to turn off)" : "Sound: off (press to turn on)";
                SharedButton.Content = SharedOn ? "Shared folder: ON (press to turn off)" : "Shared folder: off (press to turn on)";
                BootDiskButton.IsEnabled = haveDisk && !_qemuUsed;
                UpdateChart();
                bool haveState = StateValid();
                ResumeButton.IsEnabled = haveState && !_qemuUsed;
                ResumeButton.Content = haveState ? "Resume saved state (saved " + StateWhen() + ")" : "Resume saved state (none saved)";
            }
            catch { }
        }

        // ---- start / stop ----
        private void DisableQemuButtons()
        {
            BootDiskButton.IsEnabled = false;
            ResumeButton.IsEnabled = false;
        }

        // "Export log" adds what is in the log box to ONE file. Every press appends a new dated section, so older logs stay in the file.
        private static string ExportFolderPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "log-exports"); } }

        private void ExportLogButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                string text = LogText.Text;
                if (string.IsNullOrWhiteSpace(text)) { Log("Nothing to export yet - the log is empty."); return; }
                Directory.CreateDirectory(ExportFolderPath);
                string name = "log-" + DateTime.Now.ToString("yyyy-MM-dd_HH-mm-ss") + ".txt";
                var ex2 = new StringBuilder(text.TrimEnd('\r', '\n') + "\r\n");
                try { if (File.Exists(CrashLogPath)) ex2.Append("\r\n--- crash logger ---\r\n").Append(ReadSharedText(CrashLogPath)); } catch { }
                try { if (File.Exists(QemuDebugPath)) ex2.Append("\r\n--- QEMU debug messages (end) ---\r\n").Append(ReadLogTail(QemuDebugPath)); } catch { }
                File.WriteAllText(Path.Combine(ExportFolderPath, name), ex2.ToString());
                Log("Log saved to: LocalState\\log-exports\\" + name);
            }
            catch (Exception ex) { Log("Could not export the log: " + ex.GetType().Name + ": " + ex.Message); }
        }

        private void ClearLogButton_Click(object sender, RoutedEventArgs e)
        {
            LogText.Text = "Log cleared.\n";
            try { File.Delete(LogPath); } catch { }
            try { File.Delete(CrashPath); } catch { }
            try { File.Delete(QemuOutPath); } catch { }
            try { File.Delete(CrashLogPath); } catch { }
            try { File.Delete(QemuDebugPath); } catch { }
        }

        private static bool MouseOn { get { return true; } }   // always on: the Xbox arrow is the only pointing device UWP apps get

        private void NetToggleButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (NetOn) File.Delete(NetFlagPath);
                else File.WriteAllText(NetFlagPath, "on");
            }
            catch (Exception ex) { SLog("Could not change the network setting: " + ex.Message); }
            RefreshStatus();
        }

        private void PcAccessButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (PcOn) { File.Delete(PcFlagPath); SettingsMsg.Text = "PC access turned off."; }
                else
                {
                    File.WriteAllText(PcFlagPath, "on");
                    SettingsMsg.Text = NetOn ? "PC access on: connect to this Xbox's IP address, port 2222 (needs an SSH server inside Linux)."
                                             : "PC access on. It only works when Network is ON too.";
                }
            }
            catch (Exception ex) { SLog("Could not change the PC access setting: " + ex.Message); }
            RefreshStatus();
        }

        private void EngineButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                var av = AvailableEngines;
                var cur = CurrentEngine;
                int idx = 0;
                for (int i = 0; i < av.Count; i++) if (cur != null && av[i][0] == cur[0]) idx = i;
                var next = av[(idx + 1) % av.Count];
                File.WriteAllText(EngineFlagPath, next[0]);
                SetEnvVar("UWP_ENGINE", next[0]);
                SettingsMsg.Text = "Engine set to " + next[1] + ". It is used the next time Linux starts. If Linux or the Memory test already ran since the app opened, close the app and open it again first.";
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change the engine: " + ex.Message; }
            RefreshStatus();
        }

        private void PinButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (PinOn) { File.WriteAllText(PinFlagPath, "off"); SettingsMsg.Text = "Pin CPUs to cores turned off: Windows places Linux's CPUs itself."; }
                else { File.Delete(PinFlagPath); SettingsMsg.Text = "Pin CPUs to cores on: each of Linux's CPUs is kept on its own Xbox core. The log shows which cores were used."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void PadButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (PadOn) { File.WriteAllText(PadOffFlagPath, "off"); SettingsMsg.Text = "Controller turned off inside Linux. Used the next time Linux starts."; }
                else { File.Delete(PadOffFlagPath); SettingsMsg.Text = "Controller on inside Linux: stick = pointer, A/B = clicks, Y = on-screen keyboard. Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void CpuTuneButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (CpuTuneOn) { File.WriteAllText(CpuTuneOffFlagPath, "off"); SettingsMsg.Text = "CPU tuning turned off: Linux sees every CPU feature again (old behaviour). Used the next time Linux starts."; }
                else { File.Delete(CpuTuneOffFlagPath); SettingsMsg.Text = "CPU tuning on: features that QEMU emulates slowly are hidden from Linux. Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void HpetButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (HpetOn) { File.WriteAllText(HpetOffFlagPath, "off"); SettingsMsg.Text = "Fast guest clock turned off (old behaviour, HPET off). Used the next time Linux starts."; }
                else { File.Delete(HpetOffFlagPath); SettingsMsg.Text = "Fast guest clock on (HPET on): Linux can keep the fast TSC clock. Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void CodeStoreButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (CodeStoreOn) { File.WriteAllText(CodeStoreOffFlagPath, "off"); SettingsMsg.Text = "Faster starts turned off: everything is translated again each time. Used the next time Linux starts."; }
                else { File.Delete(CodeStoreOffFlagPath); SettingsMsg.Text = "Faster starts on: translated code is saved (up to 512 MB) and used again. Linux and programs start faster from the second time on (engine QEMU 10.0 Turbo)."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void ClearCodeStoreButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                long mb = CodeStoreMb;
                File.Delete(CodeStorePath);
                SettingsMsg.Text = "Saved code removed (" + mb + " MB). The next start is a slow one again and saves it anew.";
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not remove the saved code: " + ex.Message; }
            RefreshStatus();
        }

        private void FastScreenButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (FastScreenOn) { File.WriteAllText(FastScreenOffFlagPath, "off"); SettingsMsg.Text = "Fast screen turned off: the standard VGA card, as in 1.2.102 and older. Used the next time Linux starts."; }
                else { File.Delete(FastScreenOffFlagPath); SettingsMsg.Text = "Fast screen on: smoother picture, and the pointer does not trail (screen sizes without GPU). Used the next time Linux starts."; }
            }
            catch { }
            RefreshStatus();
        }

        private void Gl3Button_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (Gl3On) { File.WriteAllText(Gl3OffFlagPath, "off"); SettingsMsg.Text = "OpenGL 3 for Linux turned off: Linux gets OpenGL 2.1, and Firefox draws with the CPU. Used the next time Linux starts."; }
                else { File.Delete(Gl3OffFlagPath); SettingsMsg.Text = "OpenGL 3 for Linux on: in the GPU screen modes Firefox draws with the GPU of the Xbox. Used the next time Linux starts."; }
            }
            catch { }
            RefreshStatus();
        }

        private void VideoButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (VideoOn) { File.WriteAllText(VideoOffFlagPath, "off"); SettingsMsg.Text = "Video decoding by the Xbox turned off: Linux decodes videos by itself, which is slower. Used the next time Linux starts."; }
                else { File.Delete(VideoOffFlagPath); SettingsMsg.Text = "Video decoding by the Xbox on: in the GPU screen modes the Xbox's own processor decodes the videos (YouTube) for Firefox. Used the next time Linux starts."; }
            }
            catch { }
            RefreshStatus();
        }

        private void GpuSmoothButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (GpuSmoothOn) { File.WriteAllText(GpuSmoothOffFlagPath, "off"); SettingsMsg.Text = "Smooth graphics turned off: Linux waits for the GPU as in 1.2.97 and older. Used the next time Linux starts."; }
                else { File.Delete(GpuSmoothOffFlagPath); SettingsMsg.Text = "Smooth graphics on: Linux goes on while the GPU draws (GPU screen modes only). Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void GpuThreadButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (GpuThreadOn) { File.WriteAllText(GpuThreadOffFlagPath, "off"); SettingsMsg.Text = "Graphics thread turned off: network, clock and input wait for the pictures, as in 1.2.106 and older. Used the next time Linux starts."; }
                else { File.Delete(GpuThreadOffFlagPath); SettingsMsg.Text = "Graphics thread on: the pictures are drawn beside everything else, so web pages load faster (GPU screen modes only). Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void DirectButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (DirectOn) { File.WriteAllText(DirectOffFlagPath, "off"); SettingsMsg.Text = "Direct translation turned off: the way of 1.2.104 and older. Used the next time Linux starts."; }
                else { File.Delete(DirectOffFlagPath); SettingsMsg.Text = "Direct translation on: programs and web pages start faster (engine QEMU 10.0 Turbo). Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void FastMemButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (FastMemOn && FastMemFailed) { File.Delete(FastMemMarkPath); SettingsMsg.Text = "Fast memory access is tried again the next time Linux starts."; }
                else if (FastMemOn) { File.WriteAllText(FastMemOffFlagPath, "off"); SettingsMsg.Text = "Fast memory access turned off: the way of 1.2.99 and older. Used the next time Linux starts."; }
                else { File.Delete(FastMemOffFlagPath); File.Delete(FastMemMarkPath); SettingsMsg.Text = "Fast memory access on: shorter checks for each memory access (engine QEMU 10.0 Turbo). Used the next time Linux starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void ShaderCacheButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (ShaderCacheOn) { File.WriteAllText(ShaderOffFlagPath, "off"); SettingsMsg.Text = "Shader cache turned off: GPU programs are translated again every time."; }
                else { File.Delete(ShaderOffFlagPath); SettingsMsg.Text = "Shader cache on: GPU programs translated once are saved and reused on the next starts."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void ClearShaderCacheButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                int n = 0; long bytes = 0;
                if (Directory.Exists(ShaderCacheDir))
                {
                    foreach (var f in Directory.GetFiles(ShaderCacheDir)) { try { bytes += new FileInfo(f).Length; File.Delete(f); n++; } catch { } }
                }
                SettingsMsg.Text = "Shader cache cleared: " + n + " saved GPU programs removed (" + (bytes / 1048576) + " MB).";
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not clear the shader cache: " + ex.Message; }
        }

        private void CaptureButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (CaptureOn) { File.Delete(CaptureFlagPath); SettingsMsg.Text = "Capture everything turned off."; }
                else { File.WriteAllText(CaptureFlagPath, "on"); SettingsMsg.Text = "Capture everything on: the next time Linux starts, a crash logger, QEMU's own debug messages and memory readings are saved. This makes Linux a little slower - turn it off for speed tests."; }
            }
            catch (Exception ex) { SettingsMsg.Text = "Could not change this setting: " + ex.Message; }
            RefreshStatus();
        }

        private void SoundButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                if (SoundOn) { File.Delete(SoundFlagPath); SettingsMsg.Text = "Sound turned off."; }
                else { File.WriteAllText(SoundFlagPath, "on"); SettingsMsg.Text = "Sound on (test): Linux gets a sound card (Intel HD Audio) played through the Xbox."; }
            }
            catch (Exception ex) { SLog("Could not change the sound setting: " + ex.Message); }
            RefreshStatus();
        }

        // Sound card for Linux (only when Sound is ON).
        private void AddSound(List<string> extra)
        {
            if (!SoundOn) return;
            extra.AddRange(new string[] { "-audiodev", "xaudio2,id=snd0", "-device", "intel-hda", "-device", "hda-output,audiodev=snd0" });
            Log("Sound: ON (Intel HD Audio, played with XAudio2).");
        }

        private void SharedButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                Directory.CreateDirectory(SharedDir);
                if (SharedOn) { File.Delete(SharedFlagPath); SettingsMsg.Text = "Shared folder turned off."; }
                else
                {
                    File.WriteAllText(SharedFlagPath, "on");
                    SettingsMsg.Text = "Shared folder on: files in LocalState\\shared (" + SharedSizeMb() + " MB now, up to 1950 MB) show up in Linux as a drive labelled SHARED.";
                }
            }
            catch (Exception ex) { SLog("Could not change the shared folder setting: " + ex.Message); }
            RefreshStatus();
        }

        private static long SharedBytes()
        {
            long total = 0;
            try { foreach (var f in new DirectoryInfo(SharedDir).GetFiles("*", SearchOption.AllDirectories)) total += f.Length; } catch { }
            return total;
        }

        private static long SharedSizeMb() { return SharedBytes() / (1024 * 1024); }

        private static long AppLimitMb()
        {
            try { return (long)(MemoryManager.AppMemoryUsageLimit / (1024UL * 1024UL)); } catch { return 0; }
        }

        // ---- Memory test (Settings) ----
        // Maps a big sparse file from the app's storage into memory (qemu.dll does the mapping), touches it in slices and
        // compares "app memory used" before and after, to show whether file-backed memory counts against the app limit.
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_memtest_map", CharSet = CharSet.Unicode)]
        private static extern IntPtr MemTestMap(string path, ulong bytes);
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_memtest_touch")]
        private static extern void MemTestTouch(IntPtr view, ulong fromMb, ulong toMb);
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_memtest_close")]
        private static extern void MemTestClose(IntPtr view);
        [DllImport("qemu.dll", EntryPoint = "qemu_dll_crashlog_install", CharSet = CharSet.Unicode)]
        private static extern int qemu_dll_crashlog_install(string path);

        [DllImport("qemu.dll", EntryPoint = "qemu_dll_memtest_error")]
        private static extern uint MemTestError();

        private bool memTestBusy;

        private async void MemTestButton_Click(object sender, RoutedEventArgs e)
        {
            if (memTestBusy) return;
            memTestBusy = true;
            MemTestButton.IsEnabled = false;
            string result;
            try { result = await Task.Run(() => RunMemTest()); }
            catch (Exception ex) { result = "Memory test could not run: " + ex.GetType().Name + " - " + ex.Message; }
            SLog(result);
            MemTestButton.IsEnabled = true;
            memTestBusy = false;
        }

        private void MemTestProgress(string text)
        {
            var _ = Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () => { try { SettingsMsg.Text = text; } catch { } });
        }

        // Memory test, step 2 of the investigation: Windows refused one big mapping (1 GB+) but allowed 512 MB, and those
        // 512 MB did not show up in "app memory used". Now: stack several 512 MB file mappings (one file each), write to all
        // of them, then ALSO fill normal memory towards the limit. If the app holds more than the limit in total and keeps
        // running, file-backed memory really does not count. Every step is written to the log file first, so a crash still
        // leaves the answer behind.
        [DllImport("api-ms-win-core-memory-l1-1-3.dll", EntryPoint = "CreateFileMappingFromApp", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern IntPtr MtCreateMapping(Microsoft.Win32.SafeHandles.SafeFileHandle file, IntPtr attributes, uint protect, ulong maxSize, string name);
        [DllImport("api-ms-win-core-memory-l1-1-3.dll", EntryPoint = "MapViewOfFileFromApp", SetLastError = true)]
        private static extern IntPtr MtMapView(IntPtr mapping, uint access, ulong offset, UIntPtr size);
        [DllImport("api-ms-win-core-memory-l1-1-0.dll", EntryPoint = "UnmapViewOfFile")]
        private static extern bool MtUnmap(IntPtr view);
        [DllImport("api-ms-win-core-handle-l1-1-0.dll", EntryPoint = "CloseHandle")]
        private static extern bool MtCloseHandle(IntPtr handle);

        private static long UsedMb() { try { return (long)(MemoryManager.AppMemoryUsage / (1024UL * 1024UL)); } catch { return -1; } }

        private void MemTestStep(string text)
        {
            try { File.AppendAllText(LogPath, text + "\n"); } catch { }
            MemTestProgress(text);
        }

        private string RunMemTest()
        {
            const long MB = 1024L * 1024L;
            const long Chunk = 512;
            string dir = ApplicationData.Current.LocalFolder.Path;
            long limitMb = AppLimitMb();
            if (limitMb <= 0) return "Memory test: the app memory limit could not be read, so the test was not run.";
            long freeMb = Math.Max(0, FreeBytes() / MB);
            long maxFileMb = Math.Min(4096, ((freeMb - 768) / Chunk) * Chunk);
            if (maxFileMb < Chunk) return "Memory test needs about 1.3 GB of free storage for the app, and only " + FreeText() + " is free. Free some space and try again.";

            var streams = new List<FileStream>();
            var maps = new List<IntPtr>();
            var views = new List<IntPtr>();
            var normal = new List<IntPtr>();
            var paths = new List<string>();
            long beforeMb = UsedMb(), fileMb = 0, normalMb = 0;
            string fileStop = "", normalStop = "";
            try
            {
                MemTestStep("=== MEMORY TEST 2 (" + DateTime.Now.ToString("HH:mm:ss") + "): limit " + limitMb + " MB, app memory " + beforeMb + " MB, storage free " + freeMb + " MB ===");
                // Phase 1: stack 512 MB file mappings.
                for (int n = 0; fileMb < maxFileMb; n++)
                {
                    string path = Path.Combine(dir, "memtest" + n + ".bin");
                    try { File.Delete(path); } catch { }
                    CreateRawDisk(path, Chunk * MB);
                    paths.Add(path);
                    var fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite);
                    streams.Add(fs);
                    IntPtr map = MtCreateMapping(fs.SafeFileHandle, IntPtr.Zero, 0x04 /* PAGE_READWRITE */, (ulong)(Chunk * MB), null);
                    if (map == IntPtr.Zero) { fileStop = "file piece " + (n + 1) + " refused (making the mapping, error " + Marshal.GetLastWin32Error() + ")"; break; }
                    maps.Add(map);
                    IntPtr view = MtMapView(map, 0x02 /* FILE_MAP_WRITE */, 0, (UIntPtr)(ulong)(Chunk * MB));
                    if (view == IntPtr.Zero) { fileStop = "file piece " + (n + 1) + " refused (mapping it in, error " + Marshal.GetLastWin32Error() + ")"; break; }
                    views.Add(view);
                    MemTestTouch(view, 0, (ulong)Chunk);
                    fileMb += Chunk;
                    MemTestStep("Memory test: file memory " + fileMb + " MB mapped and written, app memory " + UsedMb() + " MB of " + limitMb + " MB");
                }
                long afterFileMb = UsedMb();

                // Phase 2: with the file memory still held, fill normal memory towards the limit (stops 300 MB short).
                const long NormalChunk = 256;
                while (true)
                {
                    long used = UsedMb();
                    if (used + NormalChunk > limitMb - 300) { normalStop = "stopped 300 MB short of the limit, as planned"; break; }
                    IntPtr p;
                    try { p = Marshal.AllocHGlobal((IntPtr)(NormalChunk * MB)); }
                    catch (Exception ex) { normalStop = "Windows refused more normal memory (" + ex.GetType().Name + ")"; break; }
                    normal.Add(p);
                    MemTestTouch(p, 0, (ulong)NormalChunk);
                    normalMb += NormalChunk;
                    MemTestStep("Memory test: + normal memory " + normalMb + " MB, app memory " + UsedMb() + " MB of " + limitMb + " MB");
                }
                long endMb = UsedMb();
                long held = beforeMb + fileMb + normalMb;
                string verdict;
                if (fileMb >= 1024 && held > limitMb)
                    verdict = "RESULT: the app held " + held + " MB in total (" + fileMb + " MB file memory + " + normalMb + " MB normal + " + beforeMb + " MB app), MORE than the " + limitMb
                        + " MB limit, and kept running. File-backed memory does not count, so Linux could get more RAM this way.";
                else if (fileMb < 1024)
                    verdict = "RESULT: only " + fileMb + " MB of file memory could be mapped, so stacking does not give useful extra room.";
                else
                    verdict = "RESULT: file memory seems to count after all: the app held " + held + " MB in total before reaching the limit.";
                string res = "Memory test 2: file memory " + fileMb + " MB (app memory " + beforeMb + " -> " + afterFileMb + " MB)" + (fileStop != "" ? ", " + fileStop : "")
                    + "; then normal memory " + normalMb + " MB (app memory -> " + endMb + " MB of " + limitMb + " MB), " + normalStop + ". " + verdict;
                MemTestStep(res);
                return res;
            }
            catch (Exception ex)
            {
                string res = "Memory test 2 stopped: " + ex.GetType().Name + " - " + ex.Message + " (file memory " + fileMb + " MB, normal " + normalMb + " MB, app memory " + UsedMb() + " MB)";
                MemTestStep(res);
                return res;
            }
            finally
            {
                foreach (var p in normal) { try { Marshal.FreeHGlobal(p); } catch { } }
                foreach (var v in views) { try { MtUnmap(v); } catch { } }
                foreach (var m in maps) { try { MtCloseHandle(m); } catch { } }
                foreach (var f in streams) { try { f.Dispose(); } catch { } }
                foreach (var path in paths) { try { File.Delete(path); } catch { } }
            }
        }

        // Starts Linux from the virtual disk only (no ISO attached).
        private async void BootDiskButton_Click(object sender, RoutedEventArgs e)
        {
            if (!DiskExists(DiskPath))
            {
                ShowLog();
                ResetLog();
                Log("There is no machine yet. Press \"Machine\", then \"+ New machine\".");
                return;
            }
            if (OldQcow2Refused()) return;
            if (NothingToStart(DiskPath) && !await StartWithoutLoader()) return;
            if (!await ConfirmDiscardState()) return;
            var extra = new List<string>();
            AddDisk(extra, DiskPath, 0, true);
            extra.AddRange(new string[] { "-boot", "order=c" });
            AddMedia(extra);
            AddShared(extra);
            AddNetwork(extra);
            AddPointer(extra);
            AddSound(extra);
            StartVm("START " + MachineTitle() + " FROM DISK (virtual RAM " + VmRamMb + " MB, app limit " + AppLimitMb() + " MB)", VmRamMb.ToString(), extra.ToArray());
        }

        // The first 440 bytes of a disk are the program that starts the system on it. With nothing there the BIOS hangs with
        // "Booting from Hard Disk..." and a blinking cursor: nothing is installed yet, or the installer left out the boot loader.
        private static bool NothingToStart(string path)
        {
            try
            {
                var b = new byte[4096];
                int n = 0, got;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    while (n < b.Length && (got = fs.Read(b, n, b.Length - n)) > 0) n += got;
                if (n < 512) return false;
                for (int i = 0; i < 440; i++) if (b[i] != 0) return false;
                return true;
            }
            catch { return false; }
        }

        private async Task<bool> StartWithoutLoader()
        {
            string t = MachineTitle();
            var dlg = new ContentDialog
            {
                Title = t + " has nothing to start yet",
                Content = new TextBlock { Text = "There is no boot loader on its disk. Either no system is installed yet, or the boot loader (GRUB) was turned off in the installer.\n\nPress Cancel, then \"Machine\" and \"Boot from ISO\", and install the system. Leave the option to install GRUB turned on.", TextWrapping = TextWrapping.Wrap },
                PrimaryButtonText = "Start it anyway",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Close
            };
            try { return await dlg.ShowAsync() == ContentDialogResult.Primary; } catch { return true; }
        }

        private static string MachineTitle() { Machine m = ChosenMachine(); return m == null ? VmName : m.Title; }

        // Starts the chosen machine from an ISO file. Its disk is attached too, so the installer can use it.
        private async void BootIso(Machine m, FileInfo iso)
        {
            List<Machine> all = Machines();
            Machine now = all.Find(x => x.Slot == m.Slot);
            if (now != null && now.Iso != iso.Name) { now.Iso = iso.Name; SaveMachines(all); }
            if (OldQcow2Refused()) return;
            if (!await ConfirmDiscardState()) return;
            var extra = new List<string>();
            bool haveDisk = DiskExists(DiskPath);
            if (haveDisk) AddDisk(extra, DiskPath, 0, false);
            if (haveDisk) AddMedia(extra);
            // After a restart (the last question of most installers) the disk comes first, and the ISO file only if the disk is empty.
            extra.AddRange(new string[] { "-cdrom", iso.FullName, "-boot", "once=d,order=cd,menu=on" });
            AddShared(extra);
            AddNetwork(extra);
            AddPointer(extra);
            AddSound(extra);
            StartVm("BOOT " + MachineTitle() + " FROM ISO (" + iso.Name + ", virtual RAM " + VmRamMb + " MB, app limit " + AppLimitMb() + " MB" + (haveDisk ? ", with disk " + VmName : "") + ")",
                VmRamMb.ToString(), extra.ToArray());
        }

        // Gives the virtual PC a network card (virtio) behind QEMU's built-in NAT.
        // Inside Linux it appears as eth0/ens3 with address 10.0.2.15, gateway 10.0.2.2, DNS 10.0.2.3.
        // The virtual PC gets a pointer that knows absolute positions (a tablet),
        // so the Xbox arrow and Debian's arrow stay together.
        // Attaches a disk file either as an old IDE drive or as a faster virtio drive (see Disk type in Settings).
        private void AddDisk(List<string> extra, string path, int index, bool bootFirst)
        {
            int mode = VmDiskMode;
            if (mode == 0)
            {
                extra.AddRange(new string[] { "-drive", "file=" + path + "," + DiskFormat(path) + ",if=ide,index=" + index });
                return;
            }
            string id = "hd" + index;
            string cache = mode == 2 ? "unsafe" : "writeback";
            extra.AddRange(new string[] { "-drive", "file=" + path + "," + DiskFormat(path) + ",if=none,id=" + id + ",cache=" + cache + ",discard=unmap" });
            // A separate disk thread (iothread), so disk work never holds up QEMU's main loop (screen, GPU, input).
            if (!extra.Contains("iothread,id=io0")) extra.AddRange(new string[] { "-object", "iothread,id=io0" });
            // A serial number gives the disk a stable /dev/disk/by-id/virtio-VM1 (etc.) name in Linux; some installers (MiniOS) require one.
            extra.AddRange(new string[] { "-device", "virtio-blk-pci,drive=" + id + ",serial=" + (index == 0 ? VmName : VmName + "-STORAGE") + ",iothread=io0" + (bootFirst ? ",bootindex=0" : "") });
        }

        // All usable disks are raw. (1.2.73 made qcow2 disks, which crash QEMU on the Xbox; those are refused before starting.)
        private static string DiskFormat(string path)
        {
            return "format=raw";
        }

        private bool OldQcow2Refused()
        {
            if (!DiskExists(DiskPath) || Qcow2Size(DiskPath) <= 0) return false;
            ShowLog();
            ResetLog();
            Log(MachineTitle() + " was made by version 1.2.73 (qcow2 type), and that type crashes QEMU on the Xbox, so Linux was not started.");
            Log("Fix: press \"Machine\", then \"Delete\", and make a new machine.");
            return true;
        }

        private void AddMedia(List<string> extra)
        {
            if (File.Exists(MediaPath)) AddDisk(extra, MediaPath, 1, false);
        }

        private void AddPointer(List<string> extra)
        {
            if (MouseOn) extra.AddRange(new string[] { "-device", "virtio-tablet-pci" });
        }

        private void AddNetwork(List<string> extra)
        {
            // romfile= (empty) because the network card's boot ROM file is not packaged and is not needed here.
            // addr=0x10: a fixed slot, so Linux always names the card ens16 (it no longer changes when disks are added).
            if (!NetOn) return;
            string nd = "user,id=n0";
            if (PcOn)
            {
                nd += ",hostfwd=tcp::2222-:22";
                Log("PC access: port 2222 on this Xbox goes to port 22 (SSH) inside Linux.");
            }
            extra.AddRange(new string[] { "-netdev", nd, "-device", "virtio-net-pci,netdev=n0,romfile=,addr=0x10" });
        }

        // Shared folder: QEMU's "vvfat" shows the folder as a read-only FAT disk (label SHARED).
        private void AddShared(List<string> extra)
        {
            if (!SharedOn) return;
            try
            {
                Directory.CreateDirectory(SharedDir);
                long bytes = SharedBytes();
                if (bytes > SharedMaxBytes)
                {
                    Log("Shared folder NOT attached: it holds " + (bytes / (1024 * 1024)) + " MB, the limit is 1950 MB. Remove some files.");
                    return;
                }
                string dir = SharedDir.Replace(",", ",,");
                string big = bytes > SharedSmallBytes ? ",big=on" : "";
                extra.AddRange(new string[] { "-drive", "if=none,id=sh0,driver=vvfat,dir=" + dir + ",label=SHARED,readonly=on" + big,
                                              "-device", "virtio-blk-pci,drive=sh0,serial=SHARED" });
                Log("Shared folder attached (" + (bytes / (1024 * 1024)) + " MB, read-only). In Linux: sudo mount -o ro LABEL=SHARED /mnt/shared");
            }
            catch (Exception ex) { Log("Shared folder NOT attached: " + ex.Message); }
        }

        private void StartVm(string title, string memoryMb, string[] extra)
        {
            ShowLog();
            ResetLog();
            Log("=== " + title + " ===");
            if (_qemuUsed)
            {
                Log("QEMU has already run once in this app session. Close the app and open it again to start the virtual PC again.");
                return;
            }
            _qemuUsed = true;
            _vmDev = InDev(DiskPath);
            Log("Storage: the machine is on the " + AreaName(_vmDev) + "; App storage " + AreaText(false) + " free" + (DevOk ? ", Dev storage " + AreaText(true) + " free" : ", Dev storage not used: " + _devWhy));
            DisableQemuButtons();
            InitVm();

            string biosDir = Path.Combine(Windows.ApplicationModel.Package.Current.InstalledLocation.Path, "pc-bios");
            try
            {
                // an engine from another QEMU version brings its own firmware folder
                var eng = CurrentEngine;
                if (eng != null && eng[2] != "" && Directory.Exists(Path.Combine(InstallDir, eng[2]))) biosDir = Path.Combine(InstallDir, eng[2]);
            }
            catch { }
            try { File.Delete(QemuOutPath); } catch { }

            var list = new List<string>();
            list.AddRange(new string[] {
                "qemu-system-x86_64",
                "-L", biosDir,
                "-M", HpetOn ? "pc,usb=off" : "pc,usb=off,hpet=off",
                "-accel", "tcg,thread=" + (VmCpus > 1 ? "multi" : "single") + ",tb-size=" + VmTbMb,
                "-cpu", VmCpuModel + (CpuTuneOn ? CpuTuneSuffix : ""),
                "-smp", VmCpus.ToString(),
                "-m", memoryMb,
                "-nodefaults",
                "-monitor", "none", "-serial", "none"
            });
            // "GPU": virtual graphics card (Virgl) drawn by the Xbox GPU through ANGLE (Direct3D 11). Everything else keeps the plain card.
            if (VmScreen.StartsWith("GPU"))
            {
                string dev = "virtio-vga-gl";
                if (VmGpuRes != "Auto")
                {
                    string[] r = VmGpuRes.Split('x');
                    dev += ",edid=on,xres=" + r[0] + ",yres=" + r[1];   // offered to Linux as its preferred resolution
                }
                list.AddRange(new string[] { "-display", "egl-headless,gl=es", "-device", dev });
            }
            else list.AddRange(new string[] { "-display", "none" });
            bool fastScreen = !VmScreen.StartsWith("GPU") && FastScreenOn;
            if (VmScreen.StartsWith("GPU")) { }
            else if (VmScreen == "Auto" && !fastScreen) list.AddRange(new string[] { "-vga", "std" });
            else
            {
                // Auto: the shape of the TV (it is only what Linux is offered first; other sizes can be chosen in Linux)
                string[] wh = (VmScreen == "Auto" ? "1280x720" : VmScreen).Split('x');
                list.AddRange(new string[] { "-device", (fastScreen ? "virtio-vga" : "VGA") + ",edid=on,xres=" + wh[0] + ",yres=" + wh[1] });
            }
            list.AddRange(extra);
            if (CaptureOn)
            {
                // QEMU's own debug messages go to a file; only the quiet, useful categories (wrong things the guest did, unsupported features).
                try { File.Delete(QemuDebugPath); } catch { }
                list.AddRange(new string[] { "-D", QemuDebugPath, "-d", "guest_errors,unimp" });
                try { File.Delete(CrashLogPath); } catch { }
                try { Log("Capture everything: crash logger " + (qemu_dll_crashlog_install(CrashLogPath) == 1 ? "on" : "could not start") + "; QEMU debug file LocalState\\qemu-debug.txt"); } catch (Exception ex) { Log("Capture everything: crash logger not available: " + ex.Message); }
                try
                {
                    var v = Windows.ApplicationModel.Package.Current.Id.Version;
                    Log("Capture: app " + v.Major + "." + v.Minor + "." + v.Build + "." + v.Revision + "; settings: " + SpeedText + "; RAM " + VmRamMb + " MB; network " + (NetOn ? "on" : "off") + ", sound " + (SoundOn ? "on" : "off") + ", shared " + (SharedOn ? "on" : "off") + ", PC access " + (PcOn ? "on" : "off"));
                    Log("Capture: memory " + (Windows.System.MemoryManager.AppMemoryUsage / 1048576) + " MB used of " + (Windows.System.MemoryManager.AppMemoryUsageLimit / 1048576) + " MB");
                }
                catch { }
            }
            string[] args = list.ToArray();
            string[] savedArgs = (string[])args.Clone();
            for (int i = 0; i < savedArgs.Length; i++) if (savedArgs[i] == biosDir) savedArgs[i] = "{BIOS}";
            _curArgs = savedArgs;
            if (_resumeArgs != null)
            {
                // Remember the ORIGINAL arguments (without -incoming), so saving again after a resume stores the full list with the disks.
                _curArgs = new string[_resumeArgs.Length - 2];
                Array.Copy(_resumeArgs, _curArgs, _curArgs.Length);
                args = _resumeArgs;
                for (int i = 0; i < args.Length; i++) if (args[i] == "{BIOS}") args[i] = biosDir;
                _resumeArgs = null;
            }

            IntPtr outp = Marshal.StringToHGlobalAnsi(QemuOutPath);
            IntPtr argv = Marshal.AllocHGlobal(IntPtr.Size * (args.Length + 1));
            for (int i = 0; i < args.Length; i++)
                Marshal.WriteIntPtr(argv, i * IntPtr.Size, Marshal.StringToHGlobalAnsi(args[i]));
            Marshal.WriteIntPtr(argv, args.Length * IntPtr.Size, IntPtr.Zero);

            // Written to disk right now, so it survives a crash. Removed again when the run ends normally.
            string cmd = string.Join(" ", args);
            try { File.Delete(CrashPath); } catch { }
            try { File.WriteAllText(FlagPath, title + "\nCommand: " + cmd + "\nStarted: " + DateTime.Now.ToString("HH:mm:ss") + "\n"); } catch { }
            Log("Command: " + cmd);
            Log("Step 1: handing over to QEMU...");
            // GPU direct and Fast screen: the engine shows the picture in VmPanel itself; the normal picture (VmImage) is only
            // used until then.
            _directCount = 0;
            _framesAfterDirect = 0;
            try
            {
                if (VmScreen.StartsWith("GPU direct") || fastScreen)
                {
                    if (_panelPtr == IntPtr.Zero) _panelPtr = Marshal.GetIUnknownForObject(VmPanel);
                    qemu_dll_set_panel(_panelPtr);
                    // The screen buffer is made in real pixels (panel size x the Xbox display scale).
                    VmGrid.Visibility = Visibility.Visible;
                    VmGrid.UpdateLayout();
                    double pw = VmPanel.ActualWidth, ph = VmPanel.ActualHeight;
                    float sx = VmPanel.CompositionScaleX, sy = VmPanel.CompositionScaleY;
                    if (pw < 16 || ph < 16) { pw = Window.Current.Bounds.Width; ph = Window.Current.Bounds.Height; }
                    qemu_dll_set_panel_size((int)Math.Round(pw * sx), (int)Math.Round(ph * sy), sx, sy);
                    _panelAttached = false; _attachResult = 0;
                    Log((fastScreen ? "Fast screen" : "GPU direct") + ": panel " + (int)pw + "x" + (int)ph + " at scale " + sx.ToString("F2") + " = " + (int)Math.Round(pw * sx) + "x" + (int)Math.Round(ph * sy) + " pixels");
                    if (!fastScreen) Log("GPU direct: the picture goes straight to the screen once Linux's desktop starts.");
                }
                else qemu_dll_set_panel(IntPtr.Zero);
            }
            catch (Exception ex) { Log("Direct picture not available: " + ex.Message); }
            try
            {
                SetEnvVar("UWP_FAST_SCREEN", fastScreen ? "1" : null);
                SetEnvVar("UWP_PIN_CPUS", PinOn ? "1" : null);
                SetEnvVar("UWP_GPU_TIMING", CaptureOn ? "1" : null);
                SetEnvVar("UWP_GPU_SMOOTH", GpuSmoothOn ? "1" : "0");
                SetEnvVar("UWP_GPU_THREAD", GpuThreadOn ? "1" : "0");
                SetEnvVar("UWP_GUEST_GL3", Gl3On ? "1" : "0");
                // How much graphics memory games see. Without a number Wine tells them 1024 MB, and a game of about 2010 that
                // fills it needs more than the Xbox gives the app. 600 MB: the app, the engine's tables and the graphics library.
                long limitMb = AppLimitMb(), videoMb = (limitMb - VmRamMb - VmTbMb - 600) * 7 / 10 / 128 * 128;
                SetEnvVar("UWP_VIDEO_MB", limitMb > 0 ? Math.Max(256, Math.Min(1024, videoMb)).ToString() : null);
                SetEnvVar("UWP_GPU_VIDEO", VideoOn ? "1" : "0");
                SetEnvVar("UWP_FLAT", FastMemOn ? null : "0");
                SetEnvVar("UWP_DIRECT", DirectOn ? null : "0");
                SetEnvVar("UWP_FLAT_MARK", FastMemMarkPath);
                if (ShaderCacheOn) { Directory.CreateDirectory(ShaderCacheDir); SetEnvVar("UWP_SHADER_CACHE", ShaderCacheDir); }
                else SetEnvVar("UWP_SHADER_CACHE", null);
                {
                    var ce = CurrentEngine;
                    bool use = CodeStoreOn && ce != null && ce[0] == "qemu_turbo";
                    long free = 0;
                    try { free = FreeBytes(); } catch { }
                    if (use && CodeStoreMb == 0 && free > 0 && free < 1024L * 1024 * 1024)
                    {
                        use = false;
                        Log("Faster starts: not used, less than 1 GB of storage is free for the app.");
                    }
                    SetEnvVar("UWP_TB_STORE", use ? CodeStorePath : null);
                    if (use) Log("Faster starts: " + (CodeStoreMb > 0 ? CodeStoreMb + " MB of translated code saved so far." : "nothing saved yet, from the next start on it is used."));
                }
                int saved = 0;
                try { if (Directory.Exists(ShaderCacheDir)) saved = Directory.GetFiles(ShaderCacheDir, "*.bin").Length; } catch { }
                Log("Switches: " + SwitchText() + (ShaderCacheOn ? " (" + saved + " GPU programs saved so far)" : ""));
                Log("Engine: " + EngineText());
            }
            catch (Exception ex) { Log("Could not apply the switches: " + ex.Message); }
            _vmStartedAt = DateTime.Now; _peakMemMb = 0; _notedMemMb = 0;
            try { SetEnvVar("UWP_ANGLE_SUFFIX", VmScreen.Contains("new ANGLE") ? "_new" : null); } catch (Exception ex) { Log("Could not choose the ANGLE files: " + ex.Message); }

            if (_frameBuf == null) _frameBuf = new byte[2560 * 1600 * 4];   // must match MAX_W x MAX_H in native/uwp_display.c
            _frameSeq = 0;
            _bitmap = null;
            _gotFrame = false;
            _stopAsked = false;
            _safeStop = false;
            _mouseButtons = 0;
            _vmDone = false;
            _vmResult = -999;
            _tablet = MouseOn;
            SetDrawPointer(!_tablet, true);
            PadResetState(); _padActive = PadOn;
            _havePos = false; _havePosX = false; _gotCore = false; _gotRawMouse = false;
            _debugOn = false; VmDebug.Visibility = _debugOn ? Visibility.Visible : Visibility.Collapsed;

            bool gpuMode = VmScreen.StartsWith("GPU");
            _vmThread = new Thread(() =>
            {
                try { File.AppendAllText(LogPath, "Step 2: QEMU thread started\n"); } catch { }
                // This thread becomes QEMU's main loop, which does all the GPU work. In GPU mode it goes ahead of the
                // virtual CPU threads, so graphics do not wait behind them.
                // From 1.2.61 the virtual CPU threads run at AboveNormal (patch_qemu_speed.py), so the main loop is
                // AboveNormal too (never behind them), and Highest in GPU mode (graphics first).
                {
                    try { Thread.CurrentThread.Priority = gpuMode ? ThreadPriority.Highest : ThreadPriority.AboveNormal; File.AppendAllText(LogPath, "QEMU main loop priority set to " + (gpuMode ? "Highest (GPU mode)" : "AboveNormal") + "\n"); }
                    catch (Exception ex) { try { File.AppendAllText(LogPath, "Could not raise the main loop priority: " + ex.Message + "\n"); } catch { } }
                }
                try { _vmResult = qemu_dll_main(outp, args.Length, argv); }
                catch (Exception ex) { _vmResult = -998; try { File.AppendAllText(LogPath, "QEMU call threw: " + ex.GetType().Name + ": " + ex.Message + "\n"); } catch { } }
                try { File.AppendAllText(LogPath, "Step 3: QEMU returned code " + _vmResult + "\n"); } catch { }
                _vmDone = true;
            }, 16 * 1024 * 1024);

            VmImage.Source = null;
            VmImage.Visibility = Visibility.Visible;
            VmStatus.Text = "Starting the virtual PC...";
            MainGrid.Visibility = Visibility.Collapsed;
            CreditBox.Visibility = Visibility.Collapsed;
            VmGrid.Visibility = Visibility.Visible;
            _vmActive = true;
            if (!MouseOn) HideCursor();   // the Xbox arrow stays visible on purpose
            _vmThread.Start();
            if (_vmTimer != null) _vmTimer.Start();
            if (_resuming) WatchResume();
        }


        // ---- save state / resume state ----
        // One saved state at a time. It only matches the disk as it was at that moment,
        // so starting from the disk (or an ISO) throws it away, and resuming uses it up.
        private string[] _curArgs;
        private string[] _resumeArgs;
        private bool _resuming;
        private bool _saving;
        private volatile bool _saveOk;

        private static string StatePath { get { return StateFile(VmSlot, ".bin"); } }
        private static string StateArgsPath { get { return StateFile(VmSlot, ".args"); } }
        private static string StateInfoPath { get { return StateFile(VmSlot, ".info"); } }

        private static string DiskStamp()
        {
            var sb = new StringBuilder();
            foreach (string p in new string[] { DiskPath, MediaPath })
            {
                try
                {
                    if (File.Exists(p)) { var fi = new FileInfo(p); sb.Append(fi.Length).Append('/').Append(fi.LastWriteTimeUtc.Ticks); }
                    else sb.Append("none");
                }
                catch { sb.Append("?"); }
                sb.Append(';');
            }
            return sb.ToString();
        }

        private static string AppVersionText()
        {
            var v = Windows.ApplicationModel.Package.Current.Id.Version;
            return v.Major + "." + v.Minor + "." + v.Build + "." + v.Revision;
        }

        // info file lines: 0 = app version, 1 = disk stamp, 2 = time saved
        private static string[] StateInfo()
        {
            try { return File.ReadAllLines(StateInfoPath); } catch { return null; }
        }

        private static bool StateValid()
        {
            try
            {
                if (!File.Exists(StatePath) || !File.Exists(StateArgsPath)) return false;
                string[] info = StateInfo();
                if (info == null || info.Length < 3) return false;
                return info[0] == AppVersionText() && info[1] == DiskStamp();
            }
            catch { return false; }
        }

        private static string StateWhen()
        {
            string[] info = StateInfo();
            return info != null && info.Length >= 3 ? info[2] : "?";
        }

        private static void DeleteState()
        {
            try { File.Delete(StatePath); } catch { }
            try { File.Delete(StateArgsPath); } catch { }
            try { File.Delete(StateInfoPath); } catch { }
        }

        private async System.Threading.Tasks.Task<bool> ConfirmDiscardState()
        {
            // Only ask when there is a saved state that could really be resumed. Leftover scraps are removed quietly.
            if (!StateValid()) { DeleteState(); return true; }
            var dlg = new ContentDialog
            {
                Title = "Throw away the saved state?",
                Content = "Starting Linux from the disk replaces your saved state. The saved state cannot be used afterwards.",
                PrimaryButtonText = "Start and discard it",
                CloseButtonText = "Cancel"
            };
            ContentDialogResult r = ContentDialogResult.None;
            try { r = await dlg.ShowAsync(); } catch { return false; }
            if (r != ContentDialogResult.Primary) return false;
            DeleteState();
            RefreshStatus();
            return true;
        }

        private string Hmp(string cmd, int timeoutMs)
        {
            var sb = new StringBuilder(8192);
            int rc = qemu_dll_hmp(cmd, sb, sb.Capacity, timeoutMs);
            try { File.AppendAllText(LogPath, "> " + cmd + " => " + (rc == 0 ? sb.ToString().Trim() : "(timed out)") + "\n"); } catch { }
            return rc == 0 ? sb.ToString() : null;
        }

        private async void SaveState()
        {
            if (_saving || _stopAsked || !_vmActive || !_gotFrame || _resuming) { if (_resuming) ShowVmNote("Wait until the virtual PC has finished loading"); return; }
            if (_curArgs == null) return;
            // The GPU screens (virgl) cannot be saved by QEMU ("virgl is not yet migratable"). Say so instead of freezing.
            if (Array.Exists(_curArgs, a => a.Contains("virtio-vga-gl")))
            {
                try { File.AppendAllText(LogPath, "Save state refused: not possible with a GPU screen mode.\n"); } catch { }
                ShowVmNote("Save state does not work in GPU screen modes. Pick a normal screen size in Settings to use it.");
                return;
            }
            _saving = true;
            VmStatus.Text = "Saving the state... please wait. The picture will freeze.";
            string path = StatePath;
            string result = null;
            await System.Threading.Tasks.Task.Run(() =>
            {
                try
                {
                    DeleteState();
                    if (Hmp("stop", 20000) == null) { result = "could not pause the virtual PC"; return; }
                    string mr = Hmp("migrate -d file:" + path, 20000);
                    if (mr == null) { result = "QEMU did not answer"; Hmp("cont", 5000); return; }
                    if (mr.Contains("Error")) { result = "QEMU refused: " + mr.Trim(); Hmp("cont", 5000); return; }
                    DateTime t0 = DateTime.UtcNow;
                    int noStatus = 0;
                    while (true)
                    {
                        System.Threading.Thread.Sleep(400);
                        string st = Hmp("info migrate", 10000);
                        if (st == null) { result = "QEMU stopped answering"; return; }
                        if (st.Contains("Migration status: completed")) break;
                        // No save running at all (it was refused): stop asking and carry on.
                        if (!st.Contains("Migration status") && ++noStatus >= 5) { result = "QEMU did not start saving: " + st.Replace("\r", " ").Replace("\n", " ").Trim(); Hmp("cont", 5000); return; }
                        if (st.Contains("Migration status: failed") || st.Contains("Migration status: cancelled"))
                        {
                            result = "QEMU reported: " + st.Replace("\r", " ").Replace("\n", " ");
                            Hmp("cont", 5000);
                            return;
                        }
                        if ((DateTime.UtcNow - t0).TotalSeconds > 300) { result = "it took longer than 5 minutes"; Hmp("cont", 5000); return; }
                    }
                    File.WriteAllLines(StateArgsPath, _curArgs);
                }
                catch (Exception ex) { result = ex.GetType().Name + ": " + ex.Message; }
            });
            if (result != null)
            {
                DeleteState();
                _saving = false;
                VmStatus.Text = "Saving failed: " + result;
                await System.Threading.Tasks.Task.Delay(12000);
                if (!_stopAsked) VmStatus.Text = "";
                return;
            }
            _saveOk = true;
            VmStatus.Text = "State saved. Returning to the menu...";
            StopVm();
        }

        // Runs after QEMU has closed, so the disk files are final.
        private void FinishSave()
        {
            _saveOk = false;
            _saving = false;
            try
            {
                File.WriteAllLines(StateInfoPath, new string[] { AppVersionText(), DiskStamp(), DateTime.Now.ToString("d MMM HH:mm") });
                Log("STATE SAVED (" + (new FileInfo(StatePath).Length / (1024 * 1024)) + " MB). Use \"Resume saved state\" in the menu to continue exactly here.");
            }
            catch (Exception ex) { Log("Could not finish saving the state: " + ex.Message); DeleteState(); }
        }

        private void ResumeButton_Click(object sender, RoutedEventArgs e)
        {
            if (!StateValid())
            {
                ResetLog();
                Log("There is no usable saved state (it is only valid for the same app version and an unchanged disk).");
                RefreshStatus();
                return;
            }
            string[] a;
            try { a = File.ReadAllLines(StateArgsPath); }
            catch (Exception ex) { ResetLog(); Log("Could not read the saved state: " + ex.Message); return; }
            var list = new List<string>(a);
            list.Add("-incoming");
            list.Add("file:" + StatePath);
            _resumeArgs = list.ToArray();
            _resuming = true;
            StartVm("RESUME SAVED STATE (saved " + StateWhen() + ")", VmRamMb.ToString(), new string[0]);
            if (_resumeArgs != null) { _resumeArgs = null; _resuming = false; }
        }

        // Once QEMU says it is running again the state is loaded; from then on the disk changes, so the state is used up.
        private async void WatchResume()
        {
            VmStatus.Text = "Loading the saved state...";
            bool ok = false;
            DateTime t0 = DateTime.UtcNow;
            while (_vmActive && !_vmDone && (DateTime.UtcNow - t0).TotalSeconds < 300)
            {
                await System.Threading.Tasks.Task.Delay(1000);
                // QEMU must be fully started before we talk to it, or it crashes. The first picture means it is.
                if (!_gotFrame || (DateTime.UtcNow - t0).TotalSeconds < 6) continue;
                string st = null;
                try { st = await System.Threading.Tasks.Task.Run(() => Hmp("info status", 5000)); } catch { }
                if (st != null && st.Contains("running") && !st.Contains("paused")) { ok = true; break; }
                // The state was saved while paused, so QEMU loads it paused too. Once loading is done, tell it to carry on.
                if (st != null && st.Contains("paused") && !st.Contains("inmigrate"))
                    await System.Threading.Tasks.Task.Run(() => Hmp("cont", 10000));
            }
            if (ok)
            {
                DeleteState();
                _resuming = false;
                VmStatus.Text = "";
                Log("Saved state loaded and used up.");
            }
            else _resuming = false;
        }

        // ---- Keys that Linux's kernel listens to even if the desktop hangs ("magic SysRq") ----

        // The person still holds Ctrl, Alt and Shift: Linux should not see them.
        private static void ReleaseModifiers()
        {
            foreach (int n in new[] { 0x1D, 0x38, 0x2A, 0x9D, 0xB8, 0x36 }) qemu_dll_key(n, 0);
        }

        // Ctrl + Alt + Shift + Q: Linux writes its files to the disk (S), makes the disk read-only (U) and switches itself
        // off (O). If that does not work, or if the keys are pressed again, the virtual PC stops at once.
        private async void SafeStop()
        {
            if (_stopAsked) return;
            if (_safeStop || !_gotFrame || _saving || _resuming) { StopVm(); return; }
            _safeStop = true;
            VmStatus.Text = "Linux saves its files and switches off... (press the keys again to stop at once)";
            Log("Stop: Linux was asked to save its files and to switch off.");
            ReleaseModifiers();
            await System.Threading.Tasks.Task.Run(() =>
            {
                foreach (string k in new[] { "s", "u", "o" })
                {
                    if (_vmDone || _stopAsked) return;
                    try { if (Hmp("sendkey alt-sysrq-" + k, 3000) == null) return; } catch { return; }
                    System.Threading.Thread.Sleep(k == "s" ? 1000 : k == "u" ? 1200 : 0);
                }
                for (int i = 0; i < 70 && !_vmDone && !_stopAsked; i++) System.Threading.Thread.Sleep(100);
            });
            if (!_vmDone) StopVm();
        }

        // Ctrl + Alt + Shift + K: Linux ends everything on the current screen, also a program that hangs. The login screen comes back.
        private async void RestartDesktop()
        {
            if (_stopAsked || _safeStop || !_gotFrame || _saving || _resuming) return;
            ReleaseModifiers();
            ShowVmNote("The desktop starts again...");
            await System.Threading.Tasks.Task.Run(() => { try { Hmp("sendkey alt-sysrq-k", 3000); } catch { } });
        }

        // Ctrl + Alt + Shift + E, pressed twice: takes the ISO file out of the virtual drive and restarts, so that the system
        // on the disk starts. For installers that end with "remove the installation medium".
        private DateTime _ejectAsked;
        private bool _ejecting;
        private async void EjectIso()
        {
            if (_ejecting || _stopAsked || _safeStop || !_gotFrame || _saving || _resuming) return;
            if (_curArgs == null || Array.IndexOf(_curArgs, "-cdrom") < 0) { ShowVmNote("There is no ISO file in the drive."); return; }
            if ((DateTime.UtcNow - _ejectAsked).TotalSeconds > 10)
            {
                _ejectAsked = DateTime.UtcNow;
                ShowVmNote("Is the installation finished? Then press Ctrl + Alt + Shift + E again:\nthe ISO file is taken out and the installed system starts.", 9000);
                return;
            }
            _ejecting = true;
            ReleaseModifiers();
            ShowVmNote("The ISO file is taken out, and the virtual PC restarts...\nThe old picture can stay for a moment.", 15000);
            string said = await System.Threading.Tasks.Task.Run(() =>
            {
                try
                {
                    // Linux writes its files to the disk first
                    foreach (string k in new[] { "s", "u" })
                    {
                        if (Hmp("sendkey alt-sysrq-" + k, 3000) == null) return "QEMU does not answer";
                        System.Threading.Thread.Sleep(1500);
                    }
                    string r = Hmp("eject -f ide1-cd0", 5000);
                    if (r == null) return "QEMU does not answer";
                    if (r.Trim().Length > 0) return r.Trim();
                    return Hmp("system_reset", 5000) == null ? "QEMU does not answer" : null;
                }
                catch (Exception ex) { return ex.Message; }
            });
            _ejecting = false;
            _ejectAsked = DateTime.MinValue;
            Log(said == null ? "The ISO file was taken out and the virtual PC restarted." : "The ISO file could not be taken out: " + said);
            if (said != null) ShowVmNote("The ISO file could not be taken out: " + said);
        }

        // Ctrl + Alt + Shift + B: two tones straight to the Xbox, not through Linux. If they can be heard, the Xbox plays sound.
        private void SoundTest()
        {
            if (!SoundOn) { ShowVmNote("Sound is off. Turn it on in Settings (button Sound), then start Linux again."); return; }
            ShowVmNote("Sound test: you should hear two tones now.");
            try { qemu_dll_sound_test(); } catch (Exception ex) { Log("Sound test: " + ex.Message); }
        }

        private void StopVm()
        {
            if (_stopAsked) return;
            _stopAsked = true;
            _stopAskedAt = DateTime.UtcNow;
            VmStatus.Text = "Stopping the virtual PC...";
            try { qemu_dll_stop(); } catch { }
        }

        private void EndVm()
        {
            if (!_vmActive) return;
            _vmActive = false;
            try { File.Delete(FlagPath); } catch { }
            if (_saveOk) FinishSave();
            if (_vmTimer != null) _vmTimer.Stop();
            ShowCursor();
            VmGrid.Visibility = Visibility.Collapsed;
            MainGrid.Visibility = Visibility.Visible;
            CreditBox.Visibility = Visibility.Visible;
            VmStatus.Text = "";
            FocusFirstButton();
            Log("");
            if (_vmDone) Log("The virtual PC stopped, code " + _vmResult + ". The app is still open.");
            else Log("The virtual PC did not stop within 15 s. Close the app and open it again.");
            if (!_gotFrame) Log("Note: no picture was ever received from the virtual screen.");
            try
            {
                var ran = DateTime.Now - _vmStartedAt;
                Log("Run summary: " + SwitchText() + "; " + SpeedText + "; RAM " + VmRamMb + " MB; ran " + (int)ran.TotalMinutes + " min " + ran.Seconds + " s; peak app memory " + _peakMemMb + " MB of " + AppLimitMb() + " MB");
            }
            catch { }
            Log("--- QEMU messages ---");
            try { Log(ReadSharedText(QemuOutPath)); } catch (Exception ex) { Log("(none: " + ex.Message + ")"); }
            Log("--- end ---");
            if (_panelPtr != IntPtr.Zero) Log("Direct picture: screen buffer attached to the panel: " + (_panelAttached ? "yes" : "no (code " + _attachResult + ")"));
            if (_panelPtr != IntPtr.Zero) Log("Direct picture: " + _directCount + " pictures went straight to the screen; " + _framesAfterDirect + " normal pictures arrived after that (ignored).");
            Log("Input seen by the app: " + _dbgKeysSent + " key presses, " + _dbgMouse + " raw mouse moves, " + _dbgPtr + " window pointer moves, " + _dbgXaml + " page pointer moves (last type " + _dbgType + ").");
            Log("Restarting the app so Linux can be started again...");
            RestartAppSoon();
        }

        // QEMU can only run once per app start, so the app restarts itself when the virtual PC stops.
        private async void RestartAppSoon()
        {
            try
            {
                await System.Threading.Tasks.Task.Delay(2500);
                var r = await Windows.ApplicationModel.Core.CoreApplication.RequestRestartAsync("");
                if (r != Windows.ApplicationModel.Core.AppRestartFailureReason.RestartPending)
                    Log("The app could not restart itself (" + r + "). Close it and open it again to start Linux once more.");
            }
            catch (Exception ex)
            {
                Log("The app could not restart itself (" + ex.GetType().Name + "). Close it and open it again to start Linux once more.");
            }
        }

        // Linux's own mouse pointer is only drawn when it is needed: the arrow of the Xbox is at the same place and faster.
        // Needed: when the controller moves the pointer, and when the mouse is not used as a pointer of the Xbox.
        private bool _drawPointer;
        private void SetDrawPointer(bool on, bool always = false)
        {
            if (on == _drawPointer && !always) return;
            _drawPointer = on;
            try { qemu_dll_draw_pointer(on ? 1 : 0); } catch { }
        }

        private void HideCursor()
        {
            try
            {
                CoreWindow cw = Window.Current.CoreWindow;
                if (_savedCursor == null) _savedCursor = cw.PointerCursor;
                cw.PointerCursor = null;
            }
            catch { }
        }

        private void ShowCursor()
        {
            try
            {
                CoreWindow cw = Window.Current.CoreWindow;
                cw.PointerCursor = _savedCursor ?? new CoreCursor(CoreCursorType.Arrow, 0);
            }
            catch { }
        }

        // ---- every 16 ms: controller, screen, did QEMU end ----
        private void VmTick(object sender, object e)
        {
            if (!_vmActive) return;
            if (_vmDone) { EndVm(); return; }
            if (_stopAsked && (DateTime.UtcNow - _stopAskedAt).TotalSeconds > 15) { EndVm(); return; }
            if (_padActive) { try { PollPad(); } catch { } }
            if (_tablet) FlushAbs(); else FlushRel();
            if ((DateTime.UtcNow - _lastPeakSample).TotalSeconds >= 1)
            {
                _lastPeakSample = DateTime.UtcNow;
                WatchSpace();
                try
                {
                    long m = (long)(Windows.System.MemoryManager.AppMemoryUsage / 1048576);
                    if (m > _peakMemMb) _peakMemMb = m;
                    if (!CaptureOn && _peakMemMb >= _notedMemMb + 100)
                    {
                        _notedMemMb = _peakMemMb;
                        File.AppendAllText(LogPath, "Memory " + DateTime.Now.ToString("HH:mm:ss") + ": " + m + " MB of " + AppLimitMb() + " MB\n");
                    }
                }
                catch { }
            }
            if (CaptureOn && (DateTime.UtcNow - _lastMemSample).TotalSeconds >= 5)
            {
                _lastMemSample = DateTime.UtcNow;
                try { File.AppendAllText(LogPath, "mem " + DateTime.Now.ToString("HH:mm:ss") + ": " + (Windows.System.MemoryManager.AppMemoryUsage / 1048576) + " MB of " + (Windows.System.MemoryManager.AppMemoryUsageLimit / 1048576) + " MB\n"); } catch { }
            }
            if (_debugOn)
            {
                try { VmDebug.Text = "mouse  raw:" + _dbgMouse + "  window:" + _dbgPtr + "  page:" + _dbgXaml + "  type:" + _dbgType + "  keys:" + _dbgKeysSent; } catch { }
            }
            try { PullFrame(); } catch (Exception ex) { VmStatus.Text = "Screen error: " + ex.Message; }
        }

        private void PullFrame()
        {
            int w, h;
            if (_panelPtr != IntPtr.Zero && !_panelAttached)
            {
                // The swap chain must be attached to the panel on this (the app's screen) thread.
                try { _attachResult = qemu_dll_attach_panel(); _panelAttached = _attachResult == 1; } catch { }
            }
            if (_panelPtr != IntPtr.Zero)
            {
                int dw, dh;
                int n = qemu_dll_direct_info(out dw, out dh);
                if (n != _directCount && dw > 0 && dh > 0)
                {
                    _directCount = n;
                    _lastW = dw; _lastH = dh;   // the mouse maps to the picture QEMU shows directly
                    if (VmImage.Visibility != Visibility.Collapsed) VmImage.Visibility = Visibility.Collapsed;
                    if (!_gotFrame) { _gotFrame = true; if (!_stopAsked) VmStatus.Text = ""; }
                }
            }
            int seq = _frameSeq;
            if (qemu_dll_get_frame(_frameBuf, _frameBuf.Length, out w, out h, ref seq) == 0) return;
            // Once GPU direct has started, a late (usually black) normal picture must not cover the direct one.
            if (_directCount > 0) { _frameSeq = seq; if (w > 0 && h > 0) { _snapW = w; _snapH = h; } _framesAfterDirect++; return; }
            if (VmImage.Visibility != Visibility.Visible) VmImage.Visibility = Visibility.Visible;
            _frameSeq = seq;
            if (w <= 0 || h <= 0) return;
            _lastW = w; _lastH = h;
            if (_bitmap == null || _bitmap.PixelWidth != w || _bitmap.PixelHeight != h)
            {
                _bitmap = new WriteableBitmap(w, h);
                VmImage.Source = _bitmap;
            }
            using (Stream s = _bitmap.PixelBuffer.AsStream())
            {
                s.Write(_frameBuf, 0, w * h * 4);
            }
            _bitmap.Invalidate();
            if (!_gotFrame) { _gotFrame = true; if (!_stopAsked) VmStatus.Text = ""; }
        }

        // ---- real keyboard ----
        private bool KeyDownNow(CoreWindow w, VirtualKey k)
        {
            return (w.GetKeyState(k) & CoreVirtualKeyStates.Down) == CoreVirtualKeyStates.Down;
        }

        private string _dbgKey = "none yet";
        private int _dbgMouse;
        private int _dbgKeysSent;

        private int KeyNumberOf(VirtualKey vkey, CorePhysicalKeyStatus st)
        {
            int vk = (int)vkey;
            if (vk >= 195 && vk <= 218) return 0;   // controller buttons arrive as "keys"; ignore them
            uint sc = st.ScanCode;
            if (sc != 0 && sc < 0x80) return (int)sc | (st.IsExtendedKey ? 0x80 : 0);
            int n;
            if (_vkMap.TryGetValue(vkey, out n)) return n;
            return 0;
        }

        // Key presses arrive here before any on-screen control can take them.
        private void VmAccelerator(CoreDispatcher sender, AcceleratorKeyEventArgs e)
        {
            if (!_vmActive) { MenuAccelerator(e); return; }
            bool down;
            switch (e.EventType)
            {
                case CoreAcceleratorKeyEventType.KeyDown:
                case CoreAcceleratorKeyEventType.SystemKeyDown:
                    down = true; break;
                case CoreAcceleratorKeyEventType.KeyUp:
                case CoreAcceleratorKeyEventType.SystemKeyUp:
                    down = false; break;
                default:
                    return;
            }
            int vk = (int)e.VirtualKey;
            // Controller buttons also arrive as "keys": the controller is read directly instead (Controller.cs),
            // so these are kept away from the on-screen controls behind the virtual screen.
            if (vk >= 195 && vk <= 218) { if (_padActive) e.Handled = true; return; }
            CoreWindow w = Window.Current.CoreWindow;
            // Stop from a real keyboard: Ctrl + Alt + Shift + Q
            if (down && e.VirtualKey == VirtualKey.Q && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) SafeStop();
                return;
            }
            // Start a frozen desktop again: Ctrl + Alt + Shift + K
            if (down && e.VirtualKey == VirtualKey.K && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) RestartDesktop();
                return;
            }
            // Take the ISO file out and restart: Ctrl + Alt + Shift + E
            if (down && e.VirtualKey == VirtualKey.E && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) EjectIso();
                return;
            }
            // Mouse for games on and off: Ctrl + Alt + Shift + M
            if (down && e.VirtualKey == VirtualKey.M && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) ToggleGameMouse();
                return;
            }
            // Sound test: Ctrl + Alt + Shift + B
            if (down && e.VirtualKey == VirtualKey.B && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) SoundTest();
                return;
            }
            // Show or hide the mouse counters: Ctrl + Alt + Shift + D
            if (down && e.VirtualKey == VirtualKey.D && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) { _debugOn = !_debugOn; VmDebug.Visibility = _debugOn ? Visibility.Visible : Visibility.Collapsed; }
                return;
            }
            // Save the state of the virtual PC: Ctrl + Alt + Shift + V
            if (down && e.VirtualKey == VirtualKey.V && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) SaveState();
                return;
            }
            // Screenshot from a real keyboard: Ctrl + Alt + Shift + S
            if (down && e.VirtualKey == VirtualKey.S && KeyDownNow(w, VirtualKey.Control) &&
                KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
            {
                e.Handled = true;
                if (!e.KeyStatus.WasKeyDown) SaveScreenshot();
                return;
            }
            e.Handled = true;
            int n = KeyNumberOf(e.VirtualKey, e.KeyStatus);
            _dbgKey = (down ? "down " : "up ") + e.VirtualKey + " scan=" + e.KeyStatus.ScanCode + " sent=" + n;
            if (down)
            {
                if (e.KeyStatus.WasKeyDown) return;      // the guest does its own key repeat
                if (n != 0) { qemu_dll_key(n, 1); _dbgKeysSent++; }
            }
            else
            {
                if (n != 0) qemu_dll_key(n, 0);
            }
        }

        // ---- Ctrl + Alt + Shift + S when no virtual PC is running (menu and Settings page) ----
        private void MenuAccelerator(AcceleratorKeyEventArgs e)
        {
            try
            {
                if (e.EventType != CoreAcceleratorKeyEventType.KeyDown && e.EventType != CoreAcceleratorKeyEventType.SystemKeyDown) return;
                if (e.VirtualKey != VirtualKey.S) return;
                CoreWindow w = Window.Current.CoreWindow;
                if (KeyDownNow(w, VirtualKey.Control) && KeyDownNow(w, VirtualKey.Menu) && KeyDownNow(w, VirtualKey.Shift))
                {
                    e.Handled = true;
                    if (!e.KeyStatus.WasKeyDown) SaveMenuScreenshot();
                }
            }
            catch { }
        }

        // Draws the page itself into a PNG (saved in LocalState\\screenshots), so it does not need the Xbox's own screen capture.
        private bool _menuShotBusy;
        private async void SaveMenuScreenshot()
        {
            if (_menuShotBusy) return;
            _menuShotBusy = true;
            try
            {
                var rtb = new RenderTargetBitmap();
                await rtb.RenderAsync(this);
                int w = rtb.PixelWidth, h = rtb.PixelHeight;
                if (w <= 0 || h <= 0) { Log("Screenshot failed: nothing to draw"); return; }
                Windows.Storage.Streams.IBuffer buf = await rtb.GetPixelsAsync();
                byte[] pixels = buf.ToArray();
                StorageFolder dir = await ApplicationData.Current.LocalFolder.CreateFolderAsync("screenshots", CreationCollisionOption.OpenIfExists);
                string name = "shot-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".png";
                StorageFile f = await dir.CreateFileAsync(name, CreationCollisionOption.ReplaceExisting);
                using (var stream = await f.OpenAsync(FileAccessMode.ReadWrite))
                {
                    var enc = await Windows.Graphics.Imaging.BitmapEncoder.CreateAsync(Windows.Graphics.Imaging.BitmapEncoder.PngEncoderId, stream);
                    enc.SetPixelData(Windows.Graphics.Imaging.BitmapPixelFormat.Bgra8, Windows.Graphics.Imaging.BitmapAlphaMode.Ignore,
                                     (uint)w, (uint)h, 96, 96, pixels);
                    await enc.FlushAsync();
                }
                Log("Screenshot saved: screenshots\\" + name);
            }
            catch (Exception ex)
            {
                Log("Screenshot failed: " + ex.GetType().Name + ": " + ex.Message);
            }
            finally { _menuShotBusy = false; }
        }

        // ---- screenshot of the virtual screen (saved in LocalState\\screenshots) ----
        private async void SaveScreenshot()
        {
            try
            {
                if (_directCount > 0)
                {
                    // GPU direct: the picture is not in memory; ask QEMU to copy the last one once and wait for it.
                    int before = _framesAfterDirect;
                    qemu_dll_request_snapshot();
                    for (int i = 0; i < 40 && _framesAfterDirect == before; i++) await System.Threading.Tasks.Task.Delay(50);
                    if (_framesAfterDirect == before) { ShowVmNote("Screenshot failed: no picture came back"); return; }
                }
                int w = _lastW, h = _lastH;
                if (_directCount > 0) { w = _snapW; h = _snapH; }
                if (w <= 0 || h <= 0 || _frameBuf == null) { ShowVmNote("No picture to save yet"); return; }
                byte[] copy = new byte[w * h * 4];
                Array.Copy(_frameBuf, copy, copy.Length);
                StorageFolder dir = await ApplicationData.Current.LocalFolder.CreateFolderAsync("screenshots", CreationCollisionOption.OpenIfExists);
                string name = "shot-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".png";
                StorageFile f = await dir.CreateFileAsync(name, CreationCollisionOption.ReplaceExisting);
                using (var stream = await f.OpenAsync(FileAccessMode.ReadWrite))
                {
                    var enc = await Windows.Graphics.Imaging.BitmapEncoder.CreateAsync(Windows.Graphics.Imaging.BitmapEncoder.PngEncoderId, stream);
                    enc.SetPixelData(Windows.Graphics.Imaging.BitmapPixelFormat.Bgra8, Windows.Graphics.Imaging.BitmapAlphaMode.Ignore,
                                     (uint)w, (uint)h, 96, 96, copy);
                    await enc.FlushAsync();
                }
                try { File.AppendAllText(LogPath, "Screenshot saved: screenshots\\" + name + "\n"); } catch { }
                ShowVmNote("Screenshot saved: " + name);
            }
            catch (Exception ex)
            {
                try { File.AppendAllText(LogPath, "Screenshot failed: " + ex.GetType().Name + ": " + ex.Message + "\n"); } catch { }
                ShowVmNote("Screenshot failed: " + ex.GetType().Name);
            }
        }

        private async void ShowVmNote(string text, int ms = 2500)
        {
            VmStatus.Text = text;
            await System.Threading.Tasks.Task.Delay(ms);
            if (VmStatus.Text == text) VmStatus.Text = "";
        }

        // ---- mouse for games ----
        // Normally Linux gets the place of the pointer. That ends at the edge of the screen, so in a 3D game one cannot
        // turn around any further. Here Linux gets how far the mouse moved instead (to the PS/2 mouse that every PC has),
        // the arrow of the Xbox is hidden and Linux draws its own if the program shows one.
        private int _relX, _relY;
        private DateTime _relSent;
        private void ToggleGameMouse()
        {
            if (!MouseOn) return;
            try
            {
                FlushRel();
                PadReleaseAll();
                _mouseButtons = 0; _padMouseBits = 0;
                if (_tablet) qemu_dll_abs(_absX, _absY, 0, 0); else qemu_dll_mouse(0, 0, 0, 0);
                _tablet = !_tablet;
                _havePos = false; _havePosX = false; _absDirty = false; _relX = 0; _relY = 0;
                if (_tablet) { ShowCursor(); SetDrawPointer(false, true); }
                else { HideCursor(); SetDrawPointer(true, true); }
                string t = _tablet ? "Normal mouse" : "Mouse for games";
                ShowVmNote(_tablet ? "Normal mouse again" : "Mouse for games. Back to the normal one: Ctrl + Alt + Shift + M");
                try { File.AppendAllText(LogPath, t + " " + DateTime.Now.ToString("HH:mm:ss") + " (raw mouse moves so far: " + _dbgMouse + ")\n"); } catch { }
            }
            catch { }
        }

        // Movements are collected for a few milliseconds: a mouse can report 1000 of them a second.
        private void AddRel(int dx, int dy)
        {
            _relX += dx; _relY += dy;
            if ((DateTime.UtcNow - _relSent).TotalMilliseconds >= 7) FlushRel();
        }

        private void FlushRel()
        {
            if (_relX == 0 && _relY == 0) return;
            int x = _relX, y = _relY;
            _relX = 0; _relY = 0; _relSent = DateTime.UtcNow;
            qemu_dll_mouse(x, y, 0, _mouseButtons);
        }

        // ---- real mouse ----
        private void SendMouse(int dx, int dy, int wheel)
        {
            FlushRel();
            qemu_dll_mouse(dx, dy, wheel, _mouseButtons);
        }

        // Fallback: if the raw mouse feed (MouseMoved) never arrives, work out movement from pointer positions.
        private bool _gotRawMouse, _havePos;
        private Windows.Foundation.Point _lastPos;
        private bool _tablet;
        private bool _padActive;
        private int _dbgPtr, _dbgXaml;
        private bool _gotCore, _havePosX, _debugOn;
        private Windows.Foundation.Point _lastPosX;
        private string _dbgType = "none";
        private void VmPointerMoved(CoreWindow sender, PointerEventArgs e)
        {
            if (!_vmActive) return;
            _dbgPtr++;
            _dbgType = e.CurrentPoint.PointerDevice.PointerDeviceType.ToString();
            if (e.CurrentPoint.PointerDevice.PointerDeviceType == PointerDeviceType.Touch) return;
            _gotCore = true;
            if (_tablet) return;
            var p = e.CurrentPoint.Position;
            if (_havePos && !_gotRawMouse)
            {
                double k = 1.0;
                try { k = Windows.Graphics.Display.DisplayInformation.GetForCurrentView().RawPixelsPerViewPixel; } catch { }
                int dx = (int)Math.Round((p.X - _lastPos.X) * k), dy = (int)Math.Round((p.Y - _lastPos.Y) * k);
                if (dx != 0 || dy != 0) AddRel(dx, dy);
                // only positions here: back to the middle when the pointer is at an edge
                try
                {
                    Windows.Foundation.Rect r = sender.Bounds;
                    if (p.X < 3 || p.Y < 3 || p.X > r.Width - 4 || p.Y > r.Height - 4)
                    {
                        sender.PointerPosition = new Windows.Foundation.Point(r.X + r.Width / 2, r.Y + r.Height / 2);
                        _havePos = false;
                        return;
                    }
                }
                catch { }
            }
            _lastPos = p; _havePos = true;
        }

        private void VmMouseMoved(MouseDevice sender, MouseEventArgs args)
        {
            if (!_vmActive) return;
            _gotRawMouse = true;
            _dbgMouse++;
            if (_tablet) return;
            int dx = args.MouseDelta.X, dy = args.MouseDelta.Y;
            if (dx != 0 || dy != 0) AddRel(dx, dy);
        }

        private void VmPointerChanged(CoreWindow sender, PointerEventArgs e)
        {
            if (!_vmActive) return;
            if (_tablet) return;
            if (e.CurrentPoint.PointerDevice.PointerDeviceType == PointerDeviceType.Touch) return;
            var p = e.CurrentPoint.Properties;
            int b = 0;
            if (p.IsLeftButtonPressed) b |= 1;
            if (p.IsRightButtonPressed) b |= 2;
            if (p.IsMiddleButtonPressed) b |= 4;
            _mouseButtons = b;
            SendMouse(0, 0, 0);
        }

        // Turns a spot on the Xbox screen into a spot on the virtual screen (the picture is centred with black bars).
        private void SendAbs(Windows.Foundation.Point p, int wheel)
        {
            double W = VmGrid.ActualWidth, H = VmGrid.ActualHeight;
            if (W <= 0 || H <= 0 || _lastW <= 0 || _lastH <= 0) return;
            double scale = Math.Min(W / _lastW, H / _lastH);
            double dw = _lastW * scale, dh = _lastH * scale;
            double fx = (p.X - (W - dw) / 2) / dw, fy = (p.Y - (H - dh) / 2) / dh;
            fx = Math.Max(0, Math.Min(1, fx)); fy = Math.Max(0, Math.Min(1, fy));
            SetDrawPointer(false);
            _absX = (int)(fx * 32767); _absY = (int)(fy * 32767);
            if (wheel != 0) _absWheel = wheel;
            _absDirty = true;
        }

        // The newest pointer position goes to the virtual PC at most once per timer tick, not once per Xbox event:
        // the emulated processor is slow, and a flood of tiny moves makes the pointer lag.
        private int _absX, _absY, _absWheel;
        private bool _absDirty;
        private void FlushAbs()
        {
            if (!_absDirty) return;
            _absDirty = false;
            int w = _absWheel; _absWheel = 0;
            qemu_dll_abs(_absX, _absY, w, _mouseButtons);
        }

        // Same job again, from the page itself. Used only when the window-level feeds above stay silent.
        private void VmGridPointerMoved(object sender, Windows.UI.Xaml.Input.PointerRoutedEventArgs e)
        {
            if (!_vmActive) return;
            _dbgXaml++;
            if (e.Pointer.PointerDeviceType == PointerDeviceType.Touch) return;
            var p = e.GetCurrentPoint(VmGrid).Position;
            if (_tablet) { SendAbs(p, 0); return; }
            if (_havePosX && !_gotRawMouse && !_gotCore)
            {
                double k = 1.0;
                try { k = Windows.Graphics.Display.DisplayInformation.GetForCurrentView().RawPixelsPerViewPixel; } catch { }
                int dx = (int)Math.Round((p.X - _lastPosX.X) * k), dy = (int)Math.Round((p.Y - _lastPosX.Y) * k);
                if (dx != 0 || dy != 0) SendMouse(dx, dy, 0);
            }
            _lastPosX = p; _havePosX = true;
        }

        private void VmGridButtons(object sender, Windows.UI.Xaml.Input.PointerRoutedEventArgs e)
        {
            if (!_vmActive) return;
            if (!_tablet && (_gotCore || _gotRawMouse)) return;
            if (e.Pointer.PointerDeviceType == PointerDeviceType.Touch) return;
            var p = e.GetCurrentPoint(VmGrid).Properties;
            int b = 0;
            if (p.IsLeftButtonPressed) b |= 1;
            if (p.IsRightButtonPressed) b |= 2;
            if (p.IsMiddleButtonPressed) b |= 4;
            _mouseButtons = b;
            if (_tablet) { SendAbs(e.GetCurrentPoint(VmGrid).Position, 0); _absDirty = true; FlushAbs(); return; }
            SendMouse(0, 0, 0);
        }

        private void VmGridWheel(object sender, Windows.UI.Xaml.Input.PointerRoutedEventArgs e)
        {
            if (!_vmActive) return;
            int d = e.GetCurrentPoint(VmGrid).Properties.MouseWheelDelta;
            if (_tablet) { SendAbs(e.GetCurrentPoint(VmGrid).Position, d > 0 ? 1 : d < 0 ? -1 : 0); FlushAbs(); return; }
            if (_gotCore || _gotRawMouse) return;
            if (d != 0) SendMouse(0, 0, d > 0 ? 1 : -1);
        }

        private void VmPointerWheel(CoreWindow sender, PointerEventArgs e)
        {
            if (!_vmActive) return;
            if (_tablet) return;
            if (e.CurrentPoint.PointerDevice.PointerDeviceType != PointerDeviceType.Mouse) return;
            int d = e.CurrentPoint.Properties.MouseWheelDelta;
            if (d != 0) SendMouse(0, 0, d > 0 ? 1 : -1);
        }

        private void VmBackRequested(object sender, BackRequestedEventArgs e)
        {
            if (!_vmActive) return;
            e.Handled = true;
        }

        // ---- copies an ISO file from a USB drive into the app's folder: its name, or null ----
        private async Task<string> PickIso()
        {
            try
            {
                var picker = new FileOpenPicker();
                picker.SuggestedStartLocation = PickerLocationId.ComputerFolder;
                picker.ViewMode = PickerViewMode.List;
                picker.FileTypeFilter.Add(".iso");
                picker.FileTypeFilter.Add(".img");

                StorageFile file = await picker.PickSingleFileAsync();
                if (file == null)
                {
                    SLog("Nothing was picked.");
                    return null;
                }

                var props = await file.GetBasicPropertiesAsync();
                SLog("Picked: " + file.Name + "  (" + (props.Size / (1024 * 1024)) + " MB)");
                bool dev = BestArea();
                string to = dev ? DevDir + "\\" + file.Name : Local(file.Name);
                if (!file.Name.EndsWith(".iso", StringComparison.OrdinalIgnoreCase) && File.Exists(to)) { SLog("A file with the name " + file.Name + " is there already."); return null; }
                if (AreaFree(dev) < (long)props.Size + 200L * 1024 * 1024) { SLog("There is not enough room for it on the " + AreaName(dev) + ": " + AreaText(dev) + " free."); return null; }
                SLog("Copying " + file.Name + " to the " + AreaName(dev) + ", this takes a while...");

                Stopwatch sw = Stopwatch.StartNew();
                using (Stream from = await file.OpenStreamForReadAsync())
                    await CopyBig(from, (long)props.Size, to, "Copying " + file.Name);
                sw.Stop();

                SLog("Copied OK in " + sw.Elapsed.TotalSeconds.ToString("F1") + " s");
                RefreshStatus();
                return file.Name;
            }
            catch (Exception ex)
            {
                SLog("The ISO file could not be copied: " + ex.GetType().Name + ": " + ex.Message);
                return null;
            }
        }

        // ---- Button: list storage folder ----
        private async void ListFilesButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                StorageFolder local = ApplicationData.Current.LocalFolder;
                if (DevOk)
                {
                    Log("Dev storage (" + AreaText(true) + " free): " + DevDir);
                    foreach (FileInfo f in new DirectoryInfo(DevDir).GetFiles())
                        Log(" - " + f.Name + "  (" + (f.Length >= 1024 * 1024 ? (f.Length / (1024 * 1024)) + " MB" + (f.Name.EndsWith(".img") ? ", uses " + GbText(Math.Max(0, UsedBytes(f.FullName))) : "") : ((f.Length + 1023) / 1024) + " KB") + ")");
                }
                else Log("Dev storage: not used, " + _devWhy);
                Log("App storage (" + AreaText(false) + " free): " + local.Path);
                var files = await local.GetFilesAsync();
                if (files.Count == 0)
                {
                    Log("(empty)");
                    return;
                }
                foreach (var f in files)
                {
                    var p = await f.GetBasicPropertiesAsync();
                    Log(" - " + f.Name + "  (" + (p.Size >= 1024 * 1024 ? (p.Size / (1024 * 1024)) + " MB" : ((p.Size + 1023) / 1024) + " KB") + ")");
                }
            }
            catch (Exception ex)
            {
                Log("List failed: " + ex.Message);
            }
        }
    }
}
