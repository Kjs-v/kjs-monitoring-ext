using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Service.Native;

namespace Monitor.Service.Workers;

/// <summary>
/// Named-pipe server for the tray app (activity, screenshots, lid, unlock requests) and the browser native host
/// (web activity). Pushes a status message to every client whenever the runtime changes.
/// Only executables from the agent's own install folder may connect (except in dev mode).
/// </summary>
public sealed class TrayHub : BackgroundService
{
    private const int MaxImageBytes = 5 * 1024 * 1024;
    private readonly AgentRuntime _runtime;
    private readonly LocalStore _store;
    private readonly GapWorker _gaps;
    private readonly OpenItemQueue _openItems;
    private readonly Signals _signals;
    private readonly ILogger<TrayHub> _log;
    private readonly ConcurrentDictionary<Client, byte> _clients = new();
    private readonly string _installDir = Path.GetFullPath(AppContext.BaseDirectory).TrimEnd('\\');

    public TrayHub(AgentRuntime runtime, LocalStore store, GapWorker gaps, OpenItemQueue openItems, Signals signals, ILogger<TrayHub> log)
    {
        _runtime = runtime;
        _store = store;
        _gaps = gaps;
        _openItems = openItems;
        _signals = signals;
        _log = log;
        _runtime.Changed += () => _ = BroadcastAsync();
    }

    public bool TrayConnected => _clients.Keys.Any(c => c.Role == "tray");

    private sealed class Client(PipeChannel channel, string expectedRole)
    {
        public PipeChannel Channel { get; } = channel;
        public string ExpectedRole { get; } = expectedRole;
        public string? Role { get; set; }
    }

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        var first = true;
        while (!ct.IsCancellationRequested)
        {
            NamedPipeServerStream pipe;
            try
            {
                // The first instance must be ours: if another process already owns the name, fail instead of sharing it.
                var options = PipeOptions.Asynchronous | (first ? PipeOptions.FirstPipeInstance : PipeOptions.None);
                pipe = NamedPipeServerStreamAcl.Create(AgentPaths.PipeName, PipeDirection.InOut,
                    NamedPipeServerStream.MaxAllowedServerInstances, PipeTransmissionMode.Byte, options,
                    64 * 1024, 64 * 1024, PipeAcl(AgentPaths.DevMode));
                first = false;
                await pipe.WaitForConnectionAsync(ct);
            }
            catch (OperationCanceledException) { return; }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException)
            {
                _log.LogWarning("Pipe error (another process owns the pipe name?): {Message}", e.Message);
                await Task.Delay(1000, ct).ContinueWith(_ => { }, CancellationToken.None);
                continue;
            }
            _ = Task.Run(() => ServeAsync(pipe, ct), ct);
        }
    }

    internal static PipeSecurity PipeAcl(bool devMode)
    {
        var sec = new PipeSecurity();
        sec.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        sec.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        // Users may connect, read and write, but not create instances of this pipe (no CreateNewInstance).
        sec.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.AuthenticatedUserSid, null),
            PipeClient.UserRights, AccessControlType.Allow));
        if (devMode && WindowsIdentity.GetCurrent().User is { } me) // dev runs as a normal user
            sec.AddAccessRule(new PipeAccessRule(me, PipeAccessRights.FullControl, AccessControlType.Allow));
        return sec;
    }

    /// <summary>"tray" / "native" from the caller's exe; null = not allowed.</summary>
    private string? CallerRole(NamedPipeServerStream pipe)
    {
        if (AgentPaths.DevMode) return "*";
        var path = PipePeer.ClientImagePath(pipe);
        if (path is null) return null;
        var dir = Path.GetDirectoryName(Path.GetFullPath(path))?.TrimEnd('\\');
        if (!string.Equals(dir, _installDir, StringComparison.OrdinalIgnoreCase)) return null;
        return Path.GetFileName(path).ToLowerInvariant() switch
        {
            "monitor.tray.exe" => "tray",
            "monitor.nativehost.exe" => "native",
            _ => null,
        };
    }

    private async Task ServeAsync(NamedPipeServerStream pipe, CancellationToken ct)
    {
        using (pipe)
        {
            var expected = CallerRole(pipe);
            if (expected is null)
            {
                _log.LogWarning("Rejected pipe client from outside the install folder");
                return;
            }
            using var channel = new PipeChannel(pipe);
            var client = new Client(channel, expected);
            try
            {
                while (await channel.ReadAsync(ct) is { } msg)
                {
                    if (client.Role is null)
                    {
                        if (msg.Type != PipeTypes.Hello || msg.Role is not ("tray" or "native")) return;
                        if (client.ExpectedRole != "*" && client.ExpectedRole != msg.Role) return;
                        client.Role = msg.Role;
                        _clients[client] = 0;
                        await channel.WriteAsync(_runtime.StatusMessage(), ct);
                        continue;
                    }
                    await HandleAsync(client, msg, ct);
                }
            }
            catch (Exception e) when (e is IOException or InvalidDataException or System.Text.Json.JsonException or OperationCanceledException)
            {
            }
            finally
            {
                _clients.TryRemove(client, out _);
            }
        }
    }

    private async Task HandleAsync(Client client, PipeMessage msg, CancellationToken ct)
    {
        switch (msg.Type)
        {
            case PipeTypes.Events when msg.Events is { Count: > 0 }:
                if (!_runtime.Tracking) return;
                var source = client.Role == "native" ? "web" : "app";
                var events = msg.Events.Where(e => e is not null && e.Source == source && e.EndedAt > e.StartedAt)
                    .Take(5000)
                    .Select(e => new ActivityEvent
                    {
                        Source = source,
                        StartedAt = _runtime.ToServerTime(e.StartedAt),
                        EndedAt = _runtime.ToServerTime(e.EndedAt),
                        AppName = Cap(e.AppName, 500),
                        WindowTitle = Cap(e.WindowTitle, 2000),
                        Domain = Cap(e.Domain, 500),
                        Url = source == "web" && _runtime.Config.Tracking.RecordLinks ? Cap(e.Url, 1000) : null,
                        IsIdle = e.IsIdle,
                    }).ToList();
                if (events.Count > 0) _store.EnqueueEvents(events);
                break;

            case PipeTypes.OpenItems when msg.OpenItems is { Count: > 0 } opened:
                // The last part of a working period arrives just after it ended: the server cuts it to working time.
                var cfg = _runtime.Config.Tracking;
                if (!_runtime.Enrolled || !cfg.Enabled || !cfg.OpenItemsEnabled) return;
                var kind = client.Role == "native" ? "tab" : "window";
                _openItems.Add(opened.Where(i => i is not null && i.Kind == kind && i.EndedAt > i.StartedAt).Take(2000).Select(i => new OpenItemDto
                {
                    Kind = kind,
                    Item = Cap(i.Item, 200) ?? "",
                    AppName = Cap(i.AppName, 500),
                    Title = Cap(i.Title, 2000),
                    Domain = Cap(i.Domain, 500),
                    Url = kind == "tab" && cfg.RecordLinks ? Cap(i.Url, 1000) : null,
                    SoundSec = Math.Clamp(i.SoundSec, 0, 1_000_000),
                    StartedAt = i.StartedAt,
                    EndedAt = i.EndedAt,
                }));
                break;

            case PipeTypes.Screenshot when client.Role == "tray" && msg.ImageBase64 is not null && msg.TakenAt is { } takenAt:
                if (!_runtime.Tracking || !_runtime.Config.Tracking.ScreenshotEnabled) return;
                if (msg.ImageBase64.Length > MaxImageBytes * 4 / 3 + 4) return;
                byte[] bytes;
                try { bytes = Convert.FromBase64String(msg.ImageBase64); }
                catch (FormatException) { return; }
                _store.EnqueueShot(_runtime.ShotTime(takenAt), Math.Clamp(msg.MonitorCount ?? 1, 1, 16), bytes,
                    msg.Monitor is >= 1 and <= 16 ? msg.Monitor : null);
                _signals.Upload.Set();
                break;

            case PipeTypes.Lid when client.Role == "tray" && msg.LidOpen is { } open:
                _gaps.OnLid(open, msg.At ?? DateTimeOffset.UtcNow);
                break;

            case PipeTypes.Idle when client.Role == "tray" && msg.At is { } idleSince:
                _gaps.OnIdle(idleSince, DateTimeOffset.UtcNow);
                break;

            case PipeTypes.UnlockRequest when client.Role == "tray" && !string.IsNullOrWhiteSpace(msg.ReasonCode):
                await SendUnlockRequestAsync(msg.ReasonCode!, msg.ReasonText, ct);
                break;
        }
    }

    private async Task SendUnlockRequestAsync(string reasonCode, string? reasonText, CancellationToken ct)
    {
        if (_runtime.LockEventId is not { } lockId || !_runtime.Enrolled)
        {
            _runtime.SetLockError("Still connecting to the server. Check Wi-Fi and try again.");
            _signals.RefreshState.Set();
            return;
        }
        try
        {
            await _runtime.Api!.PostUnlockRequestAsync(lockId, reasonCode, Cap(reasonText, 1000), ct);
            _runtime.SetUnlockPending();
            _log.LogInformation("Unlock request sent for lock {LockEventId} ({Reason})", lockId, reasonCode);
        }
        catch (ApiException e) when (e.IsRetryable)
        {
            _runtime.SetLockError("No connection to the server. Connect to Wi-Fi and try again.");
        }
        catch (ApiException e)
        {
            _log.LogWarning("Unlock request refused: {Message}", e.Message);
            _runtime.SetLockError("The request could not be sent. Please try again.");
            _signals.RefreshState.Set();
        }
    }

    private async Task BroadcastAsync()
    {
        var status = _runtime.StatusMessage();
        foreach (var c in _clients.Keys)
        {
            try { await c.Channel.WriteAsync(status, CancellationToken.None); }
            catch (Exception e) when (e is IOException or ObjectDisposedException) { _clients.TryRemove(c, out _); }
        }
    }

    private static string? Cap(string? s, int max) => s is null ? null : s.Length <= max ? s : s[..max];
}
