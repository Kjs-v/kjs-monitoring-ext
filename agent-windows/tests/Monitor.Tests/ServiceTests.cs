using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Service;
using Monitor.Service.Workers;

namespace Monitor.Tests;

public class AgentRuntimeTests
{
    private static (AgentRuntime Runtime, LocalStore Store, Signals Signals) Make(TempDir dir)
    {
        var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var signals = new Signals();
        var rt = new AgentRuntime(store, signals, NullLogger<AgentRuntime>.Instance)
        {
            Api = new ApiClient(new Uri("http://localhost")) { Token = "t" },
        };
        return (rt, store, signals);
    }

    private static AgentStateDto Working() => new() { State = DeviceStates.Working, Config = new AgentConfig(), ConfigVersion = "v1", ServerTime = DateTimeOffset.UtcNow };

    [Fact]
    public void Tracks_only_while_working()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        using (store)
        {
            Assert.False(rt.Tracking);
            rt.ApplyState(Working());
            Assert.True(rt.Tracking);
            rt.ApplyStateChanged(DeviceStates.Break, null);
            Assert.False(rt.Tracking);
            rt.ApplyStateChanged(DeviceStates.Working, null);
            rt.ApplyConfig(new AgentConfig { Tracking = new TrackingConfig { Enabled = false } }, "v2");
            Assert.False(rt.Tracking);
        }
    }

    [Fact]
    public void Lock_screen_phases_follow_the_lock_flow()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        using (store)
        {
            rt.ApplyState(Working());
            Assert.Null(rt.LockScreen);

            rt.BeginLocalCheck();                         // gap detected
            Assert.Equal(LockPhases.Checking, rt.LockScreen!.Phase);
            Assert.False(rt.Tracking);

            rt.ApplyLockDecision(new LockEventResponse { Action = "lock", LockEventId = 5, Reasons = ["meeting"], Message = "m" });
            Assert.Equal(LockPhases.ChooseReason, rt.LockScreen!.Phase);
            Assert.Equal(["meeting"], rt.LockScreen.Reasons);

            rt.SetUnlockPending();
            Assert.Equal(LockPhases.Pending, rt.LockScreen!.Phase);

            rt.SetUnlockRejected(5, "call me");
            Assert.Equal(LockPhases.Rejected, rt.LockScreen!.Phase);
            Assert.Equal("call me", rt.LockScreen.Comment);

            rt.ApplyStateChanged(DeviceStates.Break, null); // a break never unlocks: server keeps LOCKED,
            rt.ApplyStateChanged(DeviceStates.Locked, 5);   // so it only ever sends LOCKED again
            Assert.NotNull(rt.LockScreen);

            rt.SetUnlockApproved(99);                       // other lock: ignored
            Assert.NotNull(rt.LockScreen);
            rt.SetUnlockApproved(5);
            Assert.Null(rt.LockScreen);
        }
    }

    [Fact]
    public void Server_says_no_lock_removes_local_lock_screen()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        using (store)
        {
            rt.ApplyState(Working());
            rt.BeginLocalCheck();
            rt.ApplyLockDecision(new LockEventResponse { Action = "none", Reason = "gap_outside_working_time" });
            Assert.Null(rt.LockScreen);
            Assert.True(rt.Tracking);
        }
    }

    [Fact]
    public void Lock_survives_restart_without_network()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        rt.ApplyState(Working());
        rt.ApplyLockDecision(new LockEventResponse { Action = "lock", LockEventId = 8 });
        store.Dispose();

        using var store2 = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var rt2 = new AgentRuntime(store2, new Signals(), NullLogger<AgentRuntime>.Instance);
        Assert.Equal(DeviceStates.Locked, rt2.State);
        Assert.Equal(8, rt2.LockEventId);
        Assert.Equal(LockPhases.ChooseReason, rt2.LockScreen!.Phase);
    }

    [Fact]
    public void Server_lock_status_pending_is_restored_from_state()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        using (store)
        {
            rt.ApplyState(new AgentStateDto { State = DeviceStates.Locked, LockEventId = 4, LockStatus = "pending", Config = new AgentConfig() });
            Assert.Equal(LockPhases.Pending, rt.LockScreen!.Phase);
        }
    }

    [Fact]
    public void Clock_offset_applies_only_when_noticeable()
    {
        using var dir = new TempDir();
        var (rt, store, _) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            rt.UpdateClock(now.AddSeconds(5));
            Assert.True(Math.Abs((rt.ToServerTime(now) - now).TotalSeconds) < 1);
            rt.UpdateClock(DateTimeOffset.UtcNow.AddMinutes(10));
            Assert.InRange((rt.ToServerTime(now) - now).TotalMinutes, 9.9, 10.1);
        }
    }
}

public class GapWorkerTests
{
    [Fact]
    public async Task Boot_after_long_off_while_working_queues_report_and_shows_lock()
    {
        using var dir = new TempDir();
        using var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var signals = new Signals();
        var rt = new AgentRuntime(store, signals, NullLogger<AgentRuntime>.Instance);
        store.SetTime("last_alive", DateTimeOffset.UtcNow.AddMinutes(-45));
        store.Set("state_at_alive", DeviceStates.Working);

        var worker = new GapWorker(rt, store, signals, NullLogger<GapWorker>.Instance);
        await worker.StartAsync(CancellationToken.None);
        await Task.Delay(300);
        await worker.StopAsync(CancellationToken.None);

        var report = store.PeekLockReport();
        Assert.NotNull(report);
        Assert.InRange((report.ReopenedAt - report.ClosedAt).TotalMinutes, 44.5, 45.5);
        Assert.Equal(LockPhases.Checking, rt.LockScreen!.Phase);
    }

    [Fact]
    public async Task Short_restart_or_off_duty_gap_does_not_show_lock()
    {
        using var dir = new TempDir();
        using var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var signals = new Signals();
        var rt = new AgentRuntime(store, signals, NullLogger<AgentRuntime>.Instance);
        store.SetTime("last_alive", DateTimeOffset.UtcNow.AddMinutes(-2));
        store.Set("state_at_alive", DeviceStates.Working);
        var worker = new GapWorker(rt, store, signals, NullLogger<GapWorker>.Instance);
        await worker.StartAsync(CancellationToken.None);
        await Task.Delay(300);
        await worker.StopAsync(CancellationToken.None);
        Assert.Null(store.PeekLockReport());
        Assert.Null(rt.LockScreen);

        // overnight off duty: reported (server decides) but no lock screen
        store.SetTime("last_alive", DateTimeOffset.UtcNow.AddHours(-14));
        store.Set("state_at_alive", DeviceStates.OffDuty);
        var worker2 = new GapWorker(rt, store, signals, NullLogger<GapWorker>.Instance);
        await worker2.StartAsync(CancellationToken.None);
        await Task.Delay(300);
        await worker2.StopAsync(CancellationToken.None);
        Assert.NotNull(store.PeekLockReport());
        Assert.Null(rt.LockScreen);
    }

    [Fact]
    public void Lid_closed_while_awake_counts_once()
    {
        using var dir = new TempDir();
        using var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var signals = new Signals();
        var rt = new AgentRuntime(store, signals, NullLogger<AgentRuntime>.Instance);
        rt.ApplyState(new AgentStateDto { State = DeviceStates.Working, Config = new AgentConfig() });
        var worker = new GapWorker(rt, store, signals, NullLogger<GapWorker>.Instance);
        var t = DateTimeOffset.UtcNow.AddMinutes(-30);
        worker.OnLid(false, t);
        worker.OnLid(true, t.AddMinutes(25));
        worker.OnLid(true, t.AddMinutes(26)); // duplicate open: ignored
        Assert.Equal(1, store.LockReportCount());
        Assert.Equal(LockPhases.Checking, rt.LockScreen!.Phase);
    }
}
