using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;
using Monitor.Service;
using Monitor.Service.Workers;

namespace Monitor.Tests;

/// <summary>Found in the first review of idle_lock_always.</summary>
public class IdleAlwaysReviewTests
{
    private static (GapWorker Gaps, AgentRuntime Runtime, LocalStore Store) Make(TempDir dir, string state = DeviceStates.Working)
    {
        var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance)
        { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
        rt.ApplyState(new AgentStateDto
        {
            State = state,
            Config = new AgentConfig { Lock = new LockConfig { IdleLockMin = 15, IdleLockAlways = true } },
        });
        return (new GapWorker(rt, store, new Signals(), NullLogger<GapWorker>.Instance), rt, store);
    }

    [Fact]
    public void Opening_the_lid_of_a_removed_laptop_never_locks_it()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            gaps.OnLid(false, now.AddMinutes(-25));
            rt.SetRevoked(true);
            gaps.OnLid(true, now);
            Assert.Null(rt.LockScreen);
        }
    }

    [Fact]
    public void A_lock_decision_that_arrives_after_the_removal_never_locks()
    {
        using var dir = new TempDir();
        var (_, rt, store) = Make(dir);
        using (store)
        {
            rt.SetRevoked(true);
            rt.ApplyLockDecision(new LockEventResponse { Action = "lock", LockEventId = 5, Message = "m", Reasons = ["other"] });
            rt.ApplyStateChanged(DeviceStates.Locked, 5);
            Assert.Null(rt.LockScreen);
        }
    }

    [Fact]
    public void A_state_that_arrives_before_the_refusal_is_taken_back_still_locks()
    {
        using var dir = new TempDir();
        var (_, rt, store) = Make(dir);
        using (store)
        {
            rt.SetRevoked(true);
            rt.ApplyState(new AgentStateDto { State = DeviceStates.Locked, LockEventId = 5, LockStatus = "locked" });
            rt.SetRevoked(false); // the order ConnectionWorker uses
            Assert.NotNull(rt.LockScreen);
        }
    }

    [Fact]
    public void A_new_enrollment_never_sends_the_lock_reports_of_the_one_before()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            gaps.OnIdle(now.AddMinutes(-15.1), now);
            rt.SetRevoked(true);
            Assert.Equal(1, store.LockReportCount()); // kept: the refusal may be a mistake
            rt.StartNewEnrollment();
            Assert.Equal(0, store.LockReportCount());
            Assert.Null(rt.LockScreen);
        }
    }

    [Fact]
    public void Waking_up_noticed_a_little_late_does_not_cost_another_15_minutes()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir, DeviceStates.OffDuty);
        using (store)
        {
            var wake = DateTimeOffset.UtcNow.AddMinutes(-15.02);
            store.SetTime("last_gap_end", wake.AddSeconds(12)); // the service saw the wake-up 12 s after the tray
            gaps.OnIdle(wake, wake.AddMinutes(15.02));
            Assert.NotNull(rt.LockScreen);
        }
    }

    [Fact]
    public void A_clock_set_back_never_switches_the_lock_off()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            store.SetTime("last_gap_end", now.AddHours(5)); // saved while the clock ran 5 h fast
            gaps.OnIdle(now.AddMinutes(-15.1), now);
            Assert.NotNull(rt.LockScreen);
        }
    }

    [Fact]
    public void A_clock_set_back_never_switches_the_closed_laptop_rule_off()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            store.SetTime("last_gap_end", now.AddHours(5));
            gaps.OnLid(false, now.AddMinutes(-25));
            gaps.OnLid(true, now);
            Assert.Equal(1, store.LockReportCount());
        }
    }

    [Fact]
    public void The_same_sleep_seen_twice_is_still_one_report()
    {
        using var dir = new TempDir();
        var (gaps, _, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            gaps.OnLid(false, now.AddMinutes(-25));
            store.SetTime("last_gap_end", now.AddSeconds(12)); // the sleep itself was already reported
            gaps.OnLid(true, now);
            Assert.Equal(0, store.LockReportCount());
        }
    }

    [Fact]
    public void A_removed_laptop_restarted_without_network_never_locks()
    {
        using var dir = new TempDir();
        var (_, rt, store) = Make(dir);
        using (store)
        {
            rt.SetRevoked(true);
            rt.ApplyStateChanged(DeviceStates.Locked, 5); // a late message
            var again = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance)
            { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
            Assert.True(again.Revoked);
            Assert.False(again.IdleLockOn);
            Assert.Null(again.LockScreen);
            again.BeginLocalCheck("idle!");
            Assert.Null(again.LockScreen);
            again.SetRevoked(false);
            Assert.False(new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance).Revoked);
        }
    }

    [Fact]
    public void A_new_enrollment_never_sends_anything_recorded_before_it()
    {
        using var dir = new TempDir();
        var (_, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            store.EnqueueEvents([new ActivityEvent { Source = "app", AppName = "old.exe", StartedAt = now.AddMinutes(-1), EndedAt = now }]);
            store.EnqueueShot(now, 1, [1, 2, 3]);
            var file = store.PeekShot()!.Path;
            store.EnqueueOpenItems([new OpenItemDto { Item = "old", AppName = "old.exe", StartedAt = now.AddMinutes(-1), EndedAt = now }]);
            store.EnqueueLockReport(now.AddMinutes(-30), now);
            rt.StartNewEnrollment();
            Assert.Equal(0, store.QueueLength());
            Assert.False(File.Exists(file));
        }
    }

    [Fact]
    public void A_future_gap_end_is_forgotten_not_only_ignored()
    {
        using var dir = new TempDir();
        var (gaps, _, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            store.SetTime("last_gap_end", now.AddHours(5));
            gaps.OnIdle(now.AddMinutes(-1), now); // too short to lock
            Assert.Null(store.GetTime("last_gap_end"));
        }
    }

    [Fact]
    public void A_gap_end_a_few_seconds_ahead_never_drops_an_idle_report()
    {
        using var dir = new TempDir();
        var (gaps, rt, store) = Make(dir);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            store.SetTime("last_gap_end", now.AddSeconds(60));
            gaps.OnIdle(now.AddMinutes(-15.1), now);
            Assert.NotNull(rt.LockScreen);
        }
    }

    [Theory]
    [InlineData("1:0", true)] // alone at the screen
    [InlineData("1:4 2:1", true)] // switched user, sign-in screen: the time still counts
    [InlineData("1:4 2:0", false)] // switched away, someone else works at the screen
    [InlineData("1:4 2:1 3:0", false)] // switched away, someone else works over remote desktop
    [InlineData("1:0 2:1", true)] // this is the person working over remote desktop
    [InlineData("1:0 2:4", true)] // the other one is switched away
    [InlineData("", true)] // Windows answered nothing
    public void Whose_idle_time_counts(string sessions, bool counts)
    {
        var list = sessions.Split(' ', StringSplitOptions.RemoveEmptyEntries)
            .Select(s => s.Split(':')).Select(s => (uint.Parse(s[0]), int.Parse(s[1])));
        Assert.Equal(counts, IdleLockRule.SessionCounts(1, list));
    }
}
