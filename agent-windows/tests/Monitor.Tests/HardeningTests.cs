using System.Buffers.Binary;
using System.Text;
using Microsoft.Data.Sqlite;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;
using Monitor.NativeHost;
using Monitor.Service.Native;
using Monitor.Service.Workers;

namespace Monitor.Tests;

public class DevModeTests
{
    [Fact]
    public void Dev_mode_cannot_be_switched_on_in_release()
    {
        var old = Environment.GetEnvironmentVariable("MONITOR_AGENT_DEV");
        try
        {
            Environment.SetEnvironmentVariable("MONITOR_AGENT_DEV", "1");
#if DEBUG
            Assert.True(AgentPaths.DevMode);
#else
            Assert.False(AgentPaths.DevMode);
#endif
        }
        finally
        {
            Environment.SetEnvironmentVariable("MONITOR_AGENT_DEV", old);
        }
    }
}

public class TrayEnvironmentTests
{
    [Fact]
    public void Runtime_and_agent_variables_are_removed()
    {
        var kept = TrayLauncher.FilterEnvironment([
            "=C:=C:\\Users\\a", "PATH=C:\\Windows", "USERPROFILE=C:\\Users\\a",
            "DOTNET_STARTUP_HOOKS=C:\\evil.dll", "dotnet_additional_deps=x", "COR_ENABLE_PROFILING=1", "COR_PROFILER={x}",
            "CORECLR_PROFILER_PATH=C:\\p.dll", "COMPlus_ReadyToRun=0", "MONITOR_AGENT_DEV=1", "MONITOR_AGENT_DATA=C:\\x",
        ]);
        Assert.Equal(["=C:=C:\\Users\\a", "PATH=C:\\Windows", "USERPROFILE=C:\\Users\\a"], kept);
    }
}

public class HelloTests
{
    [Fact]
    public void Hello_must_come_from_the_process_on_the_pipe()
    {
        var hello = new PipeMessage { Type = PipeTypes.Hello, Role = "tray", Pid = 1234 };
        Assert.True(TrayHub.HelloAccepted(hello, "tray", 1234));
        Assert.True(TrayHub.HelloAccepted(hello, "*", 1234));
        Assert.False(TrayHub.HelloAccepted(hello, "tray", 999));   // handle passed to another process
        Assert.False(TrayHub.HelloAccepted(hello, "tray", 0));     // pid unknown
        Assert.False(TrayHub.HelloAccepted(hello, "native", 1234)); // exe is the native host, claims tray
        Assert.False(TrayHub.HelloAccepted(new PipeMessage { Type = PipeTypes.Hello, Role = "tray" }, "tray", 1234));
        Assert.False(TrayHub.HelloAccepted(new PipeMessage { Type = PipeTypes.Events, Role = "tray", Pid = 1234 }, "tray", 1234));
        Assert.False(TrayHub.HelloAccepted(new PipeMessage { Type = PipeTypes.Hello, Role = "admin", Pid = 1234 }, "*", 1234));
    }
}

public class ServerUrlTests
{
    [Theory]
    [InlineData("https://mon.example.com", true)]
    [InlineData("https://mon.example.com:8443/", true)]
    [InlineData("http://localhost:8000", true)]
    [InlineData("http://127.0.0.1:8000", true)]
    [InlineData("http://[::1]:8000", true)]
    [InlineData("http://mon.example.com", false)]
    [InlineData("http://192.168.1.10:8000", false)]
    [InlineData("http://localhost.evil.com", false)]
    [InlineData("ftp://localhost", false)]
    [InlineData("mon.example.com", false)]
    [InlineData("", false)]
    public void Plain_http_only_to_loopback(string url, bool ok) =>
        Assert.Equal(ok, AgentSettings.ParseServerUrl(url) is not null);
}

public class ApiErrorMessageTests
{
    [Fact]
    public void Error_message_has_no_response_body()
    {
        const string body = """{"detail":[{"type":"string_too_long","loc":["body","events",0,"window_title"],"msg":"String should have at most 2000 characters","input":"Secret salary.xlsx - Excel"}]}""";
        var m = ApiClient.ErrorMessage(422, new Uri("https://x/api/agent/events?a=b"), body);
        Assert.Equal("422 /api/agent/events: string_too_long: String should have at most 2000 characters", m);
        Assert.DoesNotContain("Secret", m);

        Assert.Equal("500 /api/agent/state", ApiClient.ErrorMessage(500, new Uri("api/agent/state", UriKind.Relative), "<html>Secret</html>"));
        Assert.Equal("404 /api/agent/open-items", ApiClient.ErrorMessage(404, new Uri("https://x/api/agent/open-items"), """{"detail":"Not Found: Secret"}"""));
    }

    [Fact]
    public async Task Api_exception_message_is_sanitised()
    {
        var h = new BodyHandler("""{"detail":[{"type":"missing","msg":"Field required","input":{"title":"Secret"}}]}""");
        using var api = new ApiClient(new Uri("https://x"), h) { Token = "t" };
        var e = await Assert.ThrowsAsync<ApiException>(() => api.PostEventsAsync([], CancellationToken.None));
        Assert.Equal("422 /api/agent/events: missing: Field required", e.Message);
    }

    private sealed class BodyHandler(string body) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct) =>
            Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.UnprocessableEntity)
            {
                Content = new StringContent(body, Encoding.UTF8, "application/json"),
            });
    }
}

public class BadQueueRowTests
{
    private static void Sql(string db, string sql)
    {
        using var c = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = db, Pooling = false }.ToString());
        c.Open();
        using var cmd = c.CreateCommand();
        cmd.CommandText = sql;
        cmd.ExecuteNonQuery();
    }

    [Fact]
    public void Unreadable_rows_are_dropped_instead_of_blocking_the_queue()
    {
        using var dir = new TempDir();
        var db = Path.Combine(dir.Path, "a.db");
        using var s = new LocalStore(db, Path.Combine(dir.Path, "shots"));
        var t = new DateTimeOffset(2026, 11, 26, 6, 0, 0, TimeSpan.Zero);

        Sql(db, "INSERT INTO events(json) VALUES('{not json')");
        s.EnqueueEvents([new ActivityEvent { StartedAt = t, EndedAt = t.AddSeconds(5), AppName = "ok" }]);
        var (maxId, events) = s.PeekEvents(10);
        Assert.Equal("ok", Assert.Single(events).AppName);
        Assert.Equal(2, maxId);
        Assert.Single(s.PeekEvents(10).Events); // bad row already gone, good one still queued

        Sql(db, "INSERT INTO shots(taken_at, monitor_count, path) VALUES('yesterday', 1, 'x.jpg')");
        s.EnqueueShot(t, 1, [1, 2, 3]);
        var shot = s.PeekShot()!;
        Assert.Equal(t, shot.TakenAt);

        Sql(db, "INSERT INTO lock_reports(closed_at, reopened_at, kind) VALUES('garbage', 'garbage', 'closed')");
        s.EnqueueLockReport(t, t.AddMinutes(30));
        var r = s.PeekLockReport()!;
        Assert.Equal(t, r.ClosedAt);
        Assert.Equal(1, s.LockReportCount());
    }

    [Fact]
    public void Old_database_gets_lock_report_attempts()
    {
        using var dir = new TempDir();
        var db = Path.Combine(dir.Path, "a.db");
        Sql(db, "CREATE TABLE lock_reports (id INTEGER PRIMARY KEY AUTOINCREMENT, closed_at TEXT NOT NULL, reopened_at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'closed')");
        Sql(db, "INSERT INTO lock_reports(closed_at, reopened_at) VALUES('2026-11-26T06:00:00.0000000+00:00', '2026-11-26T06:30:00.0000000+00:00')");
        using var s = new LocalStore(db, Path.Combine(dir.Path, "shots"));
        var r = s.PeekLockReport()!;
        Assert.Equal(0, r.Attempts);
        Assert.Equal(1, s.AddLockReportAttempt(r.Id));
        Assert.Equal(2, s.AddLockReportAttempt(r.Id));
        Assert.Equal(2, s.PeekLockReport()!.Attempts);
    }
}

public class UploadQueueTests
{
    [Fact]
    public void Only_network_errors_and_revocation_stop_the_round()
    {
        Assert.Equal(UploadWorker.QueueOutcome.StopRound, UploadWorker.Classify(new ApiException(null, "network error")));
        Assert.Equal(UploadWorker.QueueOutcome.Revoked, UploadWorker.Classify(new ApiException(System.Net.HttpStatusCode.Unauthorized, "401")));
        Assert.Equal(UploadWorker.QueueOutcome.NextQueue, UploadWorker.Classify(new ApiException(System.Net.HttpStatusCode.InternalServerError, "500")));
        Assert.Equal(UploadWorker.QueueOutcome.NextQueue, UploadWorker.Classify(new ApiException(System.Net.HttpStatusCode.TooManyRequests, "429")));
        Assert.Equal(UploadWorker.QueueOutcome.NextQueue, UploadWorker.Classify(new IOException("disk")));
    }
}

public class TrackingWindowTests
{
    [Fact]
    public void Keeps_activity_from_before_tracking_was_switched_off()
    {
        var w = new TrackingWindow();
        var t = new DateTimeOffset(2026, 11, 26, 6, 0, 0, TimeSpan.Zero);
        Assert.Equal(DateTimeOffset.MinValue, w.Cutoff); // never tracked since start: nothing
        w.Observe(true, t);
        Assert.Null(w.Cutoff);
        w.Observe(false, t.AddHours(1));
        Assert.Equal(t.AddHours(1), w.Cutoff);
        w.Observe(false, t.AddHours(2));                 // still off: the moment it went off stays
        Assert.Equal(t.AddHours(1), w.Cutoff);
        w.Observe(true, t.AddHours(3));
        Assert.Null(w.Cutoff);
    }
}

public class NativeHostTests
{
    private static byte[] Frame(int len, byte fill = (byte)'x')
    {
        var b = new byte[4 + Math.Max(len, 0)];
        BinaryPrimitives.WriteInt32LittleEndian(b, len);
        Array.Fill(b, fill, 4, b.Length - 4);
        return b;
    }

    [Fact]
    public async Task Oversized_message_is_skipped_and_reading_continues()
    {
        using var input = new MemoryStream([.. Frame(200_000), .. Frame(3, (byte)'a')]);
        Assert.Equal(NativeMessaging.ReadResult.Skipped, (await NativeMessaging.ReadAsync(input, 100_000)).Result);
        var (result, body) = await NativeMessaging.ReadAsync(input, 100_000);
        Assert.Equal(NativeMessaging.ReadResult.Message, result);
        Assert.Equal("aaa", Encoding.ASCII.GetString(body!));
        Assert.Equal(NativeMessaging.ReadResult.Closed, (await NativeMessaging.ReadAsync(input, 100_000)).Result);
    }

    [Fact]
    public async Task Bad_length_or_cut_off_stream_ends_the_host()
    {
        using var negative = new MemoryStream(Frame(-5));
        Assert.Equal(NativeMessaging.ReadResult.Broken, (await NativeMessaging.ReadAsync(negative, 100)).Result);
        using var cut = new MemoryStream(Frame(500)[..100]);
        Assert.Equal(NativeMessaging.ReadResult.Closed, (await NativeMessaging.ReadAsync(cut, 1000)).Result);
        using var cutWhileSkipping = new MemoryStream(Frame(5000)[..100]);
        Assert.Equal(NativeMessaging.ReadResult.Closed, (await NativeMessaging.ReadAsync(cutWhileSkipping, 1000)).Result);
    }

    [Fact]
    public async Task All_events_are_forwarded_in_chunks_and_acked_only_if_all_were_sent()
    {
        var events = Enumerable.Range(0, 2500).Select(i => new ActivityEvent { Source = "web", Domain = $"d{i}" }).ToList();
        var chunks = new List<int>();
        Assert.True(await NativeMessaging.ForwardAsync(events, c => { chunks.Add(c.Count); return Task.FromResult(true); }));
        Assert.Equal([1000, 1000, 500], chunks);

        var calls = 0;
        Assert.False(await NativeMessaging.ForwardAsync(events, _ => Task.FromResult(++calls < 2)));
        Assert.Equal(2, calls); // stops at the failed chunk

        Assert.True(await NativeMessaging.ForwardAsync([], _ => Task.FromResult(false))); // nothing to hand over
    }
}
