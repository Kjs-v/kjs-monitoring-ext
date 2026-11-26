using System.ComponentModel;
using System.Text;

namespace Monitor.Service.Native;

/// <summary>Starts Monitor.Tray.exe in the signed-in user's session from the LocalSystem service.</summary>
internal static class TrayLauncher
{
    private const uint MaximumAllowed = 0x02000000;
    private const int SecurityImpersonation = 2;
    private const int TokenPrimary = 1;
    private const uint CreateUnicodeEnvironment = 0x00000400;
    private const uint NormalPriorityClass = 0x00000020;

    /// <returns>process id, or null when nobody is signed in on the console.</returns>
    public static int? Launch(uint sessionId, string exePath)
    {
        if (!Win32.WTSQueryUserToken(sessionId, out var userToken)) return null; // no user signed in
        var primary = IntPtr.Zero;
        var env = IntPtr.Zero;
        try
        {
            if (!Win32.DuplicateTokenEx(userToken, MaximumAllowed, IntPtr.Zero, SecurityImpersonation, TokenPrimary, out primary))
                throw new Win32Exception();
            if (!Win32.CreateEnvironmentBlock(out env, primary, false)) env = IntPtr.Zero;
            var si = new Win32.StartupInfo { cb = System.Runtime.InteropServices.Marshal.SizeOf<Win32.StartupInfo>(), lpDesktop = @"winsta0\default" };
            var cmd = new StringBuilder($"\"{exePath}\"");
            if (!Win32.CreateProcessAsUser(primary, exePath, cmd, IntPtr.Zero, IntPtr.Zero, false,
                    CreateUnicodeEnvironment | NormalPriorityClass, env, Path.GetDirectoryName(exePath), ref si, out var pi))
                throw new Win32Exception();
            Win32.CloseHandle(pi.hThread);
            Win32.CloseHandle(pi.hProcess);
            return pi.dwProcessId;
        }
        finally
        {
            if (env != IntPtr.Zero) Win32.DestroyEnvironmentBlock(env);
            if (primary != IntPtr.Zero) Win32.CloseHandle(primary);
            Win32.CloseHandle(userToken);
        }
    }
}
