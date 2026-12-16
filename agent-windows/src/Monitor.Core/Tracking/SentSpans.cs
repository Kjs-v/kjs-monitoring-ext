namespace Monitor.Core.Tracking;

/// <summary>
/// The spans already handed on, by the times they arrived with (before the clock correction and the tracking
/// cutoff). The browser extension sends a batch again until it is acked: a second copy changed by a new clock
/// offset or a cutoff would look new to the server's duplicate check, so it is skipped here. Remembers the last
/// <c>capacity</c> spans, oldest forgotten first.
/// </summary>
public sealed class SentSpans(int capacity = 20_000)
{
    private readonly record struct Key(string Source, DateTimeOffset Start, DateTimeOffset End, string? App, string? Domain);

    private readonly Lock _gate = new();
    private readonly HashSet<Key> _seen = [];
    private readonly Queue<Key> _order = new();

    /// <summary>True the first time this span is seen (and it is remembered), false for a copy.</summary>
    public bool FirstTime(string source, DateTimeOffset start, DateTimeOffset end, string? app, string? domain)
    {
        var key = new Key(source, start, end, app, domain);
        lock (_gate)
        {
            if (!_seen.Add(key)) return false;
            _order.Enqueue(key);
            if (_order.Count > capacity) _seen.Remove(_order.Dequeue());
            return true;
        }
    }
}
