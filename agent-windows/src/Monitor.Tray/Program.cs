namespace Monitor.Tray;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        // One tray per user session.
        using var single = new Mutex(true, @"Local\MonitorAgent.Tray", out var first);
        if (!first) return;

        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2); // physical pixels for screenshots
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.ThreadException += (_, e) => TrayLog.Error(e.Exception, "UI thread error");
        AppDomain.CurrentDomain.UnhandledException += (_, e) => { if (e.ExceptionObject is Exception ex) TrayLog.Error(ex, "Unhandled error"); };
        Application.Run(new TrayContext());
    }
}
