namespace Monitor.Service;

/// <summary>Auto-reset wake-up signal for background loops ("do it now instead of at the next tick").</summary>
public sealed class Signal
{
    private readonly SemaphoreSlim _sem = new(0, 1);

    public void Set()
    {
        try { _sem.Release(); }
        catch (SemaphoreFullException) { }
    }

    /// <returns>true if signalled, false on timeout.</returns>
    public Task<bool> WaitAsync(TimeSpan timeout, CancellationToken ct) => _sem.WaitAsync(timeout, ct);
}

/// <summary>Named signals shared by the workers.</summary>
public sealed class Signals
{
    public Signal Upload { get; } = new();
    public Signal RefreshState { get; } = new();
    public Signal GapCheck { get; } = new();
    public Signal TrayCheck { get; } = new();
}
