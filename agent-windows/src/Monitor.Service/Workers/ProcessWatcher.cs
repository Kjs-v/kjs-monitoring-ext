using System.ComponentModel;
using System.Diagnostics;
using Monitor.Core.Tracking;

namespace Monitor.Service.Workers;

/// <summary>
/// Programs without a window too (tracking.background_programs): one item per program name, "system" for the ones Windows
/// runs for itself (session 0). Looks every open_items_sample_sec, so a program that runs shorter can be missed.
/// </summary>
public sealed class ProcessWatcher(AgentRuntime runtime, OpenItemQueue queue, ILogger<ProcessWatcher> log) : BackgroundService
{
    private readonly OpenItemTracker _tracker = new();
    private DateTimeOffset _lastSend = DateTimeOffset.UtcNow;

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            var t = runtime.Config.Tracking;
            try { Tick(DateTimeOffset.UtcNow, Running); }
            catch (Exception e) when (e is Win32Exception or InvalidOperationException)
            {
                log.LogDebug("Programs not listed: {Message}", e.Message); // a program that ended while being listed
            }
            try { await Task.Delay(TimeSpan.FromSeconds(Math.Clamp(t.OpenItemsSampleSec, 1, 60)), ct); }
            catch (OperationCanceledException) { return; }
        }
    }

    internal void Tick(DateTimeOffset now, Func<IEnumerable<(string Name, int Session)>> running)
    {
        var t = runtime.Config.Tracking;
        var on = runtime.Tracking && t.OpenItemsEnabled && t.BackgroundPrograms;
        if (on) _tracker.Update(now, Items(running()));
        else _tracker.Stop();
        if (on && now - _lastSend < TimeSpan.FromSeconds(Math.Clamp(t.OpenItemsSec, 15, 600)) && now >= _lastSend) return;
        _lastSend = now;
        var items = _tracker.Take();
        if (items.Count > 0) queue.Add(items);
    }

    /// <summary>A program that also runs for the signed-in person is theirs, not Windows' own.</summary>
    internal static IEnumerable<SeenItem> Items(IEnumerable<(string Name, int Session)> running) => running
        .Where(p => p.Name.Length > 0 && p.Name != "Idle")
        .GroupBy(p => p.Name, StringComparer.OrdinalIgnoreCase)
        .Select(g => (Name: g.Key.ToLowerInvariant() + ".exe", System: g.All(p => p.Session == 0)))
        .Select(p => new SeenItem("program", p.Name, p.Name, null, p.System));

    private static IEnumerable<(string, int)> Running()
    {
        var all = Process.GetProcesses();
        try
        {
            var list = new List<(string, int)>(all.Length);
            foreach (var p in all)
            {
                try { list.Add((p.ProcessName, p.SessionId)); }
                catch (Exception e) when (e is Win32Exception or InvalidOperationException) { } // just ended
            }
            return list;
        }
        finally
        {
            foreach (var p in all) p.Dispose();
        }
    }
}
