using System.Net.WebSockets;
using System.Text;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Storage;

namespace Monitor.Service.Workers;

/// <summary>
/// Enrollment, then a permanent WebSocket to the server (hello / state.changed / config.updated / unlock.*),
/// reconnecting with backoff. Also answers "refresh state now" requests.
/// </summary>
public sealed class ConnectionWorker(
    AgentRuntime runtime, TokenStore tokens, Signals signals, ILogger<ConnectionWorker> log) : BackgroundService
{
    private static readonly TimeSpan PingEvery = TimeSpan.FromSeconds(30);

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        var backoff = TimeSpan.FromSeconds(2);
        while (!ct.IsCancellationRequested)
        {
            try
            {
                if (!EnsureApi()) { await Task.Delay(TimeSpan.FromSeconds(60), ct); continue; }
                if (!await EnsureEnrolledAsync(ct)) { await Task.Delay(TimeSpan.FromMinutes(5), ct); continue; }

                var state = await runtime.Api!.GetStateAsync(ct);
                runtime.ApplyState(state);
                runtime.SetRevoked(false);
                signals.Upload.Set();
                await RunSocketAsync(ct);
                backoff = TimeSpan.FromSeconds(2);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                return;
            }
            catch (ApiException e) when (e.IsUnauthorized)
            {
                runtime.SetRevoked(true);
                runtime.SetOnline(true);
                await Delay(TimeSpan.FromMinutes(10), ct);
                continue;
            }
            catch (Exception e) when (e is ApiException or WebSocketException or IOException or System.Text.Json.JsonException
                                          or OperationCanceledException)
            {
                log.LogInformation("Server connection lost: {Message}", e.Message);
            }
            catch (Exception e)
            {
                log.LogError(e, "Unexpected connection error");
            }
            runtime.SetOnline(false);
            // jitter so 200 laptops do not reconnect at the same moment after a server restart
            await Delay(backoff + TimeSpan.FromMilliseconds(Random.Shared.Next(0, 3000)), ct);
            backoff = TimeSpan.FromSeconds(Math.Min(60, backoff.TotalSeconds * 2));
        }
    }

    private bool EnsureApi()
    {
        if (runtime.Api is not null) return true;
        var settings = AgentSettings.Load();
        if (!Uri.TryCreate(settings.ServerUrl, UriKind.Absolute, out var url) || url.Scheme is not ("https" or "http"))
        {
            log.LogError("No valid server_url in {File}", AgentPaths.SettingsFile);
            return false;
        }
        if (url.Scheme == "http" && !url.IsLoopback)
            log.LogWarning("server_url is not HTTPS; use HTTPS in production");
        runtime.Api = new ApiClient(url) { Token = tokens.Load() };
        return true;
    }

    private async Task<bool> EnsureEnrolledAsync(CancellationToken ct)
    {
        var api = runtime.Api!;
        var settings = AgentSettings.Load();
        var haveNewEnrollToken = !string.IsNullOrWhiteSpace(settings.EnrollToken);
        if (api.Token is not null && !(runtime.Revoked && haveNewEnrollToken)) return true;
        if (!haveNewEnrollToken)
        {
            log.LogError("Not enrolled and no enroll_token in {File}", AgentPaths.SettingsFile);
            runtime.SetRevoked(true); // no token (lost, unreadable): nobody could approve an unlock
            return false;
        }
        try
        {
            var reg = await api.RegisterAsync(settings.EnrollToken!, Environment.MachineName, ct);
            tokens.Save(reg.DeviceToken); // first: the enroll token works only once
            try { runtime.StartNewEnrollment(); }
            catch (Microsoft.Data.Sqlite.SqliteException e) { log.LogError(e, "Old queue not cleared"); }
            api.Token = reg.DeviceToken;
            settings.EnrollToken = null;
            settings.Save();
            runtime.SetRevoked(false);
            runtime.ApplyState(reg);
            log.LogInformation("Enrolled as device {DeviceId}", reg.DeviceId);
            return true;
        }
        catch (ApiException e) when (!e.IsRetryable)
        {
            log.LogError("Enrollment rejected: {Message}", e.Message);
            if (api.Token is null) runtime.SetRevoked(true);
            return false;
        }
    }

    private async Task RunSocketAsync(CancellationToken ct)
    {
        var api = runtime.Api!;
        using var ws = new ClientWebSocket();
        ws.Options.SetRequestHeader("Authorization", $"Device {api.Token}");
        ws.Options.SetRequestHeader("User-Agent", $"MonitorAgent/{AgentInfo.Version}");
        ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(20);
        using (var connectCts = CancellationTokenSource.CreateLinkedTokenSource(ct))
        {
            connectCts.CancelAfter(TimeSpan.FromSeconds(20));
            await ws.ConnectAsync(api.WebSocketUri, connectCts.Token);
        }
        log.LogInformation("WebSocket connected");
        runtime.SetOnline(true);
        runtime.SocketOpen = true;
        try
        {
            await PumpAsync(ws, ct);
        }
        finally
        {
            runtime.SocketOpen = false;
        }
    }

    private async Task PumpAsync(ClientWebSocket ws, CancellationToken ct)
    {

        using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
        var receive = ReceiveLoopAsync(ws, linked.Token);
        var side = SideLoopAsync(ws, linked.Token);
        await Task.WhenAny(receive, side);
        linked.Cancel();
        try { await Task.WhenAll(receive, side); }
        catch (OperationCanceledException) { }
        catch (WebSocketException) { }
        if (ws.State == WebSocketState.Open)
        {
            try { await ws.CloseAsync(WebSocketCloseStatus.NormalClosure, "bye", CancellationToken.None); }
            catch (WebSocketException) { }
        }
        // propagate the reason (receive loop ended → lost connection)
        await receive;
    }

    /// <summary>Pings and "refresh state" requests while the socket is open.</summary>
    private async Task SideLoopAsync(ClientWebSocket ws, CancellationToken ct)
    {
        var ping = Encoding.UTF8.GetBytes("{\"type\":\"ping\"}");
        var nextPing = DateTime.UtcNow + PingEvery;
        while (!ct.IsCancellationRequested && ws.State == WebSocketState.Open)
        {
            var wait = nextPing - DateTime.UtcNow;
            if (wait < TimeSpan.Zero) wait = TimeSpan.Zero;
            if (await signals.RefreshState.WaitAsync(wait, ct))
            {
                runtime.ApplyState(await runtime.Api!.GetStateAsync(ct));
                continue;
            }
            await ws.SendAsync(ping, WebSocketMessageType.Text, true, ct);
            nextPing = DateTime.UtcNow + PingEvery;
        }
    }

    private async Task ReceiveLoopAsync(ClientWebSocket ws, CancellationToken ct)
    {
        var buffer = new byte[64 * 1024];
        using var ms = new MemoryStream();
        while (ws.State == WebSocketState.Open)
        {
            ms.SetLength(0);
            WebSocketReceiveResult r;
            do
            {
                r = await ws.ReceiveAsync(buffer, ct);
                if (r.MessageType == WebSocketMessageType.Close)
                    throw new WebSocketException($"closed by server ({r.CloseStatus} {r.CloseStatusDescription})");
                ms.Write(buffer, 0, r.Count);
                if (ms.Length > 4 * 1024 * 1024) throw new WebSocketException("message too large");
            } while (!r.EndOfMessage);

            var msg = Json.Deserialize<ServerMessage>(Encoding.UTF8.GetString(ms.GetBuffer(), 0, (int)ms.Length));
            if (msg is not null) Handle(msg);
        }
        throw new WebSocketException("socket closed");
    }

    private void Handle(ServerMessage m)
    {
        switch (m.Type)
        {
            case "hello":
                runtime.ApplyState(m);
                break;
            case "state.changed":
                runtime.ApplyStateChanged(m.State, m.LockEventId);
                break;
            case "config.updated" when m.Config is not null:
                runtime.ApplyConfig(m.Config, m.ConfigVersion);
                break;
            case "unlock.approved":
                log.LogInformation("Unlock approved for lock {LockEventId}", m.LockEventId);
                runtime.SetUnlockApproved(m.LockEventId);
                break;
            case "unlock.rejected":
                log.LogInformation("Unlock rejected for lock {LockEventId}", m.LockEventId);
                runtime.SetUnlockRejected(m.LockEventId, m.Comment);
                break;
            case "pong":
                if (m.ServerTime is { } t) runtime.UpdateClock(t);
                break;
        }
    }

    private static async Task Delay(TimeSpan t, CancellationToken ct)
    {
        try { await Task.Delay(t, ct); }
        catch (OperationCanceledException) { }
    }
}
