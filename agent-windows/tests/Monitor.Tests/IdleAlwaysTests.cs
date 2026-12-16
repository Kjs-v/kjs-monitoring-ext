using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;
using Monitor.Service;
using Monitor.Service.Workers;

namespace Monitor.Tests;

/// <summary>lock.idle_lock_always: no input for idle_lock_min locks, whatever else is going on.</summary>
public class IdleAlwaysTests
{
    private static readonly LockConfig Cfg = new() { IdleLockMin = 15, IdleLockAlways = true };
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);
    private static TimeSpan Min(double m) => TimeSpan.FromMinutes(m);

    private static LocalStore Store(TempDir dir) => new(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));

    private static AgentRuntime Runtime(LocalStore store, string state, LockConfig? cfg = null)
    {
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance)
        { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
        rt.ApplyState(new AgentStateDto { State = state, Config = new AgentConfig { Lock = cfg ?? Cfg } });
        return rt;
    }

    /// <summary>Checks every 5 s, as the tray does.</summary>
    private static DateTimeOffset? Run(IdleLockRule r, DateTimeOffset from, double minutes, Func<DateTimeOffset, TimeSpan> idle)
    {
        for (var t = from; t <= from.AddMinutes(minutes); t = t.AddSeconds(5))
            if (r.Check(t, true, idle(t), Cfg) is { } since) return since;
        return null;
    }

    [Fact]
    public void Waking_up_starts_a_fresh_count()
    {
        var r = new IdleLockRule();
        Run(r, T, 5, t => t - T);
        var wake = T.AddHours(3); // Windows counts the sleep as idle time
        Assert.Null(Run(r, wake, 14.9, t => Min(180) + (t - wake)));
        Assert.Equal(wake, Run(r, wake.AddMinutes(14.9), 1, t => Min(180) + (t - wake)));
    }

    [Fact]
    public void A_clock_set_back_starts_a_fresh_count_instead_of_waiting_for_hours()
    {
        var r = new IdleLockRule();
        Run(r, T, 1, _ => TimeSpan.Zero);
        var back = T.AddHours(-5);
        Assert.Equal(back, Run(r, back, 16, t => t - back));
    }

    [Fact]
    public void Until_the_service_was_told_every_check_asks_again()
    {
        var r = new IdleLockRule();
        Assert.Equal(T, Run(r, T, 15, t => t - T));
        Assert.Equal(T, r.Check(T.AddSeconds(905), true, TimeSpan.FromSeconds(905), Cfg)); // the send failed
        r.Reported(T.AddSeconds(905));
        Assert.Null(r.Check(T.AddSeconds(910), true, TimeSpan.FromSeconds(910), Cfg));
    }

    [Theory]
    [InlineData(DeviceStates.OffDuty)]
    [InlineData(DeviceStates.Break)]
    [InlineData(DeviceStates.Working)]
    public void Counts_and_locks_in_every_state(string state)
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, state);
        Assert.True(rt.IdleLockOn);
        Assert.True(rt.StatusMessage().IdleLock);
        var now = DateTimeOffset.UtcNow;
        var gaps = new GapWorker(rt, store, new Signals(), NullLogger<GapWorker>.Instance);
        gaps.OnIdle(now.AddMinutes(-15.1), now);
        Assert.NotNull(rt.LockScreen);
        Assert.Equal("idle", store.PeekLockReport()!.Kind);
        Assert.False(rt.IdleLockOn);
        gaps.OnIdle(now.AddMinutes(-15.1), now.AddMinutes(20)); // already locked: not reported again
        Assert.Equal(1, store.LockReportCount());
    }

    [Fact]
    public void Never_in_a_meeting_not_even_with_always()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, DeviceStates.Meeting);
        Assert.False(rt.IdleLockOn);
        Assert.False(rt.Tracking);
        Assert.False(rt.StatusMessage().IdleLock);
        Assert.False(Runtime(store, DeviceStates.Meeting, new LockConfig { IdleLockMin = 15 }).IdleLockOn);
    }

    [Fact]
    public void Without_always_only_working_time_counts()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var cfg = new LockConfig { IdleLockMin = 15 };
        Assert.False(Runtime(store, DeviceStates.OffDuty, cfg).IdleLockOn);
        Assert.False(Runtime(store, DeviceStates.Break, cfg).IdleLockOn);
        Assert.True(Runtime(store, DeviceStates.Working, cfg).IdleLockOn);
    }

    [Fact]
    public void Tracking_switched_off_still_locks()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, DeviceStates.Working);
        rt.ApplyConfig(new AgentConfig { Lock = Cfg, Tracking = new TrackingConfig { Enabled = false } }, "2");
        Assert.False(rt.Tracking);
        Assert.True(rt.IdleLockOn);
    }

    [Fact]
    public void Never_on_a_removed_locked_unenrolled_or_switched_off_laptop()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, DeviceStates.Working);
        rt.SetRevoked(true);
        Assert.False(rt.IdleLockOn);
        Assert.False(Runtime(store, DeviceStates.Locked).IdleLockOn);
        Assert.False(Runtime(store, DeviceStates.Working, new LockConfig { IdleLockAlways = true }).IdleLockOn);
        Assert.False(Runtime(store, DeviceStates.Working,
            new LockConfig { IdleLockMin = 15, IdleLockAlways = true, Enabled = false }).IdleLockOn);
        rt = Runtime(store, DeviceStates.Working);
        rt.Api!.Token = null;
        Assert.False(rt.IdleLockOn);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void A_removed_laptop_is_never_left_locked_not_even_after_a_restart(bool serverLock)
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, DeviceStates.Working);
        rt.BeginLocalCheck("idle!");
        if (serverLock)
            rt.ApplyLockDecision(new LockEventResponse { Action = "lock", LockEventId = 5, Message = "m", Reasons = ["other"] });
        Assert.NotNull(rt.LockScreen);
        rt.SetRevoked(true);
        Assert.Null(rt.LockScreen);
        Assert.Equal(DeviceStates.OffDuty, rt.State);
        Assert.Null(new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance).LockScreen);
    }

    [Fact]
    public void A_mistaken_refusal_locks_again_as_soon_as_the_server_answers()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store, DeviceStates.Locked);
        rt.SetRevoked(true);
        Assert.Null(rt.LockScreen);
        rt.SetRevoked(false);
        rt.ApplyState(new AgentStateDto { State = DeviceStates.Locked, LockEventId = 5, LockStatus = "locked" });
        Assert.Equal(LockPhases.ChooseReason, rt.LockScreen!.Phase);
    }

    [Fact]
    public void Server_field_name_matches_and_an_older_server_means_off()
    {
        Assert.True(Json.Deserialize<AgentConfig>("""{"lock":{"idle_lock_always":true}}""")!.Lock.IdleLockAlways);
        Assert.False(Json.Deserialize<AgentConfig>("""{"lock":{"idle_lock_min":15}}""")!.Lock.IdleLockAlways);
    }
}
