namespace Monitor.Core;

/// <summary>Where the agent keeps its files. Production: %ProgramData%\MonitorAgent (SYSTEM + Administrators only).</summary>
public static class AgentPaths
{
    public const string ServiceName = "MonitorAgent";
    public const string PipeName = "MonitorAgent.v1";

    /// <summary>Set MONITOR_AGENT_DATA to use another folder (development, tests).</summary>
    public static string DataDir
    {
        get
        {
            var dir = Environment.GetEnvironmentVariable("MONITOR_AGENT_DATA");
            if (string.IsNullOrWhiteSpace(dir))
                dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "MonitorAgent");
            Directory.CreateDirectory(dir);
            return dir;
        }
    }

    public static string SettingsFile => Path.Combine(DataDir, "agent.json");
    public static string TokenFile => Path.Combine(DataDir, "device.token");
    public static string DatabaseFile => Path.Combine(DataDir, "agent.db");
    public static string ShotsDir => Directory.CreateDirectory(Path.Combine(DataDir, "shots")).FullName;
    public static string LogsDir => Directory.CreateDirectory(Path.Combine(DataDir, "logs")).FullName;

    /// <summary>
    /// True when MONITOR_AGENT_DEV=1 in a Debug build: skips pipe caller checks so the parts can run from separate
    /// bin folders. Always false in Release: the tray and native host inherit the user's environment, so a user could
    /// otherwise switch the checks off.
    /// </summary>
#if DEBUG
    public static bool DevMode => Environment.GetEnvironmentVariable("MONITOR_AGENT_DEV") == "1";
#else
    public static bool DevMode => false;
#endif
}
