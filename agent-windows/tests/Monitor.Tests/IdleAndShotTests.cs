using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;
using Monitor.Service;
using Monitor.Service.Workers;

namespace Monitor.Tests;

public class IdleLockRuleTests
{
    private static readonly LockConfig Cfg = new() { IdleLockMin = 15 };
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);
    private static TimeSpan Min(double m) => TimeSpan.FromMinutes(m);

    /// <summary>Checks every 5 s, as the tray does; only the last check may answer.</summary>
    private static DateTimeOffset? Run(IdleLockRule r, double from, double to, Func<double, double> idleMin)
    {
        DateTimeOffset? last = null;
        var steps = (int)Math.Round((to - from) * 12);
        for (var i = 0; i <= steps; i++)
        {
            var m = from + i / 12.0;
            last = r.Check(T.AddSeconds(Math.Round(m * 60)), true, TimeSpan.FromSeconds(Math.Round(idleMin(m) * 60)), Cfg);
            if (i < steps) Assert.Null(last);
        }
        return last;
    }

    [Fact]
    public void Locks_after_15_minutes_without_input()
    {
        var r = new IdleLockRule();
        Assert.Equal(T, Run(r, 0, 15, m => m));
        r.Reported(T.AddMinutes(15));
        Assert.Null(Run(r, 15 + 1 / 12.0, 16, m => m));
    }

    [Fact]
    public void Input_starts_the_count_again()
    {
        var r = new IdleLockRule();
        Assert.Equal(T.AddMinutes(14), Run(r, 0, 29, m => m < 14 ? m : m - 14));
    }

    [Fact]
    public void Idle_time_before_check_in_a_break_end_or_an_unlock_does_not_count()
    {
        var r = new IdleLockRule();
        r.Check(T, false, Min(600), Cfg);
        Assert.Equal(T.AddMinutes(1), Run(r, 1, 16, m => 600 + m));
    }

    [Fact]
    public void Off_when_not_tracking_or_switched_off()
    {
        Assert.Equal(0, new LockConfig().IdleLockMin); // an older server sends nothing: off
        foreach (var (tracking, cfg) in new[] { (false, Cfg), (true, new LockConfig()), (true, new LockConfig { Enabled = false, IdleLockMin = 15 }) })
        {
            var r = new IdleLockRule();
            r.Check(T, tracking, Min(0), cfg);
            Assert.Null(r.Check(T.AddHours(1), tracking, Min(60), cfg));
        }
    }

    [Fact]
    public void Server_field_names_match()
    {
        var c = Json.Deserialize<AgentConfig>("""{"lock":{"enabled":true,"idle_lock_min":7,"idle_message":"m"}}""")!.Lock;
        Assert.Equal((7, "m"), (c.IdleLockMin, c.IdleMessage));
    }
}

public class IdleLockServiceTests
{
    private static (GapWorker Worker, AgentRuntime Runtime, LocalStore Store) Make(TempDir dir, string state)
    {
        var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var signals = new Signals();
        var rt = new AgentRuntime(store, signals, NullLogger<AgentRuntime>.Instance) { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
        rt.ApplyState(new AgentStateDto { State = state, Config = new AgentConfig { Lock = new LockConfig { IdleLockMin = 15, IdleMessage = "idle!" } } });
        return (new GapWorker(rt, store, signals, NullLogger<GapWorker>.Instance), rt, store);
    }

    [Fact]
    public void Idle_locks_at_once_stays_after_restart_and_only_approval_opens_it()
    {
        using var dir = new TempDir();
        var (w, rt, store) = Make(dir, DeviceStates.Working);
        var now = DateTimeOffset.UtcNow;
        w.OnIdle(now.AddMinutes(-15.1), now);
        w.OnIdle(now.AddMinutes(-15.1), now); // twice: one report
        Assert.Equal(1, store.LockReportCount());
        Assert.Equal("idle", store.PeekLockReport()!.Kind);
        rt.ApplyState(new AgentStateDto { State = DeviceStates.Working }); // a refresh while asking changes nothing
        Assert.Equal((LockPhases.Checking, "idle!"), (rt.LockScreen!.Phase, rt.LockScreen.Message));

        rt.ApplyLockDecision(new LockEventResponse { Action = "lock", LockEventId = 5, Message = "server idle", Reasons = ["meeting"] });
        store.Dispose();
        using var store2 = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var rt2 = new AgentRuntime(store2, new Signals(), NullLogger<AgentRuntime>.Instance);
        Assert.Equal("server idle", rt2.LockScreen!.Message);
        rt2.SetUnlockApproved(5);
        Assert.Null(rt2.LockScreen);
    }

    [Fact]
    public void Not_on_a_break_and_not_for_too_short_a_time()
    {
        using var dir = new TempDir();
        var (w, rt, store) = Make(dir, DeviceStates.Break);
        using (store)
        {
            var now = DateTimeOffset.UtcNow;
            w.OnIdle(now.AddMinutes(-60), now);
            Assert.Null(rt.LockScreen);
            rt.ApplyStateChanged(DeviceStates.Working, null);
            w.OnIdle(now.AddMinutes(-14), now);
            Assert.Null(rt.LockScreen);
            Assert.Equal(0, store.LockReportCount());
        }
    }

    [Fact]
    public void Database_of_an_already_installed_laptop_is_upgraded()
    {
        using var dir = new TempDir();
        var file = Path.Combine(dir.Path, "a.db");
        using (var db = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={file};Pooling=False"))
        {
            db.Open();
            using var c = db.CreateCommand();
            c.CommandText = "CREATE TABLE lock_reports (id INTEGER PRIMARY KEY AUTOINCREMENT, closed_at TEXT NOT NULL, reopened_at TEXT NOT NULL);" +
                            "INSERT INTO lock_reports(closed_at, reopened_at) VALUES('2026-12-01T04:00:00Z','2026-12-01T05:00:00Z')";
            c.ExecuteNonQuery();
        }
        using var store = new LocalStore(file, Path.Combine(dir.Path, "shots"));
        Assert.Equal("closed", store.PeekLockReport()!.Kind);
    }
}

public class ShotScheduleTests
{
    private static readonly DateTime T = new(2026, 12, 1, 4, 0, 0, DateTimeKind.Utc);
    private static readonly TimeSpan Every = TimeSpan.FromMinutes(10), Jitter = TimeSpan.FromSeconds(30);

    [Fact]
    public void First_shot_within_two_minutes_of_check_in_then_every_interval()
    {
        var s = new ShotSchedule();
        Assert.False(s.Due(T.AddHours(-3), false, Every, Jitter));
        Assert.False(s.Due(T, true, Every, Jitter));
        var now = T.AddSeconds(120);
        Assert.True(s.Due(now, true, Every, Jitter));
        s.Taken(now, Every, Jitter);
        Assert.False(s.Due(now.AddSeconds(569), true, Every, Jitter));
        Assert.True(s.Due(now.AddSeconds(631), true, Every, Jitter));
    }

    [Fact]
    public void Failed_shot_is_retried_soon()
    {
        var s = new ShotSchedule();
        s.Due(T, true, Every, Jitter);
        s.Failed(T);
        Assert.True(s.Due(T.AddSeconds(30), true, Every, Jitter));
    }

    [Fact]
    public void A_break_restarts_the_schedule_and_a_shorter_interval_applies_at_once()
    {
        var s = new ShotSchedule();
        s.Due(T, true, Every, Jitter);
        s.Taken(T, Every, Jitter);
        Assert.False(s.Due(T.AddMinutes(1), true, TimeSpan.FromMinutes(1), TimeSpan.Zero));
        Assert.True(s.Due(T.AddMinutes(2), true, TimeSpan.FromMinutes(1), TimeSpan.Zero));
        s.Due(T.AddMinutes(3), false, Every, Jitter);
        Assert.False(s.Due(T.AddMinutes(30), true, Every, Jitter));
        Assert.True(s.Due(T.AddMinutes(32), true, Every, Jitter));
    }
}
