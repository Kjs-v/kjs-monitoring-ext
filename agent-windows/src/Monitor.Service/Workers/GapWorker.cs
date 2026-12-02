using Monitor.Core.Storage;
using Monitor.Core.Tracking;

namespace Monitor.Service.Workers;

/// <summary>
/// Detects how long the laptop was closed, asleep or switched off:
/// <list type="bullet">
/// <item>boot / service start: gap = now − persisted last_alive_at</item>
/// <item>sleep / hibernate: the wall clock jumps between two ticks (also triggered by resume power events)</item>
/// <item>lid closed while the laptop stays awake: lid close/open from the tray app</item>
/// </list>
/// Gaps longer than lock.threshold_min are queued as lock reports; the server decides.
/// </summary>
public sealed class GapWorker(
    AgentRuntime runtime, LocalStore store, Signals signals, ILogger<GapWorker> log) : BackgroundService
{
    private static readonly TimeSpan Tick = TimeSpan.FromSeconds(15);
    private static readonly TimeSpan JumpThreshold = TimeSpan.FromSeconds(90);
    /// <summary>The tray and this service notice a wake-up at different moments (ticks of 5 and 15 s).</summary>
    private static readonly TimeSpan IdleSlack = TimeSpan.FromSeconds(45);
    private readonly Lock _gate = new();
    private DateTimeOffset _lastTick;
    private string _stateAtTick = "";

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        var now = DateTimeOffset.UtcNow;
        lock (_gate)
        {
            if (store.GetTime("last_alive") is { } lastAlive)
                HandleGap(lastAlive, now, store.Get("state_at_alive") ?? runtime.State, "boot");
            MarkAlive(now);
        }
        while (!ct.IsCancellationRequested)
        {
            try { await signals.GapCheck.WaitAsync(Tick, ct); }
            catch (OperationCanceledException) { return; }
            now = DateTimeOffset.UtcNow;
            lock (_gate)
            {
                if (now - _lastTick > JumpThreshold) HandleGap(_lastTick, now, _stateAtTick, "sleep");
                MarkAlive(now);
            }
        }
    }

    /// <summary>System is going to sleep: remember the exact time.</summary>
    public void OnSuspend()
    {
        lock (_gate) MarkAlive(DateTimeOffset.UtcNow);
    }

    public void OnResume() => signals.GapCheck.Set();

    /// <summary>Lid switch from the tray app (laptop may stay awake with the lid closed).</summary>
    public void OnLid(bool open, DateTimeOffset at)
    {
        lock (_gate)
        {
            if (!open)
            {
                store.SetTime("lid_closed_at", at);
                store.Set("state_at_lid", runtime.State);
                return;
            }
            if (store.GetTime("lid_closed_at") is { } closedAt)
            {
                HandleGap(closedAt, at, store.Get("state_at_lid") ?? runtime.State, "lid");
                store.SetTime("lid_closed_at", null);
            }
        }
    }

    /// <summary>No input for lock.idle_lock_min (from the tray app): lock at once; the server confirms.</summary>
    public void OnIdle(DateTimeOffset since, DateTimeOffset now)
    {
        lock (_gate)
        {
            var cfg = runtime.Config.Lock;
            if (!runtime.IdleLockOn) return;
            var last = LastGapEnd(now);
            if (last > now) last = null; // noticed a moment after the tray
            if (GapRules.Trim(since, now, last) is not { } gap) return;
            if (gap.ReopenedAt - gap.ClosedAt < TimeSpan.FromMinutes(cfg.IdleLockMin) - IdleSlack) return;
            store.SetTime("last_gap_end", gap.ReopenedAt);
            store.EnqueueLockReport(runtime.ToServerTime(gap.ClosedAt), runtime.ToServerTime(gap.ReopenedAt), "idle");
            log.LogInformation("No input since {Since:o}: locking", gap.ClosedAt);
            runtime.BeginLocalCheck(cfg.IdleMessage);
            signals.Upload.Set();
        }
    }

    /// <summary>Forgotten when it lies in the future: it was saved before the clock was set back.</summary>
    private DateTimeOffset? LastGapEnd(DateTimeOffset now)
    {
        var end = store.GetTime("last_gap_end");
        if (end is null || end <= now + JumpThreshold) return end;
        store.SetTime("last_gap_end", null);
        return null;
    }

    private void MarkAlive(DateTimeOffset now)
    {
        _lastTick = now;
        _stateAtTick = runtime.State;
        store.SetTime("last_alive", now);
        store.Set("state_at_alive", _stateAtTick);
    }

    private void HandleGap(DateTimeOffset closedAt, DateTimeOffset reopenedAt, string stateAtClose, string kind)
    {
        var trimmed = GapRules.Trim(closedAt, reopenedAt, LastGapEnd(reopenedAt));
        if (trimmed is null) return;
        (closedAt, reopenedAt) = trimmed.Value;
        var gap = reopenedAt - closedAt;
        var cfg = runtime.Config.Lock;
        if (!GapRules.ShouldReport(gap, cfg)) return;

        store.SetTime("last_gap_end", reopenedAt);
        store.EnqueueLockReport(runtime.ToServerTime(closedAt), runtime.ToServerTime(reopenedAt));
        log.LogInformation("Gap of {Minutes:F1} min detected ({Kind}); state at close {State}", gap.TotalMinutes, kind, stateAtClose);
        if (GapRules.LockImmediately(gap, stateAtClose, cfg)) runtime.BeginLocalCheck();
        signals.Upload.Set();
    }
}
