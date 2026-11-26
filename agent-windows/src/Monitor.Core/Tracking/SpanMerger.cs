using Monitor.Core.Api;

namespace Monitor.Core.Tracking;

/// <summary>
/// Turns periodic foreground-window samples into spans. Consecutive samples with the same app, title and idle flag
/// extend one span; a change closes it. A missing sample (gap &gt; 2.5 × interval, e.g. sleep or paused tracking)
/// ends the span at its last sample.
/// </summary>
public sealed class SpanMerger
{
    public const int MaxTitle = 2000;
    public const int MaxApp = 500;

    private ActivityEvent? _current;
    private DateTimeOffset _lastSample;

    public ActivityEvent? Current => _current;

    /// <returns>The span that was closed by this sample, if any.</returns>
    public ActivityEvent? Sample(DateTimeOffset at, string app, string? title, bool idle, TimeSpan interval)
    {
        app = Trim(app, MaxApp) ?? "unknown";
        title = Trim(title, MaxTitle);
        ActivityEvent? closed = null;
        if (_current is not null)
        {
            var contiguous = at - _lastSample <= interval * 2.5 && at >= _lastSample;
            if (contiguous && _current.AppName == app && _current.WindowTitle == title && _current.IsIdle == idle)
            {
                _current.EndedAt = at;
                _lastSample = at;
                return null;
            }
            if (contiguous) _current.EndedAt = at; // the change happened somewhere in this interval
            closed = Finish(_current);
        }
        _current = new ActivityEvent { Source = "app", StartedAt = at, EndedAt = at, AppName = app, WindowTitle = title, IsIdle = idle };
        _lastSample = at;
        return closed;
    }

    /// <summary>Close the open span (tracking stopped). Returns it if it has any length.</summary>
    public ActivityEvent? Stop()
    {
        var c = _current;
        _current = null;
        return c is null ? null : Finish(c);
    }

    /// <summary>For periodic upload: return the open span so far and continue a new span from its end.</summary>
    public ActivityEvent? Cut()
    {
        if (_current is null || _current.EndedAt <= _current.StartedAt) return null;
        var part = Finish(_current);
        _current = new ActivityEvent
        {
            Source = "app", StartedAt = part!.EndedAt, EndedAt = part.EndedAt,
            AppName = part.AppName, WindowTitle = part.WindowTitle, IsIdle = part.IsIdle,
        };
        return part;
    }

    private static ActivityEvent? Finish(ActivityEvent e) => e.EndedAt > e.StartedAt
        ? new ActivityEvent
        {
            Source = e.Source, StartedAt = e.StartedAt, EndedAt = e.EndedAt,
            AppName = e.AppName, WindowTitle = e.WindowTitle, IsIdle = e.IsIdle,
        }
        : null;

    private static string? Trim(string? s, int max) => s is null ? null : s.Length <= max ? s : s[..max];
}
