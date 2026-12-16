using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text;

namespace Monitor.Core.Ipc;

/// <summary>Finds which executable is on the other end of a named pipe (used to reject impostors on both sides).</summary>
public static class PipePeer
{
    private const uint ProcessQueryLimitedInformation = 0x1000;

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetNamedPipeServerProcessId(IntPtr pipe, out uint serverProcessId);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetNamedPipeClientProcessId(IntPtr pipe, out uint clientProcessId);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool QueryFullProcessImageName(IntPtr process, uint flags, StringBuilder name, ref uint size);

    private const uint ScManagerConnect = 0x0001, ServiceQueryStatus = 0x0004, ScStatusProcessInfo = 0;

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenSCManager(string? machine, string? database, uint access);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenService(IntPtr scm, string name, uint access);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool CloseServiceHandle(IntPtr handle);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool QueryServiceStatusEx(IntPtr service, uint infoLevel, byte[] buffer, int size, out int needed);

    /// <summary>Process id of a running Windows service (0 if not running / not found). Needs only SERVICE_QUERY_STATUS.</summary>
    public static uint ServicePid(string serviceName)
    {
        var scm = OpenSCManager(null, null, ScManagerConnect);
        if (scm == IntPtr.Zero) return 0;
        try
        {
            var svc = OpenService(scm, serviceName, ServiceQueryStatus);
            if (svc == IntPtr.Zero) return 0;
            try
            {
                var buf = new byte[36]; // SERVICE_STATUS_PROCESS
                return QueryServiceStatusEx(svc, ScStatusProcessInfo, buf, buf.Length, out _) ? BitConverter.ToUInt32(buf, 28) : 0;
            }
            finally
            {
                CloseServiceHandle(svc);
            }
        }
        finally
        {
            CloseServiceHandle(scm);
        }
    }

    /// <summary>
    /// True when the pipe server is the running Windows service <paramref name="serviceName"/>. Compares process ids
    /// via the Service Control Manager, so no access to the SYSTEM-owned server process is needed.
    /// </summary>
    public static bool ServerIsService(NamedPipeClientStream pipe, string serviceName) =>
        GetNamedPipeServerProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out var pid)
        && pid != 0 && pid == ServicePid(serviceName);

    public static string? ServerImagePath(NamedPipeClientStream pipe) =>
        GetNamedPipeServerProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out var pid) ? ImagePath(pid) : null;

    /// <summary>Process id of the client on the other end (0 if unknown).</summary>
    public static uint ClientProcessId(NamedPipeServerStream pipe) =>
        GetNamedPipeClientProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out var pid) ? pid : 0;

    public static string? ClientImagePath(NamedPipeServerStream pipe) =>
        GetNamedPipeClientProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out var pid) ? ImagePath(pid) : null;

    public static string? ImagePath(uint pid)
    {
        var h = OpenProcess(ProcessQueryLimitedInformation, false, pid);
        if (h == IntPtr.Zero) return null;
        try
        {
            var sb = new StringBuilder(1024);
            var size = (uint)sb.Capacity;
            return QueryFullProcessImageName(h, 0, sb, ref size) ? sb.ToString() : null;
        }
        finally
        {
            CloseHandle(h);
        }
    }

    /// <summary>True when <paramref name="imagePath"/> is <paramref name="exeName"/> inside <paramref name="folder"/>.</summary>
    public static bool IsInFolder(string? imagePath, string folder, string exeName)
    {
        if (imagePath is null) return false;
        var full = Path.GetFullPath(imagePath);
        return string.Equals(Path.GetDirectoryName(full)?.TrimEnd('\\'), Path.GetFullPath(folder).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)
               && string.Equals(Path.GetFileName(full), exeName, StringComparison.OrdinalIgnoreCase);
    }
}
