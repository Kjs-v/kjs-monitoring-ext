namespace Monitor.Core.Tracking;

/// <summary>
/// No mouse or keyboard input for lock.idle_lock_min while counting is on (AgentRuntime.IdleLockOn). Time before
/// that (a lock screen; off duty and breaks without idle_lock_always) never counts, and neither does sleep: an
/// approved unlock, ending a break and waking up start a fresh count.
/// </summary>
public sealed class IdleLockRule
{
    /// <summary>Longer than this between two checks (or a clock set back): the laptop slept.</summary>
    private static readonly TimeSpan MaxPause = TimeSpan.FromSeconds(90);

    private DateTimeOffset? _countFrom;
    private DateTimeOffset _lastCheck;

    /// <returns>When the idle time began, if the laptop must be locked now; otherwise null.</returns>
    public DateTimeOffset? Check(DateTimeOffset now, bool counting, TimeSpan idle, LockConfig cfg)
    {
        if (now - _lastCheck > MaxPause || now < _lastCheck) _countFrom = null;
        _lastCheck = now;
        if (!counting || !cfg.Enabled || cfg.IdleLockMin <= 0)
        {
            _countFrom = null;
            return null;
        }
        _countFrom ??= now;
        var since = now - idle > _countFrom ? now - idle : _countFrom.Value;
        return now - since >= TimeSpan.FromMinutes(cfg.IdleLockMin) ? since : null;
    }

    /// <summary>Input is per Windows user. Someone switched away is always idle and must not lock the one working, but
    /// switching to the sign-in screen must not stop the count either. <paramref name="consoleUser"/> is empty when
    /// nobody is signed in at the screen.</summary>
    public static bool SessionCounts(uint own, uint console, bool ownActive, Func<string> consoleUser) =>
        own == console || ownActive || console == 0xFFFFFFFF || consoleUser().Length == 0;

    /// <summary>The service was told. If the server answers "no lock", count again from here.</summary>
    public void Reported(DateTimeOffset now) => _countFrom = now;
}
