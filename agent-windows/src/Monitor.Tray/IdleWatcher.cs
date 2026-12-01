using Monitor.Core;
using Monitor.Core.Ipc;
using Monitor.Core.Tracking;

namespace Monitor.Tray;

/// <summary>Tells the service when there was no input for lock.idle_lock_min; the service locks (admin approval).</summary>
internal sealed class IdleWatcher : IDisposable
{
    private readonly PipeClient _pipe;
    private readonly Func<(bool Tracking, AgentConfig Config)> _status;
    private readonly IdleLockRule _rule = new();
    private readonly System.Windows.Forms.Timer _timer = new() { Interval = 5000 };

    public IdleWatcher(PipeClient pipe, Func<(bool, AgentConfig)> status)
    {
        _pipe = pipe;
        _status = status;
        _timer.Tick += (_, _) => Check();
        _timer.Start();
    }

    private void Check()
    {
        var (tracking, cfg) = _status();
        var now = DateTimeOffset.UtcNow;
        if (_rule.Check(now, tracking, Native.IdleTime(), cfg.Lock) is not { } since) return;
        _rule.Reported(now);
        TrayLog.Info($"No input for {(now - since).TotalMinutes:F0} min: asking the service to lock");
        _ = _pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.Idle, At = since });
    }

    public void Dispose() => _timer.Dispose();
}
