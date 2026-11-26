using System.IO.Pipes;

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

    public bool Connected => _channel is not null;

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
                using var pipe = new NamedPipeClientStream(".", AgentPaths.PipeName, PipeDirection.InOut, PipeOptions.Asynchronous);
                await pipe.ConnectAsync(5000, ct);
                // Only talk to the MonitorAgent service itself: a user program could otherwise create a pipe with
                // the same name and feed the tray a fake "unlocked" status.
                if (!AgentPaths.DevMode && !PipePeer.ServerIsService(pipe, AgentPaths.ServiceName))
                    throw new UnauthorizedAccessException("pipe server is not the MonitorAgent service");
                using var channel = new PipeChannel(pipe);
                await channel.WriteAsync(new PipeMessage { Type = PipeTypes.Hello, Role = role, Pid = Environment.ProcessId }, ct);
                _channel = channel;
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
                // service not running / restarting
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
