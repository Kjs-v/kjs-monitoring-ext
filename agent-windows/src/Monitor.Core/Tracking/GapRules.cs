namespace Monitor.Core.Tracking;

/// <summary>Agent-side lock rules. The server makes the real decision (it subtracts breaks and off-duty time).</summary>
public static class GapRules
{
    /// <summary>Report a closed/asleep/off gap when the raw gap is longer than the threshold.
    /// The working-time part can only be shorter, so shorter gaps can never lock.</summary>
    public static bool ShouldReport(TimeSpan gap, LockConfig cfg) =>
        cfg.Enabled && gap.TotalMinutes > cfg.ThresholdMin;

    /// <summary>
    /// Show the lock screen immediately (before or without the server's answer) when the laptop was in working time
    /// at the moment it was closed. If the server then says "none" (e.g. the gap was a break) the screen is removed.
    /// </summary>
    public static bool LockImmediately(TimeSpan gap, string stateAtClose, LockConfig cfg) =>
        ShouldReport(gap, cfg) && stateAtClose is DeviceStates.Working or DeviceStates.Locked;

    /// <summary>Two gaps for the same close (sleep detected + lid opened): only the part after the last handled gap counts.</summary>
    public static (DateTimeOffset ClosedAt, DateTimeOffset ReopenedAt)? Trim(
        DateTimeOffset closedAt, DateTimeOffset reopenedAt, DateTimeOffset? lastHandledReopenedAt)
    {
        if (lastHandledReopenedAt is { } last && closedAt < last) closedAt = last;
        return reopenedAt > closedAt ? (closedAt, reopenedAt) : null;
    }
}
