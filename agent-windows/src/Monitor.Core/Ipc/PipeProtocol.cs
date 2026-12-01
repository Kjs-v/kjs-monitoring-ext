using System.Text;
using Monitor.Core.Api;

namespace Monitor.Core.Ipc;

/// <summary>Message types on the local named pipe (one JSON object per line).</summary>
public static class PipeTypes
{
    // client -> service
    public const string Hello = "hello";            // role: "tray" | "native"
    public const string Events = "events";          // events[]
    public const string OpenItems = "open_items";   // open_items[]
    public const string Screenshot = "screenshot";  // taken_at, monitor_count, monitor, image_base64
    public const string UnlockRequest = "unlock.request"; // reason_code, reason_text
    public const string Lid = "lid";                // lid_open, at
    public const string Idle = "idle";              // at = when the idle time began
    public const string Ping = "ping";

    // service -> client
    public const string Status = "status";          // state, tracking, idle_lock, config, lock_screen
}

public static class LockPhases
{
    /// <summary>Gap detected, waiting for the server's answer (also shown while offline).</summary>
    public const string Checking = "checking";
    /// <summary>Locked: employee must choose a reason and send a request.</summary>
    public const string ChooseReason = "choose_reason";
    /// <summary>Request sent; waiting for an admin.</summary>
    public const string Pending = "pending";
    /// <summary>Admin rejected; employee may send a new request.</summary>
    public const string Rejected = "rejected";
}

/// <summary>What the tray must show on the lock screen. Null = no lock screen.</summary>
public sealed class LockScreenInfo
{
    public string Phase { get; set; } = LockPhases.Checking;
    public string Message { get; set; } = "";
    public List<string> Reasons { get; set; } = [];
    public string? Comment { get; set; }
    public string? Error { get; set; }
    public bool Online { get; set; }
}

/// <summary>Single flat envelope; only the fields of the given <see cref="Type"/> are set.</summary>
public sealed class PipeMessage
{
    public string Type { get; set; } = "";

    // hello
    public string? Role { get; set; }
    public int? Pid { get; set; }

    // status
    public string? State { get; set; }
    public bool? Tracking { get; set; }
    /// <summary>Count idle time now (see AgentRuntime.IdleLockOn).</summary>
    public bool? IdleLock { get; set; }
    public AgentConfig? Config { get; set; }
    public LockScreenInfo? LockScreen { get; set; }

    // events
    public List<ActivityEvent>? Events { get; set; }

    // open_items
    public List<OpenItemDto>? OpenItems { get; set; }

    // screenshot
    public DateTimeOffset? TakenAt { get; set; }
    public int? MonitorCount { get; set; }
    /// <summary>1 = first monitor; null = all monitors in this picture.</summary>
    public int? Monitor { get; set; }
    public string? ImageBase64 { get; set; }

    // unlock.request
    public string? ReasonCode { get; set; }
    public string? ReasonText { get; set; }

    // lid, idle
    public bool? LidOpen { get; set; }
    public DateTimeOffset? At { get; set; }
}

/// <summary>Newline-delimited JSON over any duplex stream (named pipe).</summary>
public sealed class PipeChannel(Stream stream) : IDisposable
{
    /// <summary>Large enough for a base64 screenshot (server limit 5 MB).</summary>
    public const int MaxLineChars = 8 * 1024 * 1024;

    private readonly StreamReader _reader = new(stream, new UTF8Encoding(false), false, 64 * 1024, leaveOpen: true);
    private readonly StreamWriter _writer = new(stream, new UTF8Encoding(false), 64 * 1024, leaveOpen: true) { AutoFlush = false };
    private readonly SemaphoreSlim _writeGate = new(1, 1);

    public async Task<PipeMessage?> ReadAsync(CancellationToken ct)
    {
        while (true)
        {
            // ReadLineAsync has no length limit, so read with a cap.
            var line = await ReadLineCappedAsync(ct);
            if (line is null) return null;
            if (line.Length == 0) continue;
            return Json.Deserialize<PipeMessage>(line);
        }
    }

    private async Task<string?> ReadLineCappedAsync(CancellationToken ct)
    {
        var sb = new StringBuilder();
        var buffer = new char[8192];
        while (true)
        {
            if (_pending.Length > 0)
            {
                var idx = _pending.IndexOf('\n');
                if (idx >= 0)
                {
                    sb.Append(_pending, 0, idx);
                    _pending = _pending[(idx + 1)..];
                    return sb.ToString().TrimEnd('\r');
                }
                sb.Append(_pending);
                _pending = "";
            }
            if (sb.Length > MaxLineChars) throw new InvalidDataException("pipe message too large");
            var n = await _reader.ReadAsync(buffer.AsMemory(), ct);
            if (n == 0) return sb.Length > 0 ? sb.ToString() : null;
            _pending = new string(buffer, 0, n);
        }
    }

    private string _pending = "";

    public async Task WriteAsync(PipeMessage msg, CancellationToken ct)
    {
        var line = Json.Serialize(msg);
        await _writeGate.WaitAsync(ct);
        try
        {
            await _writer.WriteAsync(line.AsMemory(), ct);
            await _writer.WriteAsync("\n".AsMemory(), ct);
            await _writer.FlushAsync(ct);
        }
        finally
        {
            _writeGate.Release();
        }
    }

    public void Dispose()
    {
        _reader.Dispose();
        _writer.Dispose();
        _writeGate.Dispose();
    }
}
