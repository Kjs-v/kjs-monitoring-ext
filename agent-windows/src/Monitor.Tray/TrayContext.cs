using Monitor.Core;
using Monitor.Core.Ipc;

namespace Monitor.Tray;

/// <summary>Tray application: icon, pipe to the service, samplers, lid watcher and lock screen.</summary>
internal sealed class TrayContext : ApplicationContext
{
    private readonly Control _ui = new();
    private readonly NotifyIcon _icon = new();
    private readonly ToolStripMenuItem _statusItem = new("Starting…") { Enabled = false };
    private readonly PipeClient _pipe = new("tray");
    private readonly ActivitySampler _sampler;
    private readonly ScreenCapture _capture;
    private readonly OpenAppsSampler _openApps;
    private readonly LockScreenManager _lock;
    private readonly LidWatcher _lid;
    private readonly IdleWatcher _idle;
    private readonly Dictionary<string, Icon> _icons = [];
    private readonly Lock _gate = new();

    private bool _tracking;
    private bool _idleLock;
    private AgentConfig _config = new();
    private string _state = DeviceStates.OffDuty;
    private PipeMessage? _pendingLid;

    public TrayContext()
    {
        _ui.CreateControl(); // gives a UI-thread handle for BeginInvoke
        _icon.ContextMenuStrip = new ContextMenuStrip();
        _icon.ContextMenuStrip.Items.Add(_statusItem);
        _icon.ContextMenuStrip.Items.Add(new ToolStripMenuItem($"Monitor agent {AgentInfo.Version}") { Enabled = false });
        _icon.Visible = true;
        SetIcon("connecting", "Monitor agent – connecting…");

        _lock = new LockScreenManager((code, text) =>
            _ = _pipe.TrySendAsync(new PipeMessage { Type = PipeTypes.UnlockRequest, ReasonCode = code, ReasonText = text }));
        _lid = new LidWatcher(open => OnLid(open));
        _sampler = new ActivitySampler(_pipe, Status);
        _capture = new ScreenCapture(_pipe, Status);
        _openApps = new OpenAppsSampler(_pipe, Status);
        _idle = new IdleWatcher(_pipe, IdleStatus);

        _pipe.MessageReceived += msg => { if (msg.Type == PipeTypes.Status) _ui.BeginInvoke(() => ApplyStatus(msg)); };
        _pipe.ConnectionChanged += connected => _ui.BeginInvoke(() => OnConnection(connected));
        _pipe.ConnectFailed += reason => TrayLog.Info($"Service not reachable: {reason}");
        _pipe.Start();
        TrayLog.Info($"Tray started (session {System.Diagnostics.Process.GetCurrentProcess().SessionId})");
    }

    private (bool, AgentConfig) Status()
    {
        lock (_gate) return (_tracking, _config);
    }

    private (bool, AgentConfig) IdleStatus()
    {
        lock (_gate) return (_idleLock, _config);
    }

    private void ApplyStatus(PipeMessage m)
    {
        lock (_gate)
        {
            _tracking = m.Tracking == true;
            _idleLock = m.IdleLock == true;
            if (m.Config is not null) _config = m.Config;
            _state = m.State ?? DeviceStates.OffDuty;
        }
        _lock.Update(m.LockScreen);
        var (key, text) = m.LockScreen is not null ? ("locked", "Locked – waiting for approval")
            : _state switch
            {
                DeviceStates.Working => ("working", "Monitoring (working time)"),
                DeviceStates.Break => ("break", "On break – not monitoring"),
                DeviceStates.Meeting => ("meeting", "In a meeting – not monitoring"),
                _ => ("off", "Off duty – not monitoring"),
            };
        SetIcon(key, text);
    }

    private void OnConnection(bool connected)
    {
        TrayLog.Info(connected ? "Connected to the service" : "Connection to the service lost");
        if (!connected)
        {
            // Service restarting: stop collecting, but keep any lock screen up and keep counting idle time.
            lock (_gate) _tracking = false;
            SetIcon(_lock.Showing ? "locked" : "connecting", "Monitor agent – service not reachable");
            return;
        }
        if (_pendingLid is { } lid)
        {
            _pendingLid = null;
            _ = _pipe.TrySendAsync(lid);
        }
    }

    private void OnLid(bool open)
    {
        var msg = new PipeMessage { Type = PipeTypes.Lid, LidOpen = open, At = DateTimeOffset.UtcNow };
        TrayLog.Info(open ? "Lid opened" : "Lid closed");
        _ = SendLidAsync(msg);
    }

    private async Task SendLidAsync(PipeMessage msg)
    {
        if (!await _pipe.TrySendAsync(msg)) _ui.BeginInvoke(() => _pendingLid = msg);
    }

    private void SetIcon(string key, string text)
    {
        if (!_icons.TryGetValue(key, out var icon))
        {
            var color = key switch
            {
                "working" => Color.FromArgb(22, 163, 74),
                "break" => Color.FromArgb(234, 179, 8),
                "meeting" => Color.FromArgb(37, 99, 235),
                "locked" => Color.FromArgb(220, 38, 38),
                _ => Color.FromArgb(156, 163, 175),
            };
            using var bmp = new Bitmap(32, 32);
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                using var b = new SolidBrush(color);
                g.FillEllipse(b, 3, 3, 26, 26);
            }
            icon = Icon.FromHandle(bmp.GetHicon());
            _icons[key] = icon;
        }
        _icon.Icon = icon;
        _icon.Text = text.Length > 60 ? text[..60] : text;
        _statusItem.Text = text;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _icon.Visible = false;
            _icon.Dispose();
            _sampler.Dispose();
            _capture.Dispose();
            _openApps.Dispose();
            _idle.Dispose();
            _lock.Dispose();
            _lid.Dispose();
            _pipe.Dispose();
            _ui.Dispose();
        }
        base.Dispose(disposing);
    }
}
