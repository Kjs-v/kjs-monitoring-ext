namespace Monitor.Core.Tracking;

/// <summary>
/// Remembers when tracking was switched off, so activity that was recorded while tracking was on but arrives a
/// little later (the tray's or browser's last open span, a batch retried after a pipe hiccup) is still kept, and
/// anything after that moment is not.
/// </summary>
public sealed class TrackingWindow
{
    private readonly Lock _gate = new();
    private bool _on;
    private DateTimeOffset? _offAt;

    public void Observe(bool tracking, DateTimeOffset now)
    {
        lock (_gate)
        {
            if (_on && !tracking) _offAt = now;
            _on = tracking;
        }
    }

    /// <summary>Activity must start (and is cut to end) before this time. Null: tracking is on, no limit.
    /// <see cref="DateTimeOffset.MinValue"/>: tracking has not been on since the service started.</summary>
    public DateTimeOffset? Cutoff
    {
        get { lock (_gate) return _on ? null : _offAt ?? DateTimeOffset.MinValue; }
    }
}
