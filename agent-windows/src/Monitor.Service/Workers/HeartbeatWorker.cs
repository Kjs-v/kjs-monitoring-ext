using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service.Workers;

/// <summary>
/// POST /api/agent/heartbeat every tracking.heartbeat_sec. Keeps "last seen" fresh on the server and is the
/// fallback when the WebSocket is down: a different state or config version triggers a state refresh.
/// </summary>
public sealed class HeartbeatWorker(
    AgentRuntime runtime, LocalStore store, TrayHub tray, Signals signals, ILogger<HeartbeatWorker> log) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        await Task.Delay(TimeSpan.FromSeconds(10), ct).ContinueWith(_ => { }, CancellationToken.None);
        while (!ct.IsCancellationRequested)
        {
            if (runtime.Enrolled)
            {
                try
                {
                    var hb = await runtime.Api!.HeartbeatAsync(tray.TrayConnected, store.QueueLength(), ct);
                    runtime.UpdateClock(hb.ServerTime);
                    runtime.SetRevoked(false);
                    var differs = hb.State != runtime.State || hb.ConfigVersion != runtime.ConfigVersion;
                    if (runtime.SocketOpen)
                    {
                        if (differs) signals.RefreshState.Set();
                    }
                    else
                    {
                        // WebSocket down: pull the state over HTTP and flush the queue.
                        runtime.ApplyState(await runtime.Api!.GetStateAsync(ct));
                        signals.Upload.Set();
                    }
                }
                catch (ApiException e) when (e.IsUnauthorized)
                {
                    runtime.SetRevoked(true);
                }
                catch (ApiException e)
                {
                    log.LogDebug("Heartbeat failed: {Message}", e.Message);
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    return;
                }
                catch (Exception e)
                {
                    log.LogWarning(e, "Heartbeat error");
                }
            }
            var every = TimeSpan.FromSeconds(Math.Clamp(runtime.Config.Tracking.HeartbeatSec, 15, 3600));
            try { await Task.Delay(every, ct); }
            catch (OperationCanceledException) { return; }
        }
    }
}
