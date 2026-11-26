using System.ComponentModel;
using System.Diagnostics;
using Monitor.Service.Native;

namespace Monitor.Service.Workers;

/// <summary>Keeps Monitor.Tray.exe running in the console user's session (checked every 5 s and on logon/resume).</summary>
public sealed class TrayWatchdog(Signals signals, ILogger<TrayWatchdog> log) : BackgroundService
{
    private const string TrayProcess = "Monitor.Tray";
    private readonly string _trayExe = Path.Combine(AppContext.BaseDirectory, TrayProcess + ".exe");
    private DateTime _lastError = DateTime.MinValue;

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        if (!File.Exists(_trayExe))
        {
            log.LogError("Tray app not found at {Path}", _trayExe);
            return;
        }
        while (!ct.IsCancellationRequested)
        {
            try { Check(); }
            catch (Exception e) when (e is Win32Exception or InvalidOperationException)
            {
                if (DateTime.UtcNow - _lastError > TimeSpan.FromMinutes(10))
                {
                    log.LogWarning("Could not start tray app: {Message}", e.Message);
                    _lastError = DateTime.UtcNow;
                }
            }
            try { await signals.TrayCheck.WaitAsync(TimeSpan.FromSeconds(5), ct); }
            catch (OperationCanceledException) { return; }
        }
    }

    private void Check()
    {
        var session = Win32.WTSGetActiveConsoleSessionId();
        if (session is Win32.InvalidSessionId or 0) return;
        var running = Process.GetProcessesByName(TrayProcess);
        try
        {
            if (running.Any(p => p.SessionId == session)) return;
        }
        finally
        {
            foreach (var p in running) p.Dispose();
        }
        if (TrayLauncher.Launch(session, _trayExe) is { } pid)
            log.LogInformation("Started tray app (pid {Pid}) in session {Session}", pid, session);
    }
}
