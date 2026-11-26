using Microsoft.Win32;
using Monitor.Core.Ipc;

namespace Monitor.Tray;

/// <summary>Shows/updates/removes the lock windows on every monitor and keeps them on top. UI thread only.</summary>
internal sealed class LockScreenManager : IDisposable
{
    private readonly Action<string, string?> _onRequest;
    private readonly List<LockForm> _forms = [];
    private readonly System.Windows.Forms.Timer _enforce = new() { Interval = 700 };
    private KeyboardBlocker? _keyboard;
    private LockScreenInfo? _info;
    private DateTime _pauseFocusUntil = DateTime.MinValue;

    public LockScreenManager(Action<string, string?> onRequest)
    {
        _onRequest = onRequest;
        _enforce.Tick += (_, _) => Enforce();
        SystemEvents.DisplaySettingsChanged += OnDisplayChanged;
    }

    public bool Showing => _forms.Count > 0;

    public void Update(LockScreenInfo? info)
    {
        _info = info;
        if (info is null)
        {
            Hide();
            return;
        }
        if (_forms.Count == 0) Show();
        foreach (var f in _forms) f.Apply(info);
    }

    private void Show()
    {
        foreach (var screen in Screen.AllScreens)
        {
            var f = new LockForm(screen, screen.Primary, _onRequest, () => _pauseFocusUntil = DateTime.UtcNow.AddSeconds(45));
            _forms.Add(f);
            f.Show();
        }
        _keyboard ??= new KeyboardBlocker();
        _enforce.Start();
        TrayLog.Info("Lock screen shown");
    }

    private void Hide()
    {
        if (_forms.Count == 0) return;
        _enforce.Stop();
        _keyboard?.Dispose();
        _keyboard = null;
        foreach (var f in _forms) f.CloseForGood();
        _forms.Clear();
        TrayLog.Info("Lock screen removed");
    }

    private void Enforce()
    {
        foreach (var f in _forms)
        {
            if (!f.Visible) f.Show();
            if (f.WindowState != FormWindowState.Normal) f.WindowState = FormWindowState.Normal;
            f.TopMost = true;
        }
        // Keep focus on the lock screen, except for a short pause while the Wi-Fi panel is open.
        if (DateTime.UtcNow > _pauseFocusUntil && _forms.FirstOrDefault(f => f.Bounds.Contains(Screen.PrimaryScreen!.Bounds.Location)) is { } primary
            && Form.ActiveForm is null)
        {
            primary.Activate();
            Native.SetForegroundWindow(primary.Handle);
        }
    }

    private void OnDisplayChanged(object? sender, EventArgs e)
    {
        if (_info is null || _forms.Count == 0) return;
        Hide();
        Update(_info);
    }

    public void Dispose()
    {
        SystemEvents.DisplaySettingsChanged -= OnDisplayChanged;
        Hide();
        _enforce.Dispose();
    }
}
