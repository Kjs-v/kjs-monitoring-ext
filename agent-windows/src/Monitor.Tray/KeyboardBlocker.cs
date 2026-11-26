using System.Runtime.InteropServices;

namespace Monitor.Tray;

/// <summary>
/// Low-level keyboard hook active only while the lock screen is shown. Blocks Win keys, Alt+Tab, Alt+Esc,
/// Ctrl+Esc, Alt+F4 and Ctrl+Shift+Esc. Normal typing (reason text) passes through.
/// Ctrl+Alt+Del cannot be blocked by any app; the lock screen re-appears at the next sign-in.
/// </summary>
internal sealed class KeyboardBlocker : IDisposable
{
    private const uint VK_TAB = 0x09, VK_ESCAPE = 0x1B, VK_F4 = 0x73, VK_LWIN = 0x5B, VK_RWIN = 0x5C, VK_APPS = 0x5D;
    private const uint VK_CONTROL = 0x11, VK_SHIFT = 0x10;

    private readonly Native.LowLevelKeyboardProc _proc; // keep a reference: the hook must not be collected
    private IntPtr _hook;

    [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int vKey);

    public KeyboardBlocker()
    {
        _proc = HookProc;
        _hook = Native.SetWindowsHookEx(Native.WH_KEYBOARD_LL, _proc, Native.GetModuleHandle(null), 0);
        if (_hook == IntPtr.Zero) TrayLog.Info($"Keyboard hook failed: {Marshal.GetLastWin32Error()}");
    }

    private IntPtr HookProc(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && (wParam == Native.WM_KEYDOWN || wParam == Native.WM_SYSKEYDOWN || wParam == 0x0101 || wParam == 0x0105))
        {
            var k = Marshal.PtrToStructure<Native.KBDLLHOOKSTRUCT>(lParam);
            var alt = (k.flags & Native.LLKHF_ALTDOWN) != 0;
            var ctrl = (GetAsyncKeyState((int)VK_CONTROL) & 0x8000) != 0;
            var shift = (GetAsyncKeyState((int)VK_SHIFT) & 0x8000) != 0;
            var block = k.vkCode is VK_LWIN or VK_RWIN or VK_APPS
                        || (alt && k.vkCode is VK_TAB or VK_ESCAPE or VK_F4)
                        || (ctrl && k.vkCode == VK_ESCAPE)
                        || (ctrl && shift && k.vkCode == VK_ESCAPE);
            if (block) return 1;
        }
        return Native.CallNextHookEx(_hook, nCode, wParam, lParam);
    }

    public void Dispose()
    {
        if (_hook != IntPtr.Zero)
        {
            Native.UnhookWindowsHookEx(_hook);
            _hook = IntPtr.Zero;
        }
    }
}
