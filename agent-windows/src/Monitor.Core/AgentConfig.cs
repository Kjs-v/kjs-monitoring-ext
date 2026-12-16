namespace Monitor.Core;

/// <summary>Server states (server/app/models.py DeviceState).</summary>
public static class DeviceStates
{
    public const string OffDuty = "OFF_DUTY";
    public const string Working = "WORKING";
    public const string Break = "BREAK";
    /// <summary>In a meeting (online or offline): not tracked and never locked, not even with idle_lock_always.</summary>
    public const string Meeting = "MEETING";
    public const string Locked = "LOCKED";
}

/// <summary>Mirror of MonitoringConfig.agent_payload() on the server. Unknown fields are ignored.</summary>
public sealed class AgentConfig
{
    public TrackingConfig Tracking { get; set; } = new();
    public LockConfig Lock { get; set; } = new();
    public string Timezone { get; set; } = "Asia/Kolkata";
}

public sealed class TrackingConfig
{
    public bool Enabled { get; set; } = true;
    public bool ScreenshotEnabled { get; set; } = true;
    public int ScreenshotIntervalMin { get; set; } = 10;
    public int ScreenshotJitterSec { get; set; } = 30;
    public int ScreenshotQuality { get; set; } = 70;
    public int ScreenshotMaxWidth { get; set; } = 1920;
    public bool ScreenshotPerMonitor { get; set; }
    public int ActivitySampleSec { get; set; } = 10;
    public int ActivityBatchSec { get; set; } = 120;
    public bool RecordLinks { get; set; }
    public bool OpenItemsEnabled { get; set; }
    public int OpenItemsSampleSec { get; set; } = 2;
    public int OpenItemsSec { get; set; } = 60;
    public bool BackgroundPrograms { get; set; }
    public int IdleThresholdMin { get; set; } = 5;
    public int HeartbeatSec { get; set; } = 120;
    public List<string> BrowserProcesses { get; set; } = ["chrome.exe", "msedge.exe"];
}

public sealed class LockConfig
{
    public bool Enabled { get; set; } = true;
    public int ThresholdMin { get; set; } = 20;
    /// <summary>Lock (admin approval) after this many working minutes without input (0 = off).</summary>
    public int IdleLockMin { get; set; }
    /// <summary>Idle time locks in every state, not only while working.</summary>
    public bool IdleLockAlways { get; set; }
    public string IdleMessage { get; set; } = "This laptop was not used for too long.";
    public List<string> Reasons { get; set; } = ["meeting", "client_visit", "power_cut", "system_issue", "other"];
    public string Message { get; set; } = "This laptop was closed for more than 20 minutes during working time.";
}
