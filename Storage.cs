using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using Windows.Foundation;
using Windows.Storage;
using Windows.System;
using Windows.UI;
using Windows.UI.Core;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;
using Windows.UI.Xaml.Input;
using Windows.UI.Xaml.Media;
using Windows.UI.Xaml.Shapes;
using Path = System.IO.Path;

namespace XboxVmHost
{
    // The two places where the app can keep big files, and the chart that shows how full they are.
    //
    // App storage: LocalState, about 30 GB on the Xbox, always the same size. Settings and everything of the app itself is there.
    // Dev storage: D:\DevelopmentFiles, the part that "Manage Dev Storage" in Dev Home makes bigger. Disks of machines, their
    // saved states and ISO files can be there, in a folder of their own. A machine is looked for in both places.
    public sealed partial class MainPage
    {
        private const string DevParent = "D:\\DevelopmentFiles";
        private const string DevDir = DevParent + "\\InstallOtherOS";
        private static bool? _devOk;
        private static string _devWhy = "";

        // Can the app use the Dev storage? Looked up once. On a PC or without the drive everything stays in the app storage.
        private static bool DevOk
        {
            get
            {
                if (!_devOk.HasValue) _devOk = TryDev();
                return _devOk.Value;
            }
        }

        private static bool TryDev()
        {
            try
            {
                if (!StMakeDir(DevDir, IntPtr.Zero))
                {
                    int err = Marshal.GetLastWin32Error();
                    if (err != 183) { _devWhy = "error " + err; return false; }
                }
                var dir = new DirectoryInfo(DevDir);
                string probe = DevDir + "\\probe.tmp";
                try
                {
                    using (new FileStream(probe, FileMode.Create, FileAccess.ReadWrite)) { }
                    bool seen = dir.GetFiles("probe.tmp").Length == 1;
                    File.Delete(probe);
                    if (!seen) { _devWhy = "files there cannot be listed"; return false; }
                }
                catch (Exception ex)
                {
                    _devWhy = ex.GetType().Name + ": " + ex.Message;
                    if (dir.GetFiles("*.img").Length == 0) return false;    // machines that are there stay in the list
                }
                return true;
            }
            catch (Exception ex) { _devWhy = ex.GetType().Name + ": " + ex.Message; return false; }
        }

        private static bool InDev(string path) { return path.StartsWith(DevDir + "\\", StringComparison.OrdinalIgnoreCase); }
        private static string AreaName(bool dev) { return dev ? "Dev storage" : "App storage"; }
        private static string AreaFolder(bool dev) { return dev ? "DevelopmentFiles\\InstallOtherOS" : "LocalState"; }

        private static long AreaFree(bool dev, out long total)
        {
            total = 0;
            try
            {
                ulong a, t, f;
                if (GetDiskFreeSpaceEx(dev ? DevDir : ApplicationData.Current.LocalFolder.Path, out a, out t, out f)) { total = (long)t; return (long)a; }
            }
            catch { }
            return -1;
        }

        private static long AreaFree(bool dev) { long t; return AreaFree(dev, out t); }

        // "88.0 of 100.0 GB"
        private static string AreaText(bool dev)
        {
            long t, b = AreaFree(dev, out t);
            return b < 0 ? "unknown" : (b / StGb).ToString("0.0") + " of " + GbText(t);
        }

        // On a PC both places can be on one drive: then it counts once.
        private static bool OneDrive()
        {
            long t1, t2, f1 = AreaFree(false, out t1), f2 = AreaFree(true, out t2);
            return t1 == t2 && Math.Abs(f1 - f2) < 64L * 1024 * 1024;
        }

        // Where new big files go: the place with more room
        private static bool BestArea()
        {
            return DevOk && AreaFree(true) >= AreaFree(false);
        }

        // Parts of files whose copy was interrupted
        private static void CleanParts()
        {
            foreach (string d in new string[] { ApplicationData.Current.LocalFolder.Path, DevOk ? DevDir : null })
            {
                if (d == null) continue;
                try { foreach (string f in Directory.GetFiles(d, "*.iso.part")) File.Delete(f); } catch { }
            }
        }

        // Copies into a file with another name first, so that a half copied file is never taken for a whole one.
        private async Task CopyBig(Stream from, long size, string to, string what)
        {
            string part = to + ".part";
            try
            {
                await Task.Run(() =>
                {
                    var buf = new byte[4 * 1024 * 1024];
                    long done = 0;
                    int said = -1, n;
                    using (var fs = new FileStream(part, FileMode.Create, FileAccess.Write))
                    {
                        while ((n = from.Read(buf, 0, buf.Length)) > 0)
                        {
                            fs.Write(buf, 0, n);
                            done += n;
                            int pc = size > 0 ? (int)(done * 100 / size) : 0;
                            if (pc / 5 == said) continue;
                            said = pc / 5;
                            var _u = Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () => { MachineMsg.Text = what + ": " + pc + " %. Please wait."; });
                        }
                        fs.Flush(true);
                    }
                    if (size > 0 && done != size) throw new IOException("only " + GbText(done) + " of " + GbText(size) + " arrived");
                    if (File.Exists(to)) File.Delete(to);
                    File.Move(part, to);
                });
            }
            catch { try { File.Delete(part); } catch { } throw; }
        }

        private bool _copying;

        private async void MoveIsoButton_Click(object sender, RoutedEventArgs e)
        {
            FileInfo f = IsoFiles().Find(x => x.Name == _newIso);
            if (_copying || f == null || InDev(f.FullName) || !DevOk) return;
            if (AreaFree(true) < f.Length + 200L * 1024 * 1024) { MachineMsg.Text = "There is not enough room for it: " + AreaText(true) + " free on the Dev storage."; return; }
            _copying = true;
            ShowNewValues();
            string say;
            try
            {
                using (var from = new FileStream(f.FullName, FileMode.Open, FileAccess.Read, FileShare.Read))
                    await CopyBig(from, f.Length, DevDir + "\\" + f.Name, "Moving " + f.Name);
                say = f.Name + " is on the Dev storage now.";
                try { File.Delete(f.FullName); }
                catch (Exception ex) { say += " The old copy could not be deleted: " + ex.Message; }
            }
            catch (Exception ex) { say = "The ISO file could not be moved: " + ex.Message; }
            _copying = false;
            SLog(say);
            RefreshStatus();
            if (NewMachinePart.Visibility == Visibility.Visible) ShowNewValues();
        }

        // ---- the chart at the bottom right ----
        private sealed class Slice
        {
            public string Name, What;
            public long Bytes;
            public Color Col;
        }

        private static readonly Color[] MachineColors = { Rgb(0x4A9BE8), Rgb(0x4FBF8B), Rgb(0xE8719A), Rgb(0x3FC1C9), Rgb(0xD98BE0), Rgb(0x9CCC52), Rgb(0xE8D24A) };
        private static Color Rgb(int v) { return Color.FromArgb(255, (byte)(v >> 16), (byte)(v >> 8), (byte)v); }

        private List<Slice> _slices = new List<Slice>();
        private long _sliceSum;
        private int _slice = -1;
        private bool _chartBusy, _chartAgain;
        private const double PieX = 54, PieY = 49, PieR = 38;

        private static long RealSize(FileInfo f)
        {
            long u = f.Length > 32L * 1024 * 1024 ? UsedBytes(f.FullName) : -1;
            return u >= 0 ? u : f.Length;
        }

        private static List<Slice> MeasureStorage(out long total, out long free)
        {
            var list = new List<Slice>();
            bool dev = DevOk, one = dev && OneDrive();
            long[] own = new long[2];
            long iso = 0, rest = 0;
            List<Machine> all = Machines();
            var bytes = new Dictionary<int, long>();
            var where = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            foreach (Machine m in all)
            {
                string disk = DiskPathOf(m.Slot), dir = Path.GetDirectoryName(disk), sfx = m.Slot == 1 ? "" : "-" + m.Slot;
                bytes[m.Slot] = 0;
                where[disk] = m.Slot;
                where[dir + "\\vmstate" + sfx + ".bin"] = m.Slot;
                where[Local("media" + sfx + ".img")] = m.Slot;
            }
            for (int area = 0; area < (dev ? 2 : 1); area++)
            {
                try
                {
                    var dir = new DirectoryInfo(area == 1 ? DevDir : ApplicationData.Current.LocalFolder.Path);
                    foreach (FileInfo f in dir.GetFiles("*", SearchOption.AllDirectories))
                    {
                        long b;
                        int slot;
                        try { b = RealSize(f); } catch { continue; }
                        own[area] += b;
                        if (where.TryGetValue(f.FullName, out slot)) bytes[slot] += b;
                        else if (f.Name.EndsWith(".iso", StringComparison.OrdinalIgnoreCase)) iso += b;
                        else rest += b;
                    }
                }
                catch { }
            }
            int c = 0;
            foreach (Machine m in all)
                list.Add(new Slice { Name = m.Title, What = "Virtual machine" + (dev ? ", " + AreaName(InDev(DiskPathOf(m.Slot))) : ""), Bytes = bytes[m.Slot], Col = MachineColors[c++ % MachineColors.Length] });
            list.Add(new Slice { Name = "ISO files", What = "To install systems", Bytes = iso, Col = Rgb(0xF2A93B) });
            list.Add(new Slice { Name = "App files", What = "Saved code, shared folder", Bytes = rest, Col = Rgb(0xA08BE8) });
            long t1, t2 = 0, f1 = Math.Max(0, AreaFree(false, out t1)), f2 = dev && !one ? Math.Max(0, AreaFree(true, out t2)) : 0;
            long other = one ? Math.Max(0, t1 - f1 - own[0] - own[1]) : Math.Max(0, t1 - f1 - own[0]) + Math.Max(0, t2 - f2 - own[1]);
            list.Add(new Slice { Name = "Other", What = "Other apps and the Xbox", Bytes = other, Col = Rgb(0x9A9A9A) });
            if (dev && !one)
            {
                list.Add(new Slice { Name = "Free", What = "On the App storage", Bytes = f1, Col = Rgb(0xCFCBC6) });
                list.Add(new Slice { Name = "Free", What = "On the Dev storage", Bytes = f2, Col = Rgb(0xEDEBE8) });
            }
            else list.Add(new Slice { Name = "Free", What = "Room for new machines", Bytes = f1, Col = Rgb(0xEDEBE8) });
            total = t1 + t2;
            free = f1 + f2;
            list.RemoveAll(s => s.Bytes < 20L * 1024 * 1024);
            return list;
        }

        private async void UpdateChart()
        {
            if (_chartBusy) { _chartAgain = true; return; }
            _chartBusy = true;
            try
            {
                do
                {
                    _chartAgain = false;
                    long total = 0, free = 0;
                    List<Slice> s = await Task.Run(() => MeasureStorage(out total, out free));
                    if (total <= 0) { StorageChart.Visibility = Visibility.Collapsed; break; }
                    _slices = s;
                    _sliceSum = 0;
                    foreach (Slice x in s) _sliceSum += x.Bytes;
                    if (_slice >= s.Count) _slice = -1;
                    ChartTitle.Text = !DevOk ? "App storage" : OneDrive() ? "Dev storage" : "All storage";
                    ChartUsed.Text = ((total - free) / StGb).ToString("0") + " of " + (total / StGb).ToString("0") + " GB used";
                    ChartFree.Text = (free / StGb).ToString("0") + " GB free";
                    StorageChart.Visibility = Visibility.Visible;
                    DrawChart();
                } while (_chartAgain);
            }
            catch { }
            _chartBusy = false;
        }

        private void DrawChart()
        {
            ChartCanvas.Children.Clear();
            double a = -Math.PI / 2;
            Shape top = null;
            for (int i = 0; i < _slices.Count; i++)
            {
                double w = Math.Min(2 * Math.PI * _slices[i].Bytes / _sliceSum, 2 * Math.PI - 0.0005), mid = a + w / 2;
                bool on = i == _slice;
                double x = PieX + (on ? 4 * Math.Cos(mid) : 0), y = PieY + (on ? 4 * Math.Sin(mid) : 0);
                var fig = new PathFigure { StartPoint = new Point(x, y), IsClosed = true };
                fig.Segments.Add(new LineSegment { Point = new Point(x + PieR * Math.Cos(a), y + PieR * Math.Sin(a)) });
                fig.Segments.Add(new ArcSegment { Point = new Point(x + PieR * Math.Cos(a + w), y + PieR * Math.Sin(a + w)), Size = new Size(PieR, PieR), IsLargeArc = w > Math.PI, SweepDirection = SweepDirection.Clockwise });
                var geo = new PathGeometry();
                geo.Figures.Add(fig);
                var p = new Windows.UI.Xaml.Shapes.Path
                {
                    Data = geo,
                    Fill = new SolidColorBrush(_slices[i].Col),
                    Stroke = new SolidColorBrush(on ? Colors.White : Rgb(0x3D3C3B)),
                    StrokeThickness = on ? 2 : 1.2,
                    StrokeLineJoin = PenLineJoin.Round
                };
                if (on) top = p; else ChartCanvas.Children.Add(p);
                a += w;
            }
            if (top != null) ChartCanvas.Children.Add(top);
            string say = ChartTitle.Text + ", " + ChartUsed.Text;
            if (_slice >= 0)
            {
                Slice s = _slices[_slice];
                string gb = s.Bytes < StGb ? (s.Bytes / 1048576.0).ToString("0") + " MB" : (s.Bytes / StGb).ToString("0.0") + " GB";
                double pc = 100.0 * s.Bytes / _sliceSum;
                ChartPopupColor.Fill = new SolidColorBrush(s.Col);
                ChartPopupName.Text = s.Name;
                ChartPopupSize.Text = gb + "  (" + (pc < 1 ? "under 1" : pc.ToString("0")) + " %)";
                ChartPopupWhat.Text = s.What;
                say = s.Name + ", " + ChartPopupSize.Text + ", " + s.What;
            }
            ChartPopup.Visibility = _slice >= 0 ? Visibility.Visible : Visibility.Collapsed;
            Windows.UI.Xaml.Automation.AutomationProperties.SetName(StorageChart, say);
        }

        private void PickSlice(int i)
        {
            if (i == _slice) return;
            _slice = i;
            DrawChart();
        }

        private void StorageChart_PointerMoved(object sender, PointerRoutedEventArgs e)
        {
            try
            {
                Point p = e.GetCurrentPoint(ChartCanvas).Position;
                if (Math.Abs(p.X - _chartAt.X) + Math.Abs(p.Y - _chartAt.Y) < 0.5) return;     // the picture changed, not the pointer
                _chartAt = p;
                double dx = p.X - PieX, dy = p.Y - PieY;
                if (dx * dx + dy * dy > 43 * 43) { PickSlice(-1); return; }
                double at = Math.Atan2(dy, dx) + Math.PI / 2, a = 0;
                if (at < 0) at += 2 * Math.PI;
                for (int i = 0; i < _slices.Count; i++)
                {
                    a += 2 * Math.PI * _slices[i].Bytes / _sliceSum;
                    if (at <= a || i == _slices.Count - 1) { PickSlice(i); return; }
                }
            }
            catch { }
        }

        private Point _chartAt;
        private void StorageChart_PointerExited(object sender, PointerRoutedEventArgs e) { _chartAt = new Point(-1, -1); PickSlice(-1); }

        // With the controller or the keyboard: go to the chart, then left and right
        private void StorageChart_GotFocus(object sender, RoutedEventArgs e)
        {
            if (StorageChart.FocusState == FocusState.Keyboard && _slices.Count > 0) PickSlice(0);
        }

        private void StorageChart_LostFocus(object sender, RoutedEventArgs e) { PickSlice(-1); }

        private void StorageChart_KeyDown(object sender, KeyRoutedEventArgs e)
        {
            VirtualKey k = e.Key;
            bool left = k == VirtualKey.Left || k == VirtualKey.GamepadDPadLeft || k == VirtualKey.GamepadLeftThumbstickLeft;
            bool right = k == VirtualKey.Right || k == VirtualKey.GamepadDPadRight || k == VirtualKey.GamepadLeftThumbstickRight;
            if (!left && !right || _slices.Count == 0) return;
            e.Handled = true;
            int n = _slices.Count;
            PickSlice(_slice < 0 ? 0 : (_slice + (right ? 1 : n - 1)) % n);
        }

        private void CreditBox_SizeChanged(object sender, SizeChangedEventArgs e)
        {
            // as wide as the box with the credits, just above it
            double w = Math.Max(250, e.NewSize.Width);
            StorageChart.Width = w;
            StorageChart.Margin = new Thickness(0, 0, -38, e.NewSize.Height);
            ChartPopup.Margin = new Thickness(0, 0, w - 38 + 12, e.NewSize.Height + 9);
        }
    }
}
