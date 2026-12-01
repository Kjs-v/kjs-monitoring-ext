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

    [Theory]
    [InlineData(1u, 1u, true, "", true)] // at the screen
    [InlineData(1u, 2u, false, "", true)] // switched user, sign-in screen: the time still counts
    [InlineData(1u, 2u, false, "asha", false)] // someone else is working
    [InlineData(3u, 1u, true, "asha", true)] // remote desktop
    [InlineData(1u, 0xFFFFFFFFu, false, "", true)] // no console session at the moment
    public void Whose_idle_time_counts(uint own, uint console, bool ownActive, string consoleUser, bool counts) =>
        Assert.Equal(counts, IdleLockRule.SessionCounts(own, console, ownActive, () => consoleUser));
}
