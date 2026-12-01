using System.Net;
using System.Text;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;

namespace Monitor.Tests;

public sealed class TempDir : IDisposable
{
    public string Path { get; } = Directory.CreateTempSubdirectory("monitor-tests-").FullName;

    public void Dispose()
    {
        Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
        try { Directory.Delete(Path, true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}

public class SpanMergerTests
{
    private static readonly DateTimeOffset T0 = new(2026, 11, 26, 4, 0, 0, TimeSpan.Zero);
    private static readonly TimeSpan Every = TimeSpan.FromSeconds(10);

    [Fact]
    public void Same_window_extends_one_span_and_change_closes_it()
    {
        var m = new SpanMerger();
        Assert.Null(m.Sample(T0, "code.exe", "a.cs", false, Every));
        Assert.Null(m.Sample(T0.AddSeconds(10), "code.exe", "a.cs", false, Every));
        Assert.Null(m.Sample(T0.AddSeconds(20), "code.exe", "a.cs", false, Every));
        var closed = m.Sample(T0.AddSeconds(30), "chrome.exe", "Docs", false, Every);
        Assert.NotNull(closed);
        Assert.Equal("code.exe", closed.AppName);
        Assert.Equal(T0, closed.StartedAt);
        Assert.Equal(T0.AddSeconds(30), closed.EndedAt);
        Assert.Equal(T0.AddSeconds(30), m.Current!.StartedAt);
    }

    [Fact]
    public void Idle_flag_change_splits_span()
    {
        var m = new SpanMerger();
        m.Sample(T0, "code.exe", "a", false, Every);
        var closed = m.Sample(T0.AddSeconds(10), "code.exe", "a", true, Every);
        Assert.NotNull(closed);
        Assert.False(closed.IsIdle);
        Assert.True(m.Current!.IsIdle);
    }

    [Fact]
    public void Missing_samples_end_span_at_last_sample()
    {
        var m = new SpanMerger();
        m.Sample(T0, "code.exe", "a", false, Every);
        m.Sample(T0.AddSeconds(10), "code.exe", "a", false, Every);
        var closed = m.Sample(T0.AddMinutes(30), "code.exe", "a", false, Every); // slept
        Assert.NotNull(closed);
        Assert.Equal(T0.AddSeconds(10), closed.EndedAt);
    }

    [Fact]
    public void Cut_returns_part_and_continues()
    {
        var m = new SpanMerger();
        m.Sample(T0, "code.exe", "a", false, Every);
        m.Sample(T0.AddSeconds(20), "code.exe", "a", false, Every);
        var part = m.Cut();
        Assert.NotNull(part);
        Assert.Equal(T0.AddSeconds(20), part.EndedAt);
        Assert.Null(m.Sample(T0.AddSeconds(30), "code.exe", "a", false, Every));
        var rest = m.Stop();
        Assert.Equal(T0.AddSeconds(20), rest!.StartedAt);
        Assert.Equal(T0.AddSeconds(30), rest.EndedAt);
        Assert.Null(m.Stop());
    }

    [Fact]
    public void Long_titles_are_trimmed()
    {
        var m = new SpanMerger();
        m.Sample(T0, "x.exe", new string('t', 5000), false, Every);
        Assert.Equal(SpanMerger.MaxTitle, m.Current!.WindowTitle!.Length);
    }
}

public class GapRulesTests
{
    private static readonly LockConfig Cfg = new() { Enabled = true, ThresholdMin = 20 };

    [Theory]
    [InlineData(19.9, false)]
    [InlineData(20.0, false)]
    [InlineData(20.5, true)]
    [InlineData(300, true)]
    public void Reports_only_gaps_above_threshold(double minutes, bool expected) =>
        Assert.Equal(expected, GapRules.ShouldReport(TimeSpan.FromMinutes(minutes), Cfg));

    [Fact]
    public void Disabled_lock_never_reports() =>
        Assert.False(GapRules.ShouldReport(TimeSpan.FromHours(3), new LockConfig { Enabled = false }));

    [Theory]
    [InlineData(DeviceStates.Working, true)]
    [InlineData(DeviceStates.Locked, true)]
    [InlineData(DeviceStates.Break, false)]
    [InlineData(DeviceStates.OffDuty, false)]
    public void Lock_screen_shown_immediately_only_if_closed_while_working(string state, bool expected) =>
        Assert.Equal(expected, GapRules.LockImmediately(TimeSpan.FromMinutes(30), state, Cfg));

    [Fact]
    public void Overlapping_gap_is_trimmed_to_after_last_handled()
    {
        var t = new DateTimeOffset(2026, 11, 26, 6, 0, 0, TimeSpan.Zero);
        var r = GapRules.Trim(t, t.AddMinutes(40), t.AddMinutes(39));
        Assert.Equal((t.AddMinutes(39), t.AddMinutes(40)), r);
        Assert.Null(GapRules.Trim(t, t.AddMinutes(10), t.AddMinutes(20)));
        Assert.Equal((t, t.AddMinutes(10)), GapRules.Trim(t, t.AddMinutes(10), null));
    }
}

public class JsonTests
{
    [Fact]
    public void Parses_server_agent_state()
    {
        const string json = """
            {"device_id":7,"state":"LOCKED","lock_event_id":12,"lock_status":"pending",
             "config":{"tracking":{"enabled":true,"screenshot_enabled":false,"screenshot_interval_min":5,
                       "screenshot_jitter_sec":30,"screenshot_quality":60,"screenshot_max_width":1600,
                       "activity_sample_sec":10,"activity_batch_sec":120,"idle_threshold_min":7,"heartbeat_sec":60,
                       "browser_processes":["chrome.exe"],"future_field":1},
                       "lock":{"enabled":true,"threshold_min":25,"reasons":["meeting","other"],"message":"Closed 25 min"},
                       "timezone":"Asia/Kolkata"},
             "config_version":"abc","server_time":"2026-11-26T05:00:00.123456+00:00"}
            """;
        var s = Json.Deserialize<AgentStateDto>(json)!;
        Assert.Equal(7, s.DeviceId);
        Assert.Equal(DeviceStates.Locked, s.State);
        Assert.Equal(12, s.LockEventId);
        Assert.Equal("pending", s.LockStatus);
        Assert.False(s.Config!.Tracking.ScreenshotEnabled);
        Assert.Equal(5, s.Config.Tracking.ScreenshotIntervalMin);
        Assert.Equal(7, s.Config.Tracking.IdleThresholdMin);
        Assert.Equal(25, s.Config.Lock.ThresholdMin);
        Assert.Equal(["meeting", "other"], s.Config.Lock.Reasons);
        Assert.Equal("abc", s.ConfigVersion);
    }

    [Fact]
    public void Serializes_events_snake_case_with_offsets()
    {
        var e = new ActivityEvent
        {
            StartedAt = new DateTimeOffset(2026, 11, 26, 5, 0, 0, TimeSpan.Zero),
            EndedAt = new DateTimeOffset(2026, 11, 26, 5, 1, 0, TimeSpan.Zero),
            AppName = "code.exe", IsIdle = true,
        };
        var json = Json.Serialize(e);
        Assert.Contains("\"started_at\":\"2026-11-26T05:00:00+00:00\"", json);
        Assert.Contains("\"app_name\":\"code.exe\"", json);
        Assert.Contains("\"is_idle\":true", json);
        Assert.DoesNotContain("domain", json); // nulls omitted
    }
}

public class LocalStoreTests
{
    [Fact]
    public void Key_values_and_times_round_trip()
    {
        using var dir = new TempDir();
        var t = DateTimeOffset.UtcNow;
        using (var s = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots")))
        {
            s.Set("state", "WORKING");
            s.SetTime("last_alive", t);
            s.SetJson("config", new AgentConfig { Timezone = "UTC" });
        }
        using var s2 = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        Assert.Equal("WORKING", s2.Get("state"));
        Assert.Equal(t, s2.GetTime("last_alive"));
        Assert.Equal("UTC", s2.GetJson<AgentConfig>("config")!.Timezone);
        s2.Set("state", null);
        Assert.Null(s2.Get("state"));
    }

    [Fact]
    public void Event_queue_peek_and_delete()
    {
        using var dir = new TempDir();
        using var s = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var t = DateTimeOffset.UtcNow;
        s.EnqueueEvents(Enumerable.Range(0, 5).Select(i => new ActivityEvent { StartedAt = t, EndedAt = t.AddSeconds(i + 1), AppName = $"a{i}" }));
        var (maxId, events) = s.PeekEvents(3);
        Assert.Equal(3, events.Count);
        Assert.Equal("a0", events[0].AppName);
        s.DeleteEventsUpTo(maxId);
        Assert.Equal(2, s.PeekEvents(10).Events.Count);
        Assert.Equal(2, s.QueueLength());
    }

    [Fact]
    public void Screenshot_queue_keeps_files_until_deleted_and_is_bounded()
    {
        using var dir = new TempDir();
        using var s = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        for (var i = 0; i < LocalStore.MaxQueuedShots + 5; i++) s.EnqueueShot(DateTimeOffset.UtcNow, 2, [1, 2, 3]);
        Assert.Equal(LocalStore.MaxQueuedShots, Directory.GetFiles(Path.Combine(dir.Path, "shots")).Length);
        var shot = s.PeekShot()!;
        Assert.Equal(2, shot.MonitorCount);
        Assert.True(File.Exists(shot.Path));
        s.DeleteShot(shot);
        Assert.False(File.Exists(shot.Path));
    }

    [Fact]
    public void Lock_reports_queue()
    {
        using var dir = new TempDir();
        using var s = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var t = new DateTimeOffset(2026, 11, 26, 6, 0, 0, TimeSpan.Zero);
        s.EnqueueLockReport(t, t.AddMinutes(30));
        var r = s.PeekLockReport()!;
        Assert.Equal(t, r.ClosedAt);
        Assert.Equal(t.AddMinutes(30), r.ReopenedAt);
        s.DeleteLockReport(r.Id);
        Assert.Null(s.PeekLockReport());
    }
}

public class TokenStoreTests
{
    [Fact]
    public void Dpapi_round_trip_and_file_is_not_plaintext()
    {
        using var dir = new TempDir();
        var path = Path.Combine(dir.Path, "device.token");
        var store = new TokenStore(path);
        Assert.Null(store.Load());
        store.Save("secret-device-token");
        Assert.Equal("secret-device-token", store.Load());
        Assert.DoesNotContain("secret-device-token", Encoding.UTF8.GetString(File.ReadAllBytes(path)));
        store.Delete();
        Assert.Null(store.Load());
    }
}

public class PipeChannelTests
{
    [Fact]
    public async Task Messages_round_trip_including_large_payloads()
    {
        var ms = new MemoryStream();
        using (var w = new PipeChannel(ms))
        {
            await w.WriteAsync(new PipeMessage { Type = PipeTypes.Hello, Role = "tray" }, CancellationToken.None);
            await w.WriteAsync(new PipeMessage { Type = PipeTypes.Screenshot, ImageBase64 = new string('A', 300_000) }, CancellationToken.None);
        }
        ms.Position = 0;
        using var r = new PipeChannel(ms);
        var a = await r.ReadAsync(CancellationToken.None);
        var b = await r.ReadAsync(CancellationToken.None);
        Assert.Equal("tray", a!.Role);
        Assert.Equal(300_000, b!.ImageBase64!.Length);
        Assert.Null(await r.ReadAsync(CancellationToken.None));
    }
}

public class ApiClientTests
{
    private sealed class FakeHandler(Func<HttpRequestMessage, HttpResponseMessage> respond) : HttpMessageHandler
    {
        public List<(HttpRequestMessage Request, string? Body)> Seen { get; } = [];

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Seen.Add((request, request.Content is null ? null : await request.Content.ReadAsStringAsync(ct)));
            return respond(request);
        }
    }

    private static HttpResponseMessage JsonResponse(string json, HttpStatusCode code = HttpStatusCode.OK) =>
        new(code) { Content = new StringContent(json, Encoding.UTF8, "application/json") };

    [Fact]
    public async Task Sends_device_token_and_snake_case_body()
    {
        var h = new FakeHandler(_ => JsonResponse("""{"action":"lock","lock_event_id":3,"working_gap_min":25.5,"reason":"locked","reasons":["meeting"]}"""));
        using var api = new ApiClient(new Uri("https://mon.example.com"), h) { Token = "tok" };
        var t = new DateTimeOffset(2026, 11, 26, 6, 0, 0, TimeSpan.FromHours(5.5));
        var r = await api.PostLockEventAsync(t, t.AddMinutes(30), "closed", CancellationToken.None);
        Assert.Equal("lock", r.Action);
        Assert.Equal(3, r.LockEventId);
        var (req, body) = h.Seen.Single();
        Assert.Equal("Device", req.Headers.Authorization!.Scheme);
        Assert.Equal("tok", req.Headers.Authorization.Parameter);
        Assert.Equal("/api/agent/lock-events", req.RequestUri!.AbsolutePath);
        Assert.Contains("\"closed_at\":\"2026-11-26T00:30:00+00:00\"", body);
    }

    [Fact]
    public async Task Classifies_errors()
    {
        using var unauthorized = new ApiClient(new Uri("https://x"), new FakeHandler(_ => JsonResponse("{}", HttpStatusCode.Unauthorized))) { Token = "t" };
        var e1 = await Assert.ThrowsAsync<ApiException>(() => unauthorized.GetStateAsync(CancellationToken.None));
        Assert.True(e1.IsUnauthorized);
        Assert.False(e1.IsRetryable);

        using var down = new ApiClient(new Uri("https://x"), new FakeHandler(_ => throw new HttpRequestException("no route"))) { Token = "t" };
        var e2 = await Assert.ThrowsAsync<ApiException>(() => down.GetStateAsync(CancellationToken.None));
        Assert.True(e2.IsRetryable);

        using var bad = new ApiClient(new Uri("https://x"), new FakeHandler(_ => JsonResponse("{}", HttpStatusCode.UnprocessableEntity))) { Token = "t" };
        var e3 = await Assert.ThrowsAsync<ApiException>(() => bad.GetStateAsync(CancellationToken.None));
        Assert.False(e3.IsRetryable);

        using var notEnrolled = new ApiClient(new Uri("https://x"), new FakeHandler(_ => JsonResponse("{}")));
        Assert.True((await Assert.ThrowsAsync<ApiException>(() => notEnrolled.GetStateAsync(CancellationToken.None))).IsUnauthorized);
    }

    [Fact]
    public void Websocket_uri_follows_scheme()
    {
        using var a = new ApiClient(new Uri("https://mon.example.com/"));
        Assert.Equal("wss://mon.example.com/ws/agent", a.WebSocketUri.ToString());
        using var b = new ApiClient(new Uri("http://localhost:8000"));
        Assert.Equal("ws://localhost:8000/ws/agent", b.WebSocketUri.ToString());
    }
}

public class PipePeerTests
{
    [Fact]
    public void Service_pid_is_readable_without_admin_rights()
    {
        // EventLog always runs; a standard user may query its status (the same right install.ps1 gives for MonitorAgent).
        var pid = PipePeer.ServicePid("EventLog");
        Assert.True(pid > 0);
        Assert.Equal(0u, PipePeer.ServicePid("NoSuchService-" + Guid.NewGuid().ToString("N")));
    }

    [Fact]
    public void Folder_check_matches_exact_exe_in_folder()
    {
        Assert.True(PipePeer.IsInFolder(@"C:\Program Files\MonitorAgent\Monitor.Tray.exe", @"C:\Program Files\MonitorAgent\", "monitor.tray.exe"));
        Assert.False(PipePeer.IsInFolder(@"C:\Users\x\Monitor.Tray.exe", @"C:\Program Files\MonitorAgent\", "Monitor.Tray.exe"));
        Assert.False(PipePeer.IsInFolder(null, @"C:\Program Files\MonitorAgent\", "Monitor.Tray.exe"));
    }
}
