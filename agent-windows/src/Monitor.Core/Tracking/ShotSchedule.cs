namespace Monitor.Core.Tracking;

/// <summary>When the next screenshot is due. Starts when tracking starts and retries soon after a failed one.</summary>
public sealed class ShotSchedule
{
    /// <summary>A failed shot (screen locked, service restarting) is tried again after this, not a whole interval later.</summary>
    public static readonly TimeSpan RetryAfter = TimeSpan.FromSeconds(30);
    private DateTime? _next;

    /// <summary>The first shot comes 10-120 s after tracking starts (spread, so laptops do not all upload at check-in).</summary>
    public bool Due(DateTime now, bool active, TimeSpan interval, TimeSpan jitter)
    {
        if (!active)
        {
            _next = null;
            return false;
        }
        _next ??= now + TimeSpan.FromSeconds(Random.Shared.Next(10, (int)Math.Min(120, interval.TotalSeconds) + 1));
        // A shorter interval from a config change takes effect immediately.
        if (_next - now > interval + jitter) _next = now + interval;
        return now >= _next;
    }

    public void Taken(DateTime now, TimeSpan interval, TimeSpan jitter) =>
        _next = now + interval + TimeSpan.FromSeconds((Random.Shared.NextDouble() * 2 - 1) * jitter.TotalSeconds);

    public void Failed(DateTime now) => _next = now + RetryAfter;
}
