using Monitor.Core.Api;

namespace Monitor.Core.Tracking;

/// <summary>One thing seen open right now. <paramref name="Item"/> tells two windows with the same title apart.</summary>
public readonly record struct SeenItem(string Kind, string Item, string App, string? Title = null, bool System = false);

/// <summary>
/// Turns "what is open right now" into items with a start and an end. An item still open is handed out again and again
/// with the same start and a later end; the server moves its end forward. Nothing is open while not tracking, and a
/// pause between two looks (sleep) ends everything at the last look.
/// </summary>
public sealed class OpenItemTracker
{
    /// <summary>A title that changes all the time (a timer, a progress bar) must not become thousands of items.</summary>
    public const int MaxTitlesPerHour = 120;
    public const string ChangingTitle = "(changing title)";
    public const int MaxClosed = 2000;
    private static readonly TimeSpan MaxPause = TimeSpan.FromSeconds(90);

    private sealed class Span
    {
        public required SeenItem Seen;
        public DateTimeOffset Start, End;
    }

    private readonly Dictionary<SeenItem, Span> _open = [];
    private readonly Dictionary<(string Kind, string Item), HashSet<string>> _titles = [];
    private readonly List<Span> _closed = [];
    private List<OpenItemDto> _unsent = [];
    private DateTimeOffset _last, _titlesSince;

    public int OpenCount => _open.Count;

    public void Update(DateTimeOffset now, IEnumerable<SeenItem> seen)
    {
        if (now < _last || now - _last > MaxPause) CloseAll();
        _last = now;
        if (now < _titlesSince || now - _titlesSince >= TimeSpan.FromHours(1))
        {
            _titles.Clear();
            _titlesSince = now;
        }
        var current = new HashSet<SeenItem>();
        foreach (var raw in seen)
        {
            var s = raw with { App = Cut(raw.App, 500) ?? "unknown", Title = Cut(raw.Title, 2000), Item = Cut(raw.Item, 200) ?? "" };
            if (s.Title is { } title)
            {
                var seenTitles = _titles.TryGetValue((s.Kind, s.Item), out var known) ? known : _titles[(s.Kind, s.Item)] = [];
                // Too many different titles for one window this hour: no more of them, but never a wrong one.
                if (!seenTitles.Contains(title) && seenTitles.Count >= MaxTitlesPerHour) s = s with { Title = ChangingTitle };
                else seenTitles.Add(title);
            }
            if (!_open.ContainsKey(s)) _open[s] = new Span { Seen = s, Start = now, End = now };
            current.Add(s);
        }
        foreach (var gone in _open.Keys.Where(k => !current.Contains(k)).ToList())
        {
            _open[gone].End = now; // it closed somewhere between the two looks
            Close(gone);
        }
        foreach (var span in _open.Values) span.End = now;
    }

    /// <summary>Tracking stopped (break, off duty, locked).</summary>
    public void Stop() => CloseAll();

    /// <summary>Everything that closed since the last call, and everything still open, for upload.</summary>
    public List<OpenItemDto> Take()
    {
        var list = _unsent.Concat(_closed.Concat(_open.Values).Where(s => s.End > s.Start).Select(s => new OpenItemDto
        {
            Kind = s.Seen.Kind,
            Item = s.Seen.Item,
            AppName = s.Seen.App,
            Title = s.Seen.Title,
            System = s.Seen.System,
            StartedAt = s.Start,
            EndedAt = s.End,
        })).ToList();
        _unsent = [];
        _closed.Clear();
        return list;
    }

    /// <summary>Could not be sent: handed out again with the next Take (the server ignores what it has already).</summary>
    public void GiveBack(IEnumerable<OpenItemDto> items) => _unsent = [.. items.Concat(_unsent).TakeLast(MaxClosed)];

    private void CloseAll()
    {
        foreach (var key in _open.Keys.ToList()) Close(key);
    }

    private void Close(SeenItem key)
    {
        _open.Remove(key, out var span);
        _closed.Add(span!);
        if (_closed.Count > MaxClosed) _closed.RemoveAt(0);
    }

    private static string? Cut(string? s, int max) => s is null ? null : s.Length <= max ? s : s[..max];
}
