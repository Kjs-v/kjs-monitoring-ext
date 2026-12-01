using System.Diagnostics;
using Monitor.Core;
using Monitor.Core.Ipc;
using Monitor.Core.Tracking;

namespace Monitor.Tray;

/// <summary>
/// Every open window (also minimized or behind others) every open_items_sample_sec, sent every open_items_sec. Records
/// only the program and the window title.
/// </summary>
internal sealed class OpenAppsSampler : IDisposable
{
    private const int MaxPerMessage = 1000;
    private readonly PipeClient _pipe;
    private readonly Func<(bool Tracking, AgentConfig Config)> _status;
    private readonly OpenItemTracker _tracker = new();
    private readonly Dictionary<uint, string> _names = [];
    private readonly CancellationTokenSource _cts = new();

    public OpenAppsSampler(PipeClient pipe, Func<(bool, AgentConfig)> status)
    {
        _pipe = pipe;
        _status = status;
        _ = Task.Run(() => LoopAsync(_cts.Token));
    }

    private async Task LoopAsync(CancellationToken ct)
    {
        var lastSend = DateTimeOffset.UtcNow;
        string? lastError = null;
        while (!ct.IsCancellationRequested)
        {
            var (tracking, cfg) = _status();
            var t = cfg.Tracking;
            try
            {
                var now = DateTimeOffset.UtcNow;
                var on = tracking && t.OpenItemsEnabled;
                if (on) _tracker.Update(now, Windows());
                else _tracker.Stop();
                var due = !on || now < lastSend || now - lastSend >= TimeSpan.FromSeconds(Math.Clamp(t.OpenItemsSec, 15, 600));
                if (due && _pipe.Connected) // not connected: keeps collecting, sent later
                {
                    lastSend = now;
                    foreach (var part in _tracker.Take().Chunk(MaxPerMessage))
                        if (!await _pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.OpenItems, OpenItems = [.. part] }))
                            _tracker.GiveBack(part);
                }
                lastError = null;
            }
            catch (Exception e) when (e is not OperationCanceledException) // this loop must never end
            {
                if (e.Message != lastError) TrayLog.Info($"Open windows not listed: {e.Message}");
                lastError = e.Message;
            }
            try { await Task.Delay(TimeSpan.FromSeconds(Math.Clamp(t.OpenItemsSampleSec, 1, 60)), ct); }
            catch (OperationCanceledException) { return; }
        }
    }

    private List<SeenItem> Windows()
    {
        var windows = Native.AppWindows();
        var pids = windows.Select(w => w.Pid).ToHashSet();
        foreach (var gone in _names.Keys.Where(p => !pids.Contains(p)).ToList()) _names.Remove(gone); // Windows uses ids again
        return windows.Select(w => new SeenItem("window", $"{w.Pid}:{w.Handle:x}", Name(w.Pid), w.Title)).ToList();
    }

    private string Name(uint pid)
    {
        if (_names.TryGetValue(pid, out var name)) return name;
        try
        {
            using var p = Process.GetProcessById((int)pid);
            name = p.ProcessName.ToLowerInvariant() + ".exe";
        }
        catch (Exception e) when (e is ArgumentException or InvalidOperationException) { return "unknown"; }
        return _names[pid] = name;
    }

    public void Dispose()
    {
        _cts.Cancel();
        _cts.Dispose();
    }
}
