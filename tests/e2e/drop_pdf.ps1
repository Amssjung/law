# Opt-in only. Never drop on a window outside the specific desktop test process.
param([int]$AppProcessId, [string]$TestPdf)
$ErrorActionPreference = 'Stop'
$app = Get-Process -Id $AppProcessId
$expected = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\desktop\src-tauri\target\debug\desktop.exe").Path
if ($app.Path -ne $expected -or $app.MainWindowHandle -eq 0) { throw 'Test app unavailable' }
if ((Split-Path -Leaf $TestPdf) -ne 'm3-drop.pdf' -or !(Test-Path -LiteralPath $TestPdf -PathType Leaf)) { throw 'Missing sample' }
Add-Type -AssemblyName System.Windows.Forms
Add-Type -ReferencedAssemblies System.Windows.Forms,System.Drawing -TypeDefinition @"
using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;
public class PdfDrop {
    [DllImport("user32.dll")] static extern void mouse_event(uint flags, int x, int y, uint data, IntPtr extra);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint flags);
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point pt);
    [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out Rect rect);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    public static void Run(IntPtr target, string file) {
        Application.OleRequired();
        Rect bounds;
        if (GetForegroundWindow() != target) {
            SetForegroundWindow(target);
            System.Threading.Thread.Sleep(250);
        }
        if (!GetWindowRect(target, out bounds) || GetForegroundWindow() != target) throw new Exception("Test window is not in front");
        Point center = new Point((bounds.Left + bounds.Right)/2, (bounds.Top + bounds.Bottom)/2);
        Point previous = Cursor.Position;
        if (GetAncestor(WindowFromPoint(center), 2) != target) throw new Exception("Test window obscured");
        using (var source = new Form { ShowInTaskbar=false, FormBorderStyle=FormBorderStyle.None,
                    StartPosition=FormStartPosition.Manual, Bounds=new Rectangle(center.X-90, center.Y-70, 32, 32) }) {
            source.Show();
            source.Activate();
            Application.DoEvents();
            var start = new Point(source.Left + 10, source.Top + 10);
            var data = new DataObject();
            data.SetFileDropList(new System.Collections.Specialized.StringCollection { file });
            source.QueryContinueDrag += delegate(object sender, QueryContinueDragEventArgs e) {
                var active = GetForegroundWindow();
                if (e.EscapePressed || (active != target && active != source.Handle) ||
                    (e.Action == DragAction.Drop && GetAncestor(WindowFromPoint(Cursor.Position), 2) != target))
                    e.Action = DragAction.Cancel;
            };
            if (GetForegroundWindow() != source.Handle || WindowFromPoint(start) != source.Handle ||
                Control.MouseButtons != MouseButtons.None) throw new Exception("Test source unavailable");
            int held = 0;
            Action release = delegate {
                if (System.Threading.Interlocked.Exchange(ref held, 0) == 1) mouse_event(4, 0, 0, 0, IntPtr.Zero);
            };
            try {
                Cursor.Position = start;
                if (WindowFromPoint(Cursor.Position) != source.Handle) throw new Exception("Test source obscured");
                held = 1;
                mouse_event(2, 0, 0, 0, IntPtr.Zero);
                System.Threading.Thread.Sleep(70);
                Application.DoEvents();
                // OLE owns the message loop while dragging, so release on a separate timer.
                using (var timer = new System.Threading.Timer(delegate {
                    if (Cursor.Position == start && GetAncestor(WindowFromPoint(center), 2) == target)
                        Cursor.Position = center;
                    release();
                }, null, 300, -1)) {
                    var result = source.DoDragDrop(data, DragDropEffects.Copy);
                    Console.WriteLine("Windows OLE drop result: " + result);
                    if (result != DragDropEffects.Copy) throw new Exception("Native drop failed");
                }
            } finally {
                release();
                if (Cursor.Position == center || Cursor.Position == start) Cursor.Position = previous;
            }
        }
    }
}
"@
[PdfDrop]::Run($app.MainWindowHandle, $TestPdf)
