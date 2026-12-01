using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service;

/// <summary>
/// Open items on their way to the upload queue, in server time. The start of an item is converted only once: the clock
/// correction differs a little every time, and a new start would be a new item on the server.
/// </summary>
public sealed class OpenItemQueue(AgentRuntime runtime, LocalStore store)
{
    private const int MaxRemembered = 20_000;
    private readonly Dictionary<(string, string, string?, string?, string?, DateTimeOffset), DateTimeOffset> _starts = [];
    private readonly Lock _gate = new();

    public void Add(IEnumerable<OpenItemDto> items)
    {
        var list = new List<OpenItemDto>();
        lock (_gate)
        {
            if (_starts.Count > MaxRemembered) _starts.Clear();
            foreach (var i in items)
            {
                var key = (i.Kind, i.Item, i.AppName, i.Title, i.Domain, i.StartedAt);
                if (!_starts.TryGetValue(key, out var start)) _starts[key] = start = runtime.ToServerTime(i.StartedAt);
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
