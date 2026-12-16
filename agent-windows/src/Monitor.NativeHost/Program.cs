using System.Buffers.Binary;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;

namespace Monitor.NativeHost;

/// <summary>
/// Chrome/Edge native-messaging host (started by the browser for the monitoring extension).
/// Extension -> host: {"type":"events","id":"..."?,"events":[{"domain","title","url"?,"started_at","ended_at"}]}
///   (at most 200 events / 512 KB per message)
/// Extension -> host: {"type":"open","items":[{"item","app","domain","title","url"?,"sound_sec","started_at","ended_at"}]}
/// Host -> extension: {"type":"status","tracking":bool,"connected":bool,"links":bool,"open":bool,"open_sec":number,"idle_sec":number}
/// Host -> extension: {"type":"ack","id":"..."} once the events batch with that id was handed to the service. No ack
///   when it could not be (the extension sends it again); never one for a batch without an id (older extensions).
/// Web activity is forwarded to the service over the local pipe; the browser never sees server credentials.
/// </summary>
internal static class Program
{
    private const int MaxMessageBytes = 1024 * 1024; // browser -> host limit we accept

    private sealed class WebEvent
    {
        public string? Domain { get; set; }
        public string? Title { get; set; }
        public string? Url { get; set; }
        public DateTimeOffset StartedAt { get; set; }
        public DateTimeOffset EndedAt { get; set; }
    }

    private sealed class ExtensionMessage
    {
        public string Type { get; set; } = "";
        public string? Id { get; set; }
        public List<WebEvent>? Events { get; set; }
        public List<OpenTab>? Items { get; set; }
    }

    private sealed class OpenTab
    {
        public string? Item { get; set; }
        public string? App { get; set; }
        public string? Domain { get; set; }
        public string? Title { get; set; }
        public string? Url { get; set; }
        public int SoundSec { get; set; }
        public DateTimeOffset StartedAt { get; set; }
        public DateTimeOffset EndedAt { get; set; }
    }

    private sealed class StatusOut
    {
        [JsonPropertyName("type")] public string Type { get; set; } = "status";
        [JsonPropertyName("tracking")] public bool Tracking { get; set; }
        [JsonPropertyName("connected")] public bool Connected { get; set; }
        [JsonPropertyName("links")] public bool Links { get; set; }
        [JsonPropertyName("open")] public bool Open { get; set; }
        [JsonPropertyName("open_sec")] public int OpenSec { get; set; }
        [JsonPropertyName("idle_sec")]
        [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
        public int? IdleSec { get; set; }
    }

    private sealed class AckOut
    {
        [JsonPropertyName("type")] public string Type { get; set; } = "ack";
        [JsonPropertyName("id")] public string Id { get; set; } = "";
    }

    private static readonly Lock StdoutGate = new();

    private static async Task<int> Main()
    {
        using var stdin = Console.OpenStandardInput();
        using var stdout = Console.OpenStandardOutput();
        using var pipe = new PipeClient("native");
        var tracking = false;
        int? idleSec = null; // last known, also sent while the service is away
        List<OpenItemDto> unsent = []; // the service was restarting

        pipe.MessageReceived += m =>
        {
            if (m.Type != PipeTypes.Status) return;
            tracking = m.Tracking == true;
            var t = m.Config?.Tracking;
            if (t is not null) idleSec = Math.Max(1, t.IdleThresholdMin) * 60;
            Write(stdout, new StatusOut
            {
                Tracking = tracking, Connected = true, Links = t?.RecordLinks == true,
                Open = tracking && t?.OpenItemsEnabled == true, OpenSec = t?.OpenItemsSec ?? 60, IdleSec = idleSec,
            });
        };
        pipe.ConnectionChanged += c => { if (!c) Write(stdout, new StatusOut { Tracking = false, Connected = false, IdleSec = idleSec }); };
        pipe.Start();

        while (true)
        {
            var (result, body) = await NativeMessaging.ReadAsync(stdin, MaxMessageBytes);
            if (result == NativeMessaging.ReadResult.Closed) return 0; // browser closed the port
            if (result == NativeMessaging.ReadResult.Broken) return 1;
            if (result == NativeMessaging.ReadResult.Skipped) continue; // too large: dropped, never acked

            ExtensionMessage? msg;
            try { msg = JsonSerializer.Deserialize<ExtensionMessage>(body, Json.Options); }
            catch (JsonException) { continue; }
            if (msg?.Type == "open" && msg.Items is { Count: > 0 })
            {
                var items = msg.Items.Where(i => i is not null && !string.IsNullOrEmpty(i.Item) && !string.IsNullOrWhiteSpace(i.Domain) && i.EndedAt > i.StartedAt)
                    .Take(1000)
                    .Select(i => new OpenItemDto
                    {
                        Kind = "tab", Item = $"{i.App}:{i.Item}", AppName = i.App, Domain = i.Domain!.Trim().ToLowerInvariant(),
                        Title = i.Title, Url = i.Url, SoundSec = i.SoundSec, StartedAt = i.StartedAt, EndedAt = i.EndedAt,
                    })
                    .ToList();
                items = [.. unsent.Concat(items).TakeLast(2000)];
                unsent = items.Count == 0 || await pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.OpenItems, OpenItems = items })
                    ? [] : items;
                continue;
            }
            if (msg?.Type != "events") continue;

            // Forwarded whatever the tracking flag here says: this flag lags behind, and the last span of a working
            // period arrives just after it ended. The service keeps only what began before tracking was switched off
            // and the server keeps only what falls inside working time.
            var events = (msg.Events ?? [])
                .Where(e => e is not null && !string.IsNullOrWhiteSpace(e.Domain) && e.EndedAt > e.StartedAt)
                .Select(e => new ActivityEvent
                {
                    Source = "web",
                    StartedAt = e.StartedAt,
                    EndedAt = e.EndedAt,
                    Domain = e.Domain!.Trim().ToLowerInvariant(),
                    WindowTitle = e.Title,
                    Url = e.Url,
                })
                .ToList();
            var sent = await NativeMessaging.ForwardAsync(events,
                chunk => pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.Events, Events = chunk }));
            // Nothing valid in it counts as handed over, or the extension would send it again for ever.
            if (sent && !string.IsNullOrEmpty(msg.Id)) Write(stdout, new AckOut { Id = msg.Id });
        }
    }

    private static void Write<T>(Stream stdout, T msg)
    {
        var json = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(msg));
        var header = new byte[4];
        BinaryPrimitives.WriteInt32LittleEndian(header, json.Length);
        lock (StdoutGate)
        {
            try
            {
                stdout.Write(header);
                stdout.Write(json);
                stdout.Flush();
            }
            catch (IOException) { }
        }
    }
}
