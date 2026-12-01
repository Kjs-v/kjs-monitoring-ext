using Monitor.Core;
using Monitor.Core.Ipc;
using Monitor.Core.Tracking;

namespace Monitor.Tray;

/// <summary>Tells the service when there was no input for lock.idle_lock_min; the service locks (admin approval).</summary>
internal sealed class IdleWatcher : IDisposable
{
    private readonly PipeClient _pipe;
    private readonly Func<(bool Counting, AgentConfig Config)> _status;
    private readonly IdleLockRule _rule = new();
    private readonly System.Windows.Forms.Timer _timer = new() { Interval = 5000 };
    private bool _sending;
    private DateTimeOffset? _logged;

    public IdleWatcher(PipeClient pipe, Func<(bool, AgentConfig)> status)
    {
        _pipe = pipe;
        _status = status;
        _timer.Tick += async (_, _) => await CheckAsync();
        _timer.Start();
    }

    private async Task CheckAsync()
    {
        if (_sending) return;
        var (counting, cfg) = _status();
        var now = DateTimeOffset.UtcNow;
        if (_rule.Check(now, counting && Native.SessionCounts(), Native.IdleTime(), cfg.Lock) is not { } since) return;
        if (_logged != since) // once, not at every retry while the service is down
            TrayLog.Info($"No input for {(now - since).TotalMinutes:F0} min: asking the service to lock");
        _logged = since;
        _sending = true;
        try
        {
            // not sent: the next check asks again
            if (await _pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.Idle, At = since })) _rule.Reported(now);
        }
        finally
        {
            _sending = false;
        }
    }

    public void Dispose() => _timer.Dispose();
}
