using System.ComponentModel;
using System.Runtime.InteropServices;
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
            if (Win32.CreateEnvironmentBlock(out var userEnv, primary, false))
            {
                // The user controls their own environment: strip what could load code into the tray or change its checks.
                try { env = ToBlock(FilterEnvironment(FromBlock(userEnv))); }
                finally { Win32.DestroyEnvironmentBlock(userEnv); }
            }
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
            if (env != IntPtr.Zero) Marshal.FreeHGlobal(env);
            if (primary != IntPtr.Zero) Win32.CloseHandle(primary);
            Win32.CloseHandle(userToken);
        }
    }

    private static readonly string[] BlockedPrefixes = ["DOTNET_", "COR", "COMPLUS_", "MONITOR_AGENT_"]; // COR covers CORECLR_

    /// <summary>
    /// Drops "NAME=value" entries that configure the .NET runtime (startup hooks, profilers, host probing) or the agent.
    /// Entries such as "=C:=C:\" (per-drive current directories) are kept.
    /// </summary>
    internal static List<string> FilterEnvironment(IEnumerable<string> entries) =>
        [.. entries.Where(e =>
        {
            var name = e.Split('=', 2)[0];
            return name.Length == 0 || !BlockedPrefixes.Any(p => name.StartsWith(p, StringComparison.OrdinalIgnoreCase));
        })];

    /// <summary>Reads a Unicode environment block ("A=1\0B=2\0\0").</summary>
    private static List<string> FromBlock(IntPtr block)
    {
        var list = new List<string>();
        var p = block;
        while (Marshal.PtrToStringUni(p) is { Length: > 0 } entry)
        {
            list.Add(entry);
            p += (entry.Length + 1) * sizeof(char);
        }
        return list;
    }

    /// <summary>Unicode environment block for CreateProcessAsUser; free with Marshal.FreeHGlobal.</summary>
    private static IntPtr ToBlock(List<string> entries) =>
        Marshal.StringToHGlobalUni(string.Concat(entries.Select(e => e + "\0")) + "\0");
}
