using System;
using System.Collections.Generic;
using System.IO;
using Windows.Gaming.Input;
using Windows.Storage;
using Windows.UI;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;
using Windows.UI.Xaml.Media;

namespace XboxVmHost
{
    // Xbox controller inside the virtual PC, plus an on-screen keyboard.
    // Based on two pull requests to the public repo: on-screen keyboard + D-pad keys (muriloprimata, PR #3) and
    // controller pointer with A/B clicks (gwashark, PR #2). Here everything is read from one place (the Gamepad
    // reading, every 16 ms timer tick), so no button can arrive twice through the key events as well.
    //
    // Keyboard closed: left stick = pointer, right stick = scroll, A = left click, B = right click,
    //                  D-pad = arrow keys, X = Backspace, Menu = Enter, View = Esc, Y = open the keyboard.
    // Keyboard open:   D-pad = choose a key, A = press it, X = Backspace, Menu = Enter, B or Y = close.
    // Mouse for games (both sticks pressed, or Ctrl + Alt + Shift + M): left stick = W A S D, right stick = look around,
    //                  right trigger = left click, left trigger = right click, A = Space, B = left Ctrl, X = E,
    //                  LB and RB = mouse wheel; D-pad, Menu, View and Y as above.
    public sealed partial class MainPage
    {
        private static string PadOffFlagPath { get { return Path.Combine(ApplicationData.Current.LocalFolder.Path, "pad.off"); } }
        private static bool PadOn { get { try { return !File.Exists(PadOffFlagPath); } catch { return true; } } }

        private const int ScUp = 0xC8, ScDown = 0xD0, ScLeft = 0xCB, ScRight = 0xCD;
        private const int ScEnter = 0x1C, ScEsc = 0x01, ScBksp = 0x0E;

        private GamepadButtons _padPrev = GamepadButtons.None;
        private int _padMouseBits;              // mouse buttons held through the controller (1 left, 2 right)
        private double _padX = -1, _padY = -1;  // pointer position moved by the stick, 0..32767
        private double _padWheel;               // scroll from the right stick, collected until it makes one step
        private DateTime _padLast;
        private readonly HashSet<int> _padKeysDown = new HashSet<int>();
        private GamepadButtons _padRepeatBtn = GamepadButtons.None;
        private DateTime _padRepeatAt;

        // ---- on-screen keyboard ----
        private bool _oskOpen;
        private Grid _oskPanel;
        private Border[][] _oskCells;
        private TextBlock[][] _oskText;
        private int[][] _oskCodes;
        private string[][] _oskLabels, _oskShift;
        private int _oskR, _oskC;
        private int _oskDownCode = -1;     // key held down by A right now (released by that same key, even if the choice moved)
        private readonly HashSet<int> _oskHeld = new HashSet<int>();

        // Each key: label|shifted label|scan code (hex, set 1; 0x80 = extended key)
        private static readonly string[] OskSpec = {
            "Esc|Esc|01 1|!|02 2|@|03 3|#|04 4|$|05 5|%|06 6|^|07 7|&|08 8|*|09 9|(|0A 0|)|0B -|_|0C =|+|0D Bksp|Bksp|0E",
            "Tab|Tab|0F q|Q|10 w|W|11 e|E|12 r|R|13 t|T|14 y|Y|15 u|U|16 i|I|17 o|O|18 p|P|19 [|{|1A ]|}|1B",
            "Ctrl|Ctrl|1D a|A|1E s|S|1F d|D|20 f|F|21 g|G|22 h|H|23 j|J|24 k|K|25 l|L|26 ;|:|27 '|\"|28 Enter|Enter|1C",
            "Shift|Shift|2A z|Z|2C x|X|2D c|C|2E v|V|2F b|B|30 n|N|31 m|M|32 ,|<|33 .|>|34 /|?|35",
            "Alt|Alt|38 `|~|29 \\|||2B Space|Space|39 Del|Del|D3 \u2190|\u2190|CB \u2193|\u2193|D0 \u2191|\u2191|C8 \u2192|\u2192|CD"
        };

        private static bool OskSticky(int c) { return c == 0x1D || c == 0x2A || c == 0x38; }

        private void OskBuild()
        {
            var stack = new StackPanel { Margin = new Thickness(8) };
            stack.Children.Add(new TextBlock
            {
                Text = "D-pad: choose   A: press   X: Backspace   Menu: Enter   B or Y: close   (Ctrl, Shift, Alt stay held until the next key)",
                FontSize = 15, Foreground = new SolidColorBrush(Color.FromArgb(255, 200, 200, 200)),
                HorizontalAlignment = HorizontalAlignment.Center, Margin = new Thickness(0, 0, 0, 6)
            });
            _oskCells = new Border[OskSpec.Length][];
            _oskText = new TextBlock[OskSpec.Length][];
            _oskCodes = new int[OskSpec.Length][];
            _oskLabels = new string[OskSpec.Length][];
            _oskShift = new string[OskSpec.Length][];
            for (int r = 0; r < OskSpec.Length; r++)
            {
                string[] t = OskSpec[r].Split(' ');
                _oskCells[r] = new Border[t.Length];
                _oskText[r] = new TextBlock[t.Length];
                _oskCodes[r] = new int[t.Length];
                _oskLabels[r] = new string[t.Length];
                _oskShift[r] = new string[t.Length];
                var row = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Center };
                for (int c = 0; c < t.Length; c++)
                {
                    // label|shifted|code; the shifted label can itself be "|", so split from both ends
                    string s = t[c];
                    int first = s.IndexOf('|'), last = s.LastIndexOf('|');
                    _oskLabels[r][c] = s.Substring(0, first);
                    _oskShift[r][c] = s.Substring(first + 1, last - first - 1);
                    _oskCodes[r][c] = Convert.ToInt32(s.Substring(last + 1), 16);
                    string label = _oskLabels[r][c];
                    double w = label == "Space" ? 200 : (label.Length > 1 && char.IsLetter(label[0]) ? 76 : 54);
                    var text = new TextBlock { Text = label, FontSize = 20, Foreground = new SolidColorBrush(Colors.White), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
                    var cell = new Border { Width = w, Height = 48, Margin = new Thickness(2), CornerRadius = new CornerRadius(4), Child = text };
                    _oskCells[r][c] = cell;
                    _oskText[r][c] = text;
                    row.Children.Add(cell);
                }
                stack.Children.Add(row);
            }
            _oskPanel = new Grid
            {
                Background = new SolidColorBrush(Color.FromArgb(235, 16, 16, 16)),
                VerticalAlignment = VerticalAlignment.Bottom, HorizontalAlignment = HorizontalAlignment.Stretch,
                Visibility = Visibility.Collapsed, IsHitTestVisible = false
            };
            _oskPanel.Children.Add(stack);
            VmGrid.Children.Add(_oskPanel);
        }

        private void OskPaint()
        {
            if (_oskCells == null) return;
            bool shift = _oskHeld.Contains(0x2A);
            for (int r = 0; r < _oskCells.Length; r++)
                for (int c = 0; c < _oskCells[r].Length; c++)
                {
                    bool sel = r == _oskR && c == _oskC;
                    bool held = _oskHeld.Contains(_oskCodes[r][c]);
                    _oskCells[r][c].Background = new SolidColorBrush(sel ? Color.FromArgb(255, 16, 124, 16) : held ? Color.FromArgb(255, 0, 99, 177) : Color.FromArgb(255, 43, 43, 43));
                    _oskText[r][c].Text = shift ? _oskShift[r][c] : _oskLabels[r][c];
                }
        }

        private void OskReleaseMods()
        {
            foreach (int c in _oskHeld) qemu_dll_key(c, 0);
            _oskHeld.Clear();
        }

        private void OskSetOpen(bool open)
        {
            if (_oskPanel == null) OskBuild();
            _oskOpen = open;
            _oskPanel.Visibility = open ? Visibility.Visible : Visibility.Collapsed;
            if (!open)
            {
                if (_oskDownCode >= 0) { qemu_dll_key(_oskDownCode, 0); _oskDownCode = -1; }
                OskReleaseMods();
            }
            OskPaint();
        }

        private void OskMove(int dr, int dc)
        {
            int r = Math.Max(0, Math.Min(_oskCells.Length - 1, _oskR + dr));
            int c;
            if (dr != 0)
            {
                // keep roughly the same place across rows of different length
                double frac = _oskCells[_oskR].Length > 1 ? (double)_oskC / (_oskCells[_oskR].Length - 1) : 0;
                c = (int)Math.Round(frac * (_oskCells[r].Length - 1));
            }
            else c = _oskC + dc;
            c = Math.Max(0, Math.Min(_oskCells[r].Length - 1, c));
            _oskR = r; _oskC = c;
            OskPaint();
        }

        // A pressed (down = true) or let go (down = false) on the chosen key.
        private void OskPress(bool down)
        {
            if (!down)
            {
                if (_oskDownCode >= 0) { qemu_dll_key(_oskDownCode, 0); _oskDownCode = -1; OskReleaseMods(); }
                OskPaint();
                return;
            }
            int code = _oskCodes[_oskR][_oskC];
            if (OskSticky(code))
            {
                if (_oskHeld.Remove(code)) qemu_dll_key(code, 0);
                else { _oskHeld.Add(code); qemu_dll_key(code, 1); }
            }
            else
            {
                if (_oskDownCode >= 0) qemu_dll_key(_oskDownCode, 0);
                _oskDownCode = code;
                qemu_dll_key(code, 1);
            }
            OskPaint();
        }

        private void PadTapKey(int code) { qemu_dll_key(code, 1); qemu_dll_key(code, 0); }

        // Held as long as the button is held; the guest makes its own key repeat.
        private void PadHoldKey(GamepadButtons pressed, GamepadButtons released, GamepadButtons btn, int code)
        {
            if ((pressed & btn) != 0 && _padKeysDown.Add(code)) qemu_dll_key(code, 1);
            if ((released & btn) != 0 && _padKeysDown.Remove(code)) qemu_dll_key(code, 0);
        }

        private void PadReleaseAll()
        {
            foreach (int c in _padKeysDown) qemu_dll_key(c, 0);
            _padKeysDown.Clear();
        }

        // Called when a virtual PC starts: forget everything from the last run.
        private void PadResetState()
        {
            _padPrev = GamepadButtons.None;
            _padMouseBits = 0;
            _padX = -1; _padY = -1; _padWheel = 0;
            _absX = 16384; _absY = 16384;   // pointer starts in the middle until the mouse or stick moves it
            _padLast = default(DateTime);
            _padKeysDown.Clear();
            _padRepeatBtn = GamepadButtons.None;
            _oskHeld.Clear();
            _oskDownCode = -1;
            _oskOpen = false;
            if (_oskPanel != null) _oskPanel.Visibility = Visibility.Collapsed;
        }

        private static double PadStick(double v)
        {
            const double dead = 0.18;
            double m = Math.Abs(v);
            if (m <= dead) return 0;
            double k = (m - dead) / (1.0 - dead);
            return Math.Sign(v) * k * k;          // gentle near the middle, fast at the edge
        }

        // Every timer tick (16 ms) while the virtual PC runs.
        private void PollPad()
        {
            Gamepad pad = null;
            try { if (Gamepad.Gamepads.Count > 0) pad = Gamepad.Gamepads[0]; } catch { }
            if (pad == null)
            {
                if (_padPrev != GamepadButtons.None || _padMouseBits != 0) { PadReleaseAll(); SetPadMouse(0); }
                _padPrev = GamepadButtons.None;
                return;
            }
            GamepadReading rd = pad.GetCurrentReading();
            DateTime now = DateTime.UtcNow;
            double dt = _padLast == default(DateTime) ? 0.016 : Math.Min(0.05, Math.Max(0.001, (now - _padLast).TotalSeconds));
            _padLast = now;

            // Both sticks pressed: mouse for games on and off
            const GamepadButtons sticks = GamepadButtons.LeftThumbstick | GamepadButtons.RightThumbstick;
            if ((rd.Buttons & sticks) == sticks && (_padPrev & sticks) != sticks)
            {
                _padPrev = rd.Buttons;
                ToggleGameMouse();
                return;
            }
            if (!_tablet) { PollPadGame(rd, dt); return; }

            // Left stick: pointer (the virtual PC uses an absolute pointer, 0..32767 across its screen)
            double sx = PadStick(rd.LeftThumbstickX), sy = PadStick(rd.LeftThumbstickY);
            if (sx != 0 || sy != 0)
            {
                if (_padX < 0) { _padX = _absX; _padY = _absY; }
                const double speed = 30000.0;   // full tilt crosses the screen in about a second
                _padX = Math.Max(0, Math.Min(32767, _padX + sx * speed * dt));
                _padY = Math.Max(0, Math.Min(32767, _padY - sy * speed * dt));
                _absX = (int)_padX; _absY = (int)_padY;
                _absDirty = true;
                SetDrawPointer(true);
            }
            else if (_padX >= 0 && (Math.Abs(_padX - _absX) > 1 || Math.Abs(_padY - _absY) > 1))
            {
                _padX = _absX; _padY = _absY;   // the real mouse moved the pointer: continue from there
            }

            // Right stick: scroll wheel
            double wy = PadStick(rd.RightThumbstickY);
            if (wy != 0)
            {
                _padWheel += wy * 10.0 * dt;    // up to 10 steps a second
                if (Math.Abs(_padWheel) >= 1) { _absWheel = _padWheel > 0 ? 1 : -1; _padWheel -= Math.Sign(_padWheel); _absDirty = true; }
            }
            else _padWheel = 0;

            GamepadButtons b = rd.Buttons;
            GamepadButtons pressed = b & ~_padPrev, released = _padPrev & ~b;
            _padPrev = b;

            if ((pressed & GamepadButtons.Y) != 0)
            {
                PadReleaseAll();
                SetPadMouse(0);
                OskSetOpen(!_oskOpen);
                return;
            }

            if (_oskOpen)
            {
                PollOsk(b, pressed, released, now);
                return;
            }

            // Keyboard closed: A/B are mouse buttons, the rest are keys
            int mouse = 0;
            if ((b & GamepadButtons.A) != 0) mouse |= 1;
            if ((b & GamepadButtons.B) != 0) mouse |= 2;
            SetPadMouse(mouse);
            PadHoldKey(pressed, released, GamepadButtons.DPadUp, ScUp);
            PadHoldKey(pressed, released, GamepadButtons.DPadDown, ScDown);
            PadHoldKey(pressed, released, GamepadButtons.DPadLeft, ScLeft);
            PadHoldKey(pressed, released, GamepadButtons.DPadRight, ScRight);
            PadHoldKey(pressed, released, GamepadButtons.X, ScBksp);
            PadHoldKey(pressed, released, GamepadButtons.Menu, ScEnter);
            PadHoldKey(pressed, released, GamepadButtons.View, ScEsc);
        }

        private void PollOsk(GamepadButtons b, GamepadButtons pressed, GamepadButtons released, DateTime now)
        {
            if ((pressed & GamepadButtons.B) != 0) { OskSetOpen(false); return; }
            if ((pressed & GamepadButtons.A) != 0) OskPress(true);
            if ((released & GamepadButtons.A) != 0) OskPress(false);
            if ((pressed & GamepadButtons.X) != 0) PadTapKey(ScBksp);
            if ((pressed & GamepadButtons.Menu) != 0) PadTapKey(ScEnter);
            if ((pressed & GamepadButtons.View) != 0) PadTapKey(ScEsc);
            // D-pad moves the selection, repeating while held
            GamepadButtons dirs = GamepadButtons.DPadUp | GamepadButtons.DPadDown | GamepadButtons.DPadLeft | GamepadButtons.DPadRight;
            GamepadButtons newDir = pressed & dirs;
            if (newDir != GamepadButtons.None)
            {
                _padRepeatBtn = newDir;
                _padRepeatAt = now.AddMilliseconds(400);
                OskStep(newDir);
            }
            else if (_padRepeatBtn != GamepadButtons.None && (b & _padRepeatBtn) == _padRepeatBtn && now >= _padRepeatAt)
            {
                _padRepeatAt = now.AddMilliseconds(110);
                OskStep(_padRepeatBtn);
            }
            else if ((b & _padRepeatBtn) != _padRepeatBtn) _padRepeatBtn = GamepadButtons.None;
        }

        // The controller while the mouse for games is on
        private double _padLookX, _padLookY;
        private void PollPadGame(GamepadReading rd, double dt)
        {
            GamepadButtons b = rd.Buttons;
            GamepadButtons pressed = b & ~_padPrev, released = _padPrev & ~b;
            _padPrev = b;
            if (_oskOpen || (pressed & GamepadButtons.Y) != 0)
            {
                // the on-screen keyboard works as always
                if ((pressed & GamepadButtons.Y) != 0) { PadReleaseAll(); SetPadMouse(0); OskSetOpen(!_oskOpen); return; }
                PollOsk(b, pressed, released, DateTime.UtcNow);
                return;
            }
            PadStickKey(rd.LeftThumbstickY > 0.35, 0x11);       // W
            PadStickKey(rd.LeftThumbstickY < -0.35, 0x1F);      // S
            PadStickKey(rd.LeftThumbstickX < -0.35, 0x1E);      // A
            PadStickKey(rd.LeftThumbstickX > 0.35, 0x20);       // D
            _padLookX += PadStick(rd.RightThumbstickX) * 1400 * dt;
            _padLookY -= PadStick(rd.RightThumbstickY) * 1000 * dt;
            int x = (int)_padLookX, y = (int)_padLookY;
            if (x != 0 || y != 0) { _padLookX -= x; _padLookY -= y; AddRel(x, y); }
            SetPadMouse((rd.RightTrigger > 0.4 ? 1 : 0) | (rd.LeftTrigger > 0.4 ? 2 : 0));
            if ((pressed & GamepadButtons.LeftShoulder) != 0) SendMouse(0, 0, 1);
            if ((pressed & GamepadButtons.RightShoulder) != 0) SendMouse(0, 0, -1);
            PadHoldKey(pressed, released, GamepadButtons.A, 0x39);          // Space
            PadHoldKey(pressed, released, GamepadButtons.B, 0x1D);          // left Ctrl
            PadHoldKey(pressed, released, GamepadButtons.X, 0x12);          // E
            PadHoldKey(pressed, released, GamepadButtons.DPadUp, ScUp);
            PadHoldKey(pressed, released, GamepadButtons.DPadDown, ScDown);
            PadHoldKey(pressed, released, GamepadButtons.DPadLeft, ScLeft);
            PadHoldKey(pressed, released, GamepadButtons.DPadRight, ScRight);
            PadHoldKey(pressed, released, GamepadButtons.Menu, ScEnter);
            PadHoldKey(pressed, released, GamepadButtons.View, ScEsc);
        }

        // A key that is held for as long as the stick points that way
        private void PadStickKey(bool on, int code)
        {
            if (on) { if (_padKeysDown.Add(code)) qemu_dll_key(code, 1); }
            else if (_padKeysDown.Remove(code)) qemu_dll_key(code, 0);
        }

        private void OskStep(GamepadButtons d)
        {
            if ((d & GamepadButtons.DPadUp) != 0) OskMove(-1, 0);
            else if ((d & GamepadButtons.DPadDown) != 0) OskMove(1, 0);
            else if ((d & GamepadButtons.DPadLeft) != 0) OskMove(0, -1);
            else if ((d & GamepadButtons.DPadRight) != 0) OskMove(0, 1);
        }

        private void SetPadMouse(int bits)
        {
            if (bits == _padMouseBits) return;
            _mouseButtons = (_mouseButtons & ~_padMouseBits) | bits;
            _padMouseBits = bits;
            if (_tablet) _absDirty = true;
            else qemu_dll_mouse(0, 0, 0, _mouseButtons);
        }
    }
}
