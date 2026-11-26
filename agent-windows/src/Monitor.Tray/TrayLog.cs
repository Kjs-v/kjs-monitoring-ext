using Microsoft.Extensions.Logging;
using Monitor.Core.Logging;

namespace Monitor.Tray;

/// <summary>Tray log in %LocalAppData%\MonitorAgent\logs (the ProgramData folder is not writable for the user).</summary>
internal static class TrayLog
{
    private static readonly FileLoggerProvider Provider = new(
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MonitorAgent", "logs"), "tray");

    private static readonly ILogger Logger = Provider.CreateLogger("Tray");

    public static void Info(string message) => Logger.LogInformation("{Message}", message);

    public static void Error(Exception e, string message) => Logger.LogError(e, "{Message}", message);
}
