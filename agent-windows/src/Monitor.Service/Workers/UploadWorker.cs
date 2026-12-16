using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service.Workers;

/// <summary>
/// Sends the offline queue: lock reports first (they decide the lock screen), then screenshots, then activity
/// batches every tracking.activity_batch_sec. A server error in one queue does not hold up the others; a network
/// error (no answer at all) stops the round and it is retried later. Data stays queued.
/// </summary>
public sealed class UploadWorker(
    AgentRuntime runtime, LocalStore store, Signals signals, ILogger<UploadWorker> log) : BackgroundService
{
    private const int EventsPerBatch = 1000;
    private const int OpenItemsPerBatch = 500; // at 2000 characters a title this stays below the server's 6 MB
    /// <summary>Lock reports are never dropped (that would skip the lock), but one the server keeps failing is logged.</summary>
    internal const int LockReportWarnAttempts = 20;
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
            wait = TimeSpan.FromSeconds(10);
            foreach (var (name, send) in new (string, Func<CancellationToken, Task>)[]
                     {
                         ("lock reports", SendLockReportsAsync), ("screenshots", SendShotsAsync),
                         ("activity", SendEventsAsync), ("open items", SendOpenItemsAsync),
                     })
            {
                Exception? error = null;
                try { await send(ct); }
                catch (OperationCanceledException) when (ct.IsCancellationRequested) { return; }
                catch (Exception e) { error = e; }
                if (error is null) continue;

                var outcome = Classify(error);
                if (outcome == QueueOutcome.Revoked) runtime.SetRevoked(true);
                else if (outcome == QueueOutcome.StopRound) log.LogDebug("Upload paused: {Message}", error.Message);
                else if (error is ApiException) log.LogInformation("Upload of {Queue} failed, retrying later: {Message}", name, error.Message);
                else log.LogWarning(error, "Upload error ({Queue})", name);
                wait = TimeSpan.FromSeconds(30);
                if (outcome != QueueOutcome.NextQueue) break;
            }
        }
    }

    internal enum QueueOutcome { NextQueue, StopRound, Revoked }

    /// <summary>What a failed queue means for the others: only "no answer from the server" or a rejected device
    /// token stops the round. A server error (5xx, 429) or a local error belongs to that queue alone.</summary>
    internal static QueueOutcome Classify(Exception e) => e switch
    {
        ApiException { IsUnauthorized: true } => QueueOutcome.Revoked,
        ApiException { Status: null } => QueueOutcome.StopRound,
        _ => QueueOutcome.NextQueue,
    };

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
            catch (ApiException e) when (e.Status is not null && e.IsRetryable)
            {
                // Kept and sent again next round, however often it fails: dropping it would skip the lock.
                var attempts = store.AddLockReportAttempt(r.Id);
                if (attempts % LockReportWarnAttempts == 0)
                    log.LogWarning("Lock report {Closed:o}..{Reopened:o} failed {Attempts} times, still retrying: {Message}",
                        r.ClosedAt, r.ReopenedAt, attempts, e.Message);
                throw;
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
