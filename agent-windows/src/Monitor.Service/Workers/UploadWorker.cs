using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service.Workers;

/// <summary>
/// Sends the offline queue: lock reports first (they decide the lock screen), then screenshots, then activity
/// batches every tracking.activity_batch_sec. Stops at the first network error and retries later; data stays queued.
/// </summary>
public sealed class UploadWorker(
    AgentRuntime runtime, LocalStore store, Signals signals, ILogger<UploadWorker> log) : BackgroundService
{
    private const int EventsPerBatch = 1000;
    private const int OpenItemsPerBatch = 500; // at 2000 characters a title this stays below the server's 6 MB
    private DateTime _lastEvents = DateTime.MinValue;
    private DateTime _lastOpenItems = DateTime.MinValue;

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        var wait = TimeSpan.FromSeconds(10);
        while (!ct.IsCancellationRequested)
        {
            try { await signals.Upload.WaitAsync(wait, ct); }
            catch (OperationCanceledException) { return; }
            if (!runtime.Enrolled || runtime.Revoked) continue;
            try
            {
                await SendLockReportsAsync(ct);
                await SendShotsAsync(ct);
                await SendEventsAsync(ct);
                await SendOpenItemsAsync(ct);
                wait = TimeSpan.FromSeconds(10);
            }
            catch (ApiException e) when (e.IsRetryable)
            {
                log.LogDebug("Upload paused: {Message}", e.Message);
                wait = TimeSpan.FromSeconds(30);
            }
            catch (ApiException e) when (e.IsUnauthorized)
            {
                runtime.SetRevoked(true);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                return;
            }
            catch (Exception e)
            {
                log.LogWarning(e, "Upload error");
                wait = TimeSpan.FromSeconds(30);
            }
        }
    }

    private async Task SendLockReportsAsync(CancellationToken ct)
    {
        while (store.PeekLockReport() is { } r)
        {
            try
            {
                var decision = await runtime.Api!.PostLockEventAsync(r.ClosedAt, r.ReopenedAt, r.Kind, ct);
                store.DeleteLockReport(r.Id);
                runtime.ApplyLockDecision(decision);
            }
            catch (ApiException e) when (!e.IsRetryable && !e.IsUnauthorized)
            {
                log.LogWarning("Lock report {Closed:o}..{Reopened:o} rejected: {Message}", r.ClosedAt, r.ReopenedAt, e.Message);
                store.DeleteLockReport(r.Id);
                if (store.LockReportCount() == 0) runtime.CancelLocalCheck();
            }
        }
    }

    private async Task SendShotsAsync(CancellationToken ct)
    {
        for (var i = 0; i < 20 && store.PeekShot() is { } shot; i++)
        {
            byte[] data;
            try { data = await File.ReadAllBytesAsync(shot.Path, ct); }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException)
            {
                store.DeleteShot(shot);
                continue;
            }
            try
            {
                var res = await runtime.Api!.PostScreenshotAsync(shot.TakenAt, shot.MonitorCount, shot.Monitor, data, ct);
                if (!res.Stored) log.LogInformation("Screenshot not stored by server: {Reason}", res.Reason);
            }
            catch (ApiException e) when (!e.IsRetryable && !e.IsUnauthorized)
            {
                log.LogWarning("Screenshot rejected: {Message}", e.Message);
            }
            store.DeleteShot(shot);
        }
    }

    private async Task SendOpenItemsAsync(CancellationToken ct)
    {
        var every = TimeSpan.FromSeconds(Math.Clamp(runtime.Config.Tracking.OpenItemsSec, 15, 600));
        if (DateTime.UtcNow - _lastOpenItems < every && DateTime.UtcNow >= _lastOpenItems) return;
        _lastOpenItems = DateTime.UtcNow;
        while (store.PeekOpenItems(OpenItemsPerBatch) is { Count: > 0 } batch)
        {
            try
            {
                await runtime.Api!.PostOpenItemsAsync(batch.ConvertAll(b => b.Item), ct);
            }
            catch (ApiException e) when (!e.IsRetryable && !e.IsUnauthorized)
            {
                log.LogWarning("Open items rejected and dropped: {Message}", e.Message); // also an older server (404)
            }
            store.DeleteOpenItems(batch.Select(b => b.Id));
            if (batch.Count < OpenItemsPerBatch) break;
        }
    }

    private async Task SendEventsAsync(CancellationToken ct)
    {
        var batchEvery = TimeSpan.FromSeconds(Math.Clamp(runtime.Config.Tracking.ActivityBatchSec, 10, 3600));
        if (DateTime.UtcNow - _lastEvents < batchEvery) return;
        var sent = false;
        while (true)
        {
            var (maxId, events) = store.PeekEvents(EventsPerBatch);
            if (maxId == 0) break;
            sent = true;
            try
            {
                if (events.Count > 0) await runtime.Api!.PostEventsAsync(events, ct);
            }
            catch (ApiException e) when (!e.IsRetryable && !e.IsUnauthorized)
            {
                log.LogWarning("Activity batch rejected and dropped: {Message}", e.Message);
            }
            store.DeleteEventsUpTo(maxId);
            if (events.Count < EventsPerBatch) break;
        }
        if (sent) _lastEvents = DateTime.UtcNow; // nothing queued: the next event goes out right away

    }
}
