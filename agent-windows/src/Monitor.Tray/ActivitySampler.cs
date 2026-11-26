using Process = System.Diagnostics.Process;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Tracking;

namespace Monitor.Tray;

/// <summary>
/// Samples the foreground window and idle time every tracking.activity_sample_sec and sends merged spans to the
/// service about every 30 s. Records only app name, window title and idle flag (no keystrokes).
/// </summary>
internal sealed class ActivitySampler : IDisposable
{
    private static readonly TimeSpan SendEvery = TimeSpan.FromSeconds(30);
    private const int MaxBuffered = 5000;

    private readonly PipeClient _pipe;
    private readonly Func<(bool Tracking, AgentConfig Config)> _status;
    private readonly SpanMerger _merger = new();
    private readonly List<ActivityEvent> _buffer = [];
    private readonly Dictionary<uint, string> _processNames = [];
    private readonly System.Threading.Timer _timer;
    private readonly Lock _gate = new();
    private DateTime _lastSend = DateTime.UtcNow;
    private int _sampleSec;

    public ActivitySampler(PipeClient pipe, Func<(bool, AgentConfig)> status)
    {
        _pipe = pipe;
        _status = status;
        _sampleSec = 10;
        _timer = new System.Threading.Timer(_ => Tick(), null, TimeSpan.FromSeconds(2), TimeSpan.FromSeconds(_sampleSec));
    }

    private void Tick()
    {
        var (tracking, cfg) = _status();
        var flush = false;
        lock (_gate)
        {
            var now = DateTimeOffset.UtcNow;
            if (!tracking)
            {
                if (_merger.Stop() is { } last) Add(last);
            }
            else
            {
                var (app, title) = Foreground();
                var idle = Native.IdleTime() >= TimeSpan.FromMinutes(cfg.Tracking.IdleThresholdMin);
                if (_merger.Sample(now, app, title, idle, TimeSpan.FromSeconds(_sampleSec)) is { } closed) Add(closed);
            }
            if (DateTime.UtcNow - _lastSend >= SendEvery || !tracking)
            {
                if (_merger.Cut() is { } part) Add(part);
                flush = true;
            }
        }
        if (flush) _ = FlushAsync();
        var wanted = Math.Clamp(cfg.Tracking.ActivitySampleSec, 1, 300);
        if (wanted != _sampleSec)
        {
            _sampleSec = wanted;
            _timer.Change(TimeSpan.FromSeconds(wanted), TimeSpan.FromSeconds(wanted));
        }
    }

    private void Add(ActivityEvent e)
    {
        _buffer.Add(e);
        if (_buffer.Count > MaxBuffered) _buffer.RemoveRange(0, _buffer.Count - MaxBuffered);
    }

    private async Task FlushAsync()
    {
        List<ActivityEvent> batch;
        lock (_gate)
        {
            if (_buffer.Count == 0) { _lastSend = DateTime.UtcNow; return; }
            batch = [.. _buffer];
            _buffer.Clear();
            _lastSend = DateTime.UtcNow;
        }
        if (!await _pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.Events, Events = batch }))
        {
            lock (_gate) _buffer.InsertRange(0, batch); // service unavailable: keep and retry
        }
    }

    private (string App, string Title) Foreground()
    {
        var hwnd = Native.GetForegroundWindow();
        if (hwnd == IntPtr.Zero) return ("(none)", "");
        Native.GetWindowThreadProcessId(hwnd, out var pid);
        if (!_processNames.TryGetValue(pid, out var name))
        {
            try
            {
                using var p = Process.GetProcessById((int)pid);
                name = p.ProcessName + ".exe";
            }
            catch (ArgumentException) { name = "unknown"; }
            catch (InvalidOperationException) { name = "unknown"; }
            if (_processNames.Count > 500) _processNames.Clear();
            _processNames[pid] = name;
        }
        return (name, Native.WindowTitle(hwnd));
    }

    public void Dispose() => _timer.Dispose();
}
