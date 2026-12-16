namespace Monitor.Core.Api;

public class AgentStateDto
{
    public long DeviceId { get; set; }
    public string State { get; set; } = DeviceStates.OffDuty;
    public long? LockEventId { get; set; }
    public string? LockStatus { get; set; }
    /// <summary>Lock screen text when the server started the lock (the daily idle limit); null = the laptop's own text.</summary>
    public string? LockMessage { get; set; }
    public AgentConfig? Config { get; set; }
    public string? ConfigVersion { get; set; }
    public DateTimeOffset? ServerTime { get; set; }
}

public sealed class RegisterResponse : AgentStateDto
{
    public string DeviceToken { get; set; } = "";
}

public sealed class HeartbeatResponse
{
    public DateTimeOffset ServerTime { get; set; }
    public string State { get; set; } = DeviceStates.OffDuty;
    public string ConfigVersion { get; set; } = "";
}

/// <summary>One app or web span (server EventIn).</summary>
public sealed class ActivityEvent
{
    public string Source { get; set; } = "app";
    public DateTimeOffset StartedAt { get; set; }
    public DateTimeOffset EndedAt { get; set; }
    public string? AppName { get; set; }
    public string? WindowTitle { get; set; }
    public string? Domain { get; set; }
    /// <summary>Page link, only with tracking.record_links.</summary>
    public string? Url { get; set; }
    public bool IsIdle { get; set; }
}

/// <summary>Something open: a window, a browser tab or a program (server OpenItemIn).</summary>
public sealed class OpenItemDto
{
    public string Kind { get; set; } = "window";
    public string Item { get; set; } = "";
    public string? AppName { get; set; }
    public string? Title { get; set; }
    public string? Domain { get; set; }
    /// <summary>Page link, only with tracking.record_links.</summary>
    public string? Url { get; set; }
    public bool System { get; set; }
    public int SoundSec { get; set; }
    public DateTimeOffset StartedAt { get; set; }
    public DateTimeOffset EndedAt { get; set; }
}

public sealed class LockEventResponse
{
    public string Action { get; set; } = "none";
    public long? LockEventId { get; set; }
    public double WorkingGapMin { get; set; }
    public string Reason { get; set; } = "";
    public string? Message { get; set; }
    public List<string>? Reasons { get; set; }
}

public sealed class UnlockRequestResponse
{
    public long UnlockRequestId { get; set; }
    public long LockEventId { get; set; }
    public string Status { get; set; } = "";
}

public sealed class ScreenshotResponse
{
    public bool Stored { get; set; }
    public string? Id { get; set; }
    public string? Reason { get; set; }
}

/// <summary>A WebSocket message from the server: hello, state.changed, config.updated, unlock.approved, unlock.rejected, pong.</summary>
public sealed class ServerMessage : AgentStateDto
{
    public string Type { get; set; } = "";
    public string? Comment { get; set; }
}
