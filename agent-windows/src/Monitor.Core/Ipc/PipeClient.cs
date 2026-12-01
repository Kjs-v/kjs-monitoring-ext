using System.IO.Pipes;
using System.Security.Principal;

namespace Monitor.Core.Ipc;

/// <summary>
/// Client side of the service pipe (used by the tray app and the browser native host). Reconnects forever;
/// every received message is passed to <see cref="MessageReceived"/> on a background thread.
/// </summary>
public sealed class PipeClient(string role) : IDisposable
{
    private readonly CancellationTokenSource _cts = new();
    private volatile PipeChannel? _channel;

    public event Action<PipeMessage>? MessageReceived;
    public event Action<bool>? ConnectionChanged;

    /// <summary>Why connecting failed, for the log (once per different reason).</summary>
    public event Action<string>? ConnectFailed;
    private string? _lastFailure;

    public bool Connected => _channel is not null;

    /// <summary>
    /// What a normal user may do on the pipe: the service grants exactly this and the client asks for exactly this.
    /// PipeDirection.InOut would ask for GENERIC_WRITE, which includes creating pipe instances: refused.
    /// </summary>
    public const PipeAccessRights UserRights =
        PipeAccessRights.ReadData | PipeAccessRights.WriteData | PipeAccessRights.ReadAttributes | PipeAccessRights.Synchronize;

    public static NamedPipeClientStream Open(string pipeName) =>
        new(".", pipeName, UserRights, PipeOptions.Asynchronous, TokenImpersonationLevel.None, HandleInheritability.None);

    public void Start() => _ = Task.Run(() => RunAsync(_cts.Token));

    /// <summary>Sends if connected; returns false otherwise (caller keeps or drops the data).</summary>
    public async Task<bool> TrySendAsync(PipeMessage msg)
    {
        var ch = _channel;
        if (ch is null) return false;
        try
        {
            await ch.WriteAsync(msg, _cts.Token);
            return true;
        }
        catch (Exception e) when (e is IOException or ObjectDisposedException or OperationCanceledException)
        {
            return false;
        }
    }

    private async Task RunAsync(CancellationToken ct)
    {
        var delay = TimeSpan.FromSeconds(1);
        while (!ct.IsCancellationRequested)
        {
            try
            {
                using var pipe = Open(AgentPaths.PipeName);
                await pipe.ConnectAsync(5000, ct);
                // Only talk to the MonitorAgent service itself: a user program could otherwise create a pipe with
                // the same name and feed the tray a fake "unlocked" status.
                if (!AgentPaths.DevMode && !PipePeer.ServerIsService(pipe, AgentPaths.ServiceName))
                    throw new UnauthorizedAccessException("pipe server is not the MonitorAgent service");
                using var channel = new PipeChannel(pipe);
                await channel.WriteAsync(new PipeMessage { Type = PipeTypes.Hello, Role = role, Pid = Environment.ProcessId }, ct);
                _channel = channel;
                _lastFailure = null;
                ConnectionChanged?.Invoke(true);
                delay = TimeSpan.FromSeconds(1);
                while (await channel.ReadAsync(ct) is { } msg)
                    MessageReceived?.Invoke(msg);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                return;
            }
            catch (Exception e) when (e is IOException or TimeoutException or UnauthorizedAccessException
                                          or InvalidDataException or System.Text.Json.JsonException)
            {
                // service not running / restarting; anything else (e.g. access denied) must be visible in the log
                var reason = $"{e.GetType().Name}: {e.Message}";
                if (reason != _lastFailure) ConnectFailed?.Invoke(reason);
                _lastFailure = reason;
            }
            finally
            {
                if (_channel is not null)
                {
                    _channel = null;
                    ConnectionChanged?.Invoke(false);
                }
            }
            try { await Task.Delay(delay, ct); }
            catch (OperationCanceledException) { return; }
            delay = TimeSpan.FromSeconds(Math.Min(10, delay.TotalSeconds * 2));
        }
    }

    public void Dispose()
    {
        _cts.Cancel();
        _cts.Dispose();
    }
}
