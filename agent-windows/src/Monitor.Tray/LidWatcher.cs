using System.Runtime.InteropServices;

namespace Monitor.Tray;

/// <summary>Hidden window that receives lid open/close notifications (GUID_LIDSWITCH_STATE_CHANGE).</summary>
internal sealed class LidWatcher : NativeWindow, IDisposable
{
    private readonly Action<bool> _onChange;
    private IntPtr _registration;
    private bool? _lastOpen;

    public LidWatcher(Action<bool> onChange)
    {
        _onChange = onChange;
        CreateHandle(new CreateParams { Caption = "MonitorAgentLid" });
        var guid = Native.GUID_LIDSWITCH_STATE_CHANGE;
        _registration = Native.RegisterPowerSettingNotification(Handle, ref guid, 0 /* DEVICE_NOTIFY_WINDOW_HANDLE */);
        if (_registration == IntPtr.Zero) TrayLog.Info("Lid notifications not available on this device");
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == Native.WM_POWERBROADCAST && (int)m.WParam == Native.PBT_POWERSETTINGCHANGE && m.LParam != IntPtr.Zero)
        {
            var s = Marshal.PtrToStructure<Native.POWERBROADCAST_SETTING>(m.LParam);
            if (s.PowerSetting == Native.GUID_LIDSWITCH_STATE_CHANGE)
            {
                var open = s.Data != 0;
                // Windows sends the current state right after registering; only report real changes.
                if (_lastOpen is not null && _lastOpen != open) _onChange(open);
                _lastOpen = open;
            }
        }
        base.WndProc(ref m);
    }

    public void Dispose()
    {
        if (_registration != IntPtr.Zero)
        {
            Native.UnregisterPowerSettingNotification(_registration);
            _registration = IntPtr.Zero;
        }
        DestroyHandle();
    }
}
