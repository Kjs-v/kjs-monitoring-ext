using System.Net;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;

namespace Monitor.Tests;

public class ShotPerMonitorTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);

    [Fact]
    public void The_queue_remembers_which_monitor_in_order()
    {
        using var dir = new TempDir();
        using var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        foreach (int? m in new int?[] { 1, 2, null }) store.EnqueueShot(T, 2, [1, 2, 3], m);
        var got = new List<int?>();
        while (store.PeekShot() is { } s)
        {
            Assert.Equal((T, 2), (s.TakenAt, s.MonitorCount));
            got.Add(s.Monitor);
            store.DeleteShot(s);
        }
        Assert.Equal(new int?[] { 1, 2, null }, got);
    }

    [Fact]
    public void Screenshots_queued_by_the_version_before_are_still_sent()
    {
        using var dir = new TempDir();
        var file = Path.Combine(dir.Path, "a.db");
        using (var db = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={file};Pooling=False"))
        {
            db.Open();
            using var c = db.CreateCommand();
            c.CommandText = "CREATE TABLE shots (id INTEGER PRIMARY KEY AUTOINCREMENT, taken_at TEXT NOT NULL, monitor_count INTEGER NOT NULL, path TEXT NOT NULL);" +
                            "INSERT INTO shots(taken_at, monitor_count, path) VALUES('2026-12-01T04:00:00Z', 2, 'x.jpg')";
            c.ExecuteNonQuery();
        }
        for (var i = 0; i < 2; i++) // the second start must not fail either
        {
            using var store = new LocalStore(file, Path.Combine(dir.Path, "shots"));
            Assert.Equal((2, null), (store.PeekShot()!.MonitorCount, store.PeekShot()!.Monitor));
        }
    }

    private sealed class Capture : HttpMessageHandler
    {
        public string Body = "";

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Body = await request.Content!.ReadAsStringAsync(ct);
            return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent("{\"stored\":true}", System.Text.Encoding.UTF8, "application/json") };
        }
    }

    [Theory]
    [InlineData(2, true)]
    [InlineData(null, false)]
    public async Task The_monitor_is_sent_only_when_there_is_one(int? monitor, bool sent)
    {
        var http = new Capture();
        using var api = new ApiClient(new Uri("http://localhost"), http) { Token = "t" };
        Assert.True((await api.PostScreenshotAsync(T, 2, monitor, [1], CancellationToken.None)).Stored);
        Assert.Equal(sent, http.Body.Contains("name=monitor\r\n") || http.Body.Contains("name=\"monitor\"\r\n"));
        Assert.Contains("monitor_count", http.Body);
    }

    [Fact]
    public void Names_match_the_server_and_an_older_server_means_all_in_one()
    {
        Assert.True(Json.Deserialize<AgentConfig>("""{"tracking":{"screenshot_per_monitor":true}}""")!.Tracking.ScreenshotPerMonitor);
        Assert.False(new TrackingConfig().ScreenshotPerMonitor);
        Assert.Contains("\"monitor\":2", Json.Serialize(new PipeMessage { Type = PipeTypes.Screenshot, Monitor = 2 }));
    }
}
