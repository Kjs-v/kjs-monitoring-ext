using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service;

/// <summary>
/// Open items on their way to the upload queue, in server time. The start of an item is converted only once: the clock
/// correction differs a little every time, and a new start would be a new item on the server. Only when the correction
/// turns out to be really different (first contact, Windows put the clock right) what is still open starts anew; what
/// closed before that keeps its place.
/// </summary>
public sealed class OpenItemQueue(AgentRuntime runtime, LocalStore store)
{
    private const int MaxRemembered = 20_000;
    private static readonly TimeSpan Different = TimeSpan.FromSeconds(60); // clearly more than the 30 s below which a clock counts as right

    private sealed record Start(DateTimeOffset Server, DateTimeOffset LastUse);

    private readonly Dictionary<(string, string, string?, string?, string?, DateTimeOffset), Start> _starts = [];
    private readonly Lock _gate = new();

    public void Add(IEnumerable<OpenItemDto> items)
    {
        var list = new List<OpenItemDto>();
        lock (_gate)
        {
            var now = DateTimeOffset.UtcNow;
            if (_starts.Count > MaxRemembered)
                foreach (var old in _starts.Where(s => now - s.Value.LastUse > TimeSpan.FromMinutes(30)).Select(s => s.Key).ToList())
                    _starts.Remove(old); // closed long ago: an open item comes every open_items_sec (10 min at most)
            foreach (var i in items)
            {
                var key = (i.Kind, i.Item, i.AppName, i.Title, i.Domain, i.StartedAt);
                var server = runtime.ToServerTime(i.StartedAt);
                var open = (now - i.EndedAt).Duration() < TimeSpan.FromMinutes(2);
                if (_starts.TryGetValue(key, out var known) && (!open || (known.Server - server).Duration() <= Different)) server = known.Server;
                _starts[key] = new Start(server, now);
                var start = server;
                // by the same correction as the start, so an item never gets a negative length
                var end = start + (i.EndedAt - i.StartedAt);
                list.Add(new OpenItemDto
                {
                    Kind = i.Kind, Item = i.Item, AppName = i.AppName, Title = i.Title, Domain = i.Domain, Url = i.Url,
                    System = i.System, SoundSec = i.SoundSec, StartedAt = start, EndedAt = end,
                });
            }
        }
        if (list.Count > 0) store.EnqueueOpenItems(list);
    }
}
