using System.Diagnostics;
using System.Globalization;
using Monitor.Core.Ipc;

namespace Monitor.Tray;

/// <summary>
/// Full-screen lock window. One per monitor; only the primary one has the controls.
/// The window cannot be closed by the user; it is removed only when the service says the lock is gone
/// (admin approval, or punch-out when configured).
/// </summary>
internal sealed class LockForm : Form
{
    private static readonly Color Back = Color.FromArgb(17, 24, 39);
    private static readonly Color Text1 = Color.FromArgb(243, 244, 246);
    private static readonly Color Text2 = Color.FromArgb(156, 163, 175);
    private static readonly Color Danger = Color.FromArgb(248, 113, 113);
    private static readonly Color Accent = Color.FromArgb(37, 99, 235);

    private readonly bool _primary;
    private readonly Action<string, string?>? _onRequest;
    private readonly Action? _onWifi;
    private bool _allowClose;

    private readonly Label _message = new();
    private readonly Label _status = new();
    private readonly Label _comment = new();
    private readonly Label _error = new();
    private readonly Label _network = new();
    private readonly ComboBox _reason = new();
    private readonly TextBox _details = new();
    private readonly Button _send = new();
    private readonly Panel _requestPanel = new();
    private readonly FlowLayoutPanel _content = new();
    private List<string> _reasonCodes = [];

    public LockForm(Screen screen, bool primary, Action<string, string?>? onRequest, Action? onWifi)
    {
        _primary = primary;
        _onRequest = onRequest;
        _onWifi = onWifi;
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        Bounds = screen.Bounds;
        TopMost = true;
        ShowInTaskbar = false;
        BackColor = Back;
        ForeColor = Text1;
        KeyPreview = true;
        Text = "Laptop locked";
        Font = new Font("Segoe UI", 11f);
        if (primary) BuildControls();
        Resize += (_, _) => CenterContent();
    }

    private void BuildControls()
    {
        _content.FlowDirection = FlowDirection.TopDown;
        _content.WrapContents = false;
        _content.AutoSize = true;
        _content.AutoSizeMode = AutoSizeMode.GrowAndShrink;
        _content.BackColor = Back;
        const int width = 620;

        var title = new Label { Text = "This laptop is locked", Font = new Font("Segoe UI Semibold", 26f), AutoSize = true, ForeColor = Text1, Margin = new Padding(0, 0, 0, 12) };
        Setup(_message, Text1, 13f, width);
        Setup(_status, Text2, 11.5f, width);
        Setup(_comment, Text1, 11.5f, width);
        Setup(_error, Danger, 11f, width);
        Setup(_network, Text2, 10f, width);

        _requestPanel.Width = width;
        _requestPanel.Height = 230;
        _requestPanel.BackColor = Back;
        var reasonLabel = new Label { Text = "Reason", AutoSize = true, ForeColor = Text2, Location = new Point(0, 0) };
        _reason.DropDownStyle = ComboBoxStyle.DropDownList;
        _reason.Location = new Point(0, 26);
        _reason.Width = width;
        var detailsLabel = new Label { Text = "Details (required for \"Other\")", AutoSize = true, ForeColor = Text2, Location = new Point(0, 66) };
        _details.Multiline = true;
        _details.MaxLength = 1000;
        _details.Location = new Point(0, 92);
        _details.Size = new Size(width, 80);
        _send.Text = "Send unlock request";
        _send.Location = new Point(0, 184);
        _send.Size = new Size(240, 40);
        _send.FlatStyle = FlatStyle.Flat;
        _send.BackColor = Accent;
        _send.ForeColor = Color.White;
        _send.FlatAppearance.BorderSize = 0;
        _send.Click += (_, _) => Submit();
        _requestPanel.Controls.AddRange([reasonLabel, _reason, detailsLabel, _details, _send]);

        var wifi = new Button
        {
            Text = "Wi-Fi / network settings", Size = new Size(240, 36), FlatStyle = FlatStyle.Flat,
            ForeColor = Text1, BackColor = Color.FromArgb(55, 65, 81), Margin = new Padding(0, 16, 0, 0),
        };
        wifi.FlatAppearance.BorderSize = 0;
        wifi.Click += (_, _) => OpenWifi();

        _content.Controls.AddRange([title, _message, _status, _comment, _requestPanel, _error, wifi, _network]);
        Controls.Add(_content);
        CenterContent();
    }

    private static void Setup(Label l, Color color, float size, int width)
    {
        l.AutoSize = true;
        l.MaximumSize = new Size(width, 0);
        l.ForeColor = color;
        l.Font = new Font("Segoe UI", size);
        l.Margin = new Padding(0, 0, 0, 10);
    }

    private void CenterContent()
    {
        if (!_primary) return;
        _content.PerformLayout();
        _content.Location = new Point(Math.Max(0, (ClientSize.Width - _content.Width) / 2),
                                      Math.Max(0, (ClientSize.Height - _content.Height) / 2));
    }

    public void Apply(LockScreenInfo info)
    {
        if (!_primary) return;
        _message.Text = info.Message;
        _status.Text = info.Phase switch
        {
            LockPhases.Checking => "Checking with the server… If you are offline, connect to Wi-Fi.",
            LockPhases.Pending => "Request sent. Waiting for admin approval…",
            LockPhases.Rejected => "Your request was rejected. You can send a new request.",
            _ => "Choose a reason and send an unlock request. An admin must approve it.",
        };
        _comment.Text = info.Phase == LockPhases.Rejected && !string.IsNullOrWhiteSpace(info.Comment) ? $"Admin comment: {info.Comment}" : "";
        _comment.Visible = _comment.Text.Length > 0;
        _requestPanel.Visible = info.Phase is LockPhases.ChooseReason or LockPhases.Rejected;
        _error.Text = info.Error ?? "";
        _error.Visible = _error.Text.Length > 0;
        _network.Text = info.Online ? "Connected to the server" : "Not connected to the server";
        _send.Enabled = true;

        if (!_reasonCodes.SequenceEqual(info.Reasons))
        {
            _reasonCodes = [.. info.Reasons];
            _reason.Items.Clear();
            foreach (var r in _reasonCodes) _reason.Items.Add(Pretty(r));
            if (_reason.Items.Count > 0) _reason.SelectedIndex = 0;
        }
        CenterContent();
    }

    private void Submit()
    {
        if (_reason.SelectedIndex < 0) return;
        var code = _reasonCodes[_reason.SelectedIndex];
        var text = _details.Text.Trim();
        if (code == "other" && text.Length == 0)
        {
            _error.Text = "Please describe the reason.";
            _error.Visible = true;
            return;
        }
        _send.Enabled = false;
        _error.Visible = false;
        _onRequest?.Invoke(code, text.Length > 0 ? text : null);
    }

    private void OpenWifi()
    {
        _onWifi?.Invoke();
        try { Process.Start(new ProcessStartInfo("ms-availablenetworks:") { UseShellExecute = true }); }
        catch (Exception e) when (e is System.ComponentModel.Win32Exception or InvalidOperationException)
        {
            try { Process.Start(new ProcessStartInfo("ms-settings:network-wifi") { UseShellExecute = true }); }
            catch (Exception e2) when (e2 is System.ComponentModel.Win32Exception or InvalidOperationException) { }
        }
    }

    private static string Pretty(string code)
    {
        var s = code.Replace('_', ' ');
        return s.Length == 0 ? s : char.ToUpper(s[0], CultureInfo.InvariantCulture) + s[1..];
    }

    public void CloseForGood()
    {
        _allowClose = true;
        Close();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_allowClose && e.CloseReason != CloseReason.WindowsShutDown)
        {
            e.Cancel = true;
            return;
        }
        base.OnFormClosing(e);
    }

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW: not in Alt+Tab
            return cp;
        }
    }
}
