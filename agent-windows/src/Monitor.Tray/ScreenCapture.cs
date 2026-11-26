using System.ComponentModel;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using Monitor.Core;
using Monitor.Core.Ipc;

namespace Monitor.Tray;

/// <summary>
/// Captures all monitors as one image every tracking.screenshot_interval_min (± jitter) while tracking.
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
        // First shot at a random point of the first interval so 200 laptops do not all upload at punch-in.
        var (_, cfg0) = _status();
        var next = DateTime.UtcNow + TimeSpan.FromSeconds(Random.Shared.Next(60, Math.Max(61, cfg0.Tracking.ScreenshotIntervalMin * 60)));
        while (!ct.IsCancellationRequested)
        {
            try { await Task.Delay(TimeSpan.FromSeconds(5), ct); }
            catch (OperationCanceledException) { return; }
            var (tracking, cfg) = _status();
            var t = cfg.Tracking;
            var interval = TimeSpan.FromMinutes(Math.Max(1, t.ScreenshotIntervalMin));
            // A shorter interval from a config change takes effect immediately.
            if (next - DateTime.UtcNow > interval + TimeSpan.FromSeconds(t.ScreenshotJitterSec))
                next = DateTime.UtcNow + interval;
            if (DateTime.UtcNow < next) continue;
            var jitter = t.ScreenshotJitterSec > 0 ? Random.Shared.Next(-t.ScreenshotJitterSec, t.ScreenshotJitterSec + 1) : 0;
            next = DateTime.UtcNow + interval + TimeSpan.FromSeconds(jitter);
            if (!tracking || !t.Enabled || !t.ScreenshotEnabled || !_pipe.Connected) continue;
            try
            {
                var (jpeg, monitors) = Capture(t.ScreenshotMaxWidth, t.ScreenshotQuality);
                await _pipe.TrySendAsync(new PipeMessage
                {
                    Type = PipeTypes.Screenshot,
                    TakenAt = DateTimeOffset.UtcNow,
                    MonitorCount = monitors,
                    ImageBase64 = Convert.ToBase64String(jpeg),
                });
            }
            catch (Exception e) when (e is Win32Exception or ExternalException or ArgumentException or InvalidOperationException)
            {
                TrayLog.Info($"Screenshot skipped: {e.Message}"); // e.g. workstation locked / secure desktop
            }
        }
    }

    internal static (byte[] Jpeg, int Monitors) Capture(int maxWidth, int quality)
    {
        var bounds = SystemInformation.VirtualScreen;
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
            return (ms.ToArray(), Screen.AllScreens.Length);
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
