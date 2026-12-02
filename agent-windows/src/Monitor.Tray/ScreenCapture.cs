using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using Monitor.Core;
using Monitor.Core.Ipc;
using Monitor.Core.Tracking;

namespace Monitor.Tray;

/// <summary>
/// Captures all monitors every tracking.screenshot_interval_min (± jitter) while tracking: as one image, or with
/// tracking.screenshot_per_monitor each as its own.
/// Sent as JPEG; the server re-encodes to WebP, makes the thumbnail and encrypts it.
/// </summary>
internal sealed class ScreenCapture : IDisposable
{
    private readonly PipeClient _pipe;
    private readonly Func<(bool Tracking, AgentConfig Config)> _status;
    private readonly CancellationTokenSource _cts = new();

    public ScreenCapture(PipeClient pipe, Func<(bool, AgentConfig)> status)
    {
        _pipe = pipe;
        _status = status;
        _ = Task.Run(() => LoopAsync(_cts.Token));
    }

    private async Task LoopAsync(CancellationToken ct)
    {
        var schedule = new ShotSchedule();
        string? lastError = null;
        while (!ct.IsCancellationRequested)
        {
            try { await Task.Delay(TimeSpan.FromSeconds(5), ct); }
            catch (OperationCanceledException) { return; }
            try
            {
                var (tracking, cfg) = _status();
                var t = cfg.Tracking;
                var interval = TimeSpan.FromMinutes(Math.Max(1, t.ScreenshotIntervalMin));
                var jitter = TimeSpan.FromSeconds(Math.Clamp(t.ScreenshotJitterSec, 0, interval.TotalSeconds / 2));
                if (!schedule.Due(DateTime.UtcNow, tracking && t.Enabled && t.ScreenshotEnabled && _pipe.Connected, interval, jitter))
                    continue;
                schedule.Failed(DateTime.UtcNow); // until it worked
                var count = Screen.AllScreens.Length; // with the pictures: monitors can be unplugged while they are sent
                var shots = t.ScreenshotPerMonitor
                    ? CaptureEach(t.ScreenshotMaxWidth, t.ScreenshotQuality)
                    : [(null, Capture(SystemInformation.VirtualScreen, t.ScreenshotMaxWidth, t.ScreenshotQuality))];
                var takenAt = DateTimeOffset.UtcNow; // the same for all: one moment
                var sent = false;
                foreach (var (monitor, jpeg) in shots)
                    sent |= await _pipe.TrySendAsync(new PipeMessage
                    {
                        Type = PipeTypes.Screenshot,
                        TakenAt = takenAt,
                        MonitorCount = Math.Max(count, monitor ?? 1),
                        Monitor = monitor,
                        ImageBase64 = Convert.ToBase64String(jpeg),
                    });
                if (!sent) continue; // nothing arrived: tried again soon; a part did: not twice
                schedule.Taken(DateTime.UtcNow, interval, jitter);
                lastError = null;
            }
            catch (Exception e) // any error: this loop must never end (e.g. workstation locked / secure desktop)
            {
                if (e.Message != lastError) TrayLog.Info($"Screenshot skipped, trying again: {e.Message}");
                lastError = e.Message;
            }
        }
    }

    /// <summary>The main monitor first, then from left to right. One that can't be read does not cost the others.</summary>
    internal static List<(int? Monitor, byte[] Jpeg)> CaptureEach(int maxWidth, int quality)
    {
        var list = new List<(int?, byte[])>();
        Exception? error = null;
        var screens = Screen.AllScreens.OrderByDescending(s => s.Primary).ThenBy(s => s.Bounds.Left).ThenBy(s => s.Bounds.Top).Take(16);
        var n = 0;
        foreach (var s in screens)
        {
            n++;
            try
            {
                list.Add((n, Capture(s.Bounds, maxWidth, quality)));
                MonitorErrors.Remove(n);
            }
            catch (Exception e) // any error, also GDI+ calling it "out of memory": never at the cost of the other monitors
            {
                error = e;
                if (MonitorErrors.GetValueOrDefault(n) != e.Message) TrayLog.Info($"Monitor {n} not captured: {e.Message}"); // once
                MonitorErrors[n] = e.Message;
            }
        }
        if (list.Count == 0) throw error ?? new InvalidOperationException("no monitor");
        return list;
    }

    private static readonly Dictionary<int, string> MonitorErrors = [];

    internal static byte[] Capture(Rectangle bounds, int maxWidth, int quality)
    {
        using var full = new Bitmap(bounds.Width, bounds.Height, PixelFormat.Format24bppRgb);
        using (var g = Graphics.FromImage(full))
            g.CopyFromScreen(bounds.Left, bounds.Top, 0, 0, bounds.Size, CopyPixelOperation.SourceCopy);

        Bitmap output = full;
        if (full.Width > maxWidth)
        {
            var h = Math.Max(1, (int)((long)full.Height * maxWidth / full.Width));
            output = new Bitmap(maxWidth, h, PixelFormat.Format24bppRgb);
            using var g = Graphics.FromImage(output);
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.DrawImage(full, 0, 0, maxWidth, h);
        }
        try
        {
            var codec = ImageCodecInfo.GetImageEncoders().First(c => c.FormatID == ImageFormat.Jpeg.Guid);
            using var ps = new EncoderParameters(1);
            ps.Param[0] = new EncoderParameter(Encoder.Quality, (long)Math.Clamp(quality, 1, 100));
            using var ms = new MemoryStream();
            output.Save(ms, codec, ps);
            return ms.ToArray();
        }
        finally
        {
            if (!ReferenceEquals(output, full)) output.Dispose();
        }
    }

    public void Dispose()
    {
        _cts.Cancel();
        _cts.Dispose();
    }
}
