namespace Monitor.Core.Tracking;

/// <summary>
/// No mouse or keyboard input for lock.idle_lock_min of working time. Time before tracking started (off duty, a
/// break, the lock screen) never counts: ending a break or an approved unlock starts a fresh count.
/// </summary>
public sealed class IdleLockRule
{
    private DateTimeOffset? _countFrom;

    /// <returns>When the idle time began, if the laptop must be locked now; otherwise null.</returns>
    public DateTimeOffset? Check(DateTimeOffset now, bool tracking, TimeSpan idle, LockConfig cfg)
    {
        if (!tracking || !cfg.Enabled || cfg.IdleLockMin <= 0)
        {
            _countFrom = null;
            return null;
        }
        _countFrom ??= now;
        var since = now - idle > _countFrom ? now - idle : _countFrom.Value;
        return now - since >= TimeSpan.FromMinutes(cfg.IdleLockMin) ? since : null;
    }

    /// <summary>The service was told. If the server answers "no lock", count again from here.</summary>
    public void Reported(DateTimeOffset now) => _countFrom = now;
}
