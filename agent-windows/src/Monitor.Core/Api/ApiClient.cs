using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;

namespace Monitor.Core.Api;

public sealed class ApiException(HttpStatusCode? status, string message) : Exception(message)
{
    public HttpStatusCode? Status { get; } = status;

    /// <summary>Network error, timeout, 5xx or 429: try again later. Other 4xx: the request itself is wrong.</summary>
    public bool IsRetryable => Status is null || (int)Status >= 500 || Status == HttpStatusCode.TooManyRequests
                               || Status == HttpStatusCode.RequestTimeout;

    public bool IsUnauthorized => Status == HttpStatusCode.Unauthorized;
}

/// <summary>Typed client for /api/agent/* (header <c>Authorization: Device &lt;token&gt;</c>).</summary>
public sealed class ApiClient : IDisposable
{
    private readonly HttpClient _http;

    public ApiClient(Uri baseUrl, HttpMessageHandler? handler = null, TimeSpan? timeout = null)
    {
        BaseUrl = baseUrl;
        _http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
        _http.BaseAddress = baseUrl;
        _http.Timeout = timeout ?? TimeSpan.FromSeconds(30);
        _http.DefaultRequestHeaders.UserAgent.ParseAdd($"MonitorAgent/{AgentInfo.Version}");
    }

    public Uri BaseUrl { get; }

    public string? Token { get; set; }

    public Uri WebSocketUri
    {
        get
        {
            var b = new UriBuilder(BaseUrl) { Path = "/ws/agent" };
            b.Scheme = BaseUrl.Scheme == Uri.UriSchemeHttps ? "wss" : "ws";
            return b.Uri;
        }
    }

    public Task<RegisterResponse> RegisterAsync(string enrollToken, string hostname, CancellationToken ct) =>
        SendJson<RegisterResponse>(HttpMethod.Post, "api/agent/register",
            new { enroll_token = enrollToken, hostname, agent_version = AgentInfo.Version }, auth: false, ct);

    public Task<AgentStateDto> GetStateAsync(CancellationToken ct) =>
        SendJson<AgentStateDto>(HttpMethod.Get, "api/agent/state", null, auth: true, ct);

    public Task<HeartbeatResponse> HeartbeatAsync(bool trayAlive, int queueLen, CancellationToken ct) =>
        SendJson<HeartbeatResponse>(HttpMethod.Post, "api/agent/heartbeat",
            new { agent_version = AgentInfo.Version, tray_alive = trayAlive, queue_len = queueLen }, auth: true, ct);

    public Task PostEventsAsync(IReadOnlyList<ActivityEvent> events, CancellationToken ct) =>
        SendJson<object>(HttpMethod.Post, "api/agent/events", new { events }, auth: true, ct);

    public Task PostOpenItemsAsync(IReadOnlyList<OpenItemDto> items, CancellationToken ct) =>
        SendJson<object>(HttpMethod.Post, "api/agent/open-items", new { items }, auth: true, ct);

    public Task<LockEventResponse> PostLockEventAsync(DateTimeOffset closedAt, DateTimeOffset reopenedAt, string kind, CancellationToken ct) =>
        SendJson<LockEventResponse>(HttpMethod.Post, "api/agent/lock-events",
            new { closed_at = closedAt.ToUniversalTime(), reopened_at = reopenedAt.ToUniversalTime(), kind }, auth: true, ct);

    public Task<UnlockRequestResponse> PostUnlockRequestAsync(long lockEventId, string reasonCode, string? reasonText, CancellationToken ct) =>
        SendJson<UnlockRequestResponse>(HttpMethod.Post, "api/agent/unlock-requests",
            new { lock_event_id = lockEventId, reason_code = reasonCode, reason_text = reasonText }, auth: true, ct);

    public async Task<ScreenshotResponse> PostScreenshotAsync(DateTimeOffset takenAt, int monitorCount, int? monitor, byte[] image, CancellationToken ct)
    {
        var form = new MultipartFormDataContent
        {
            { new StringContent(takenAt.ToUniversalTime().ToString("O")), "taken_at" },
            { new StringContent(monitorCount.ToString()), "monitor_count" },
        };
        if (monitor is { } m) form.Add(new StringContent(m.ToString()), "monitor");
        var file = new ByteArrayContent(image);
        file.Headers.ContentType = new MediaTypeHeaderValue("image/jpeg");
        form.Add(file, "file", "screenshot.jpg");
        var req = new HttpRequestMessage(HttpMethod.Post, "api/agent/screenshots") { Content = form };
        return await Send<ScreenshotResponse>(req, auth: true, ct);
    }

    private Task<T> SendJson<T>(HttpMethod method, string path, object? body, bool auth, CancellationToken ct)
    {
        var req = new HttpRequestMessage(method, path);
        if (body is not null) req.Content = JsonContent.Create(body, options: Json.Options);
        return Send<T>(req, auth, ct);
    }

    private async Task<T> Send<T>(HttpRequestMessage req, bool auth, CancellationToken ct)
    {
        using (req)
        {
            if (auth)
            {
                if (Token is null) throw new ApiException(HttpStatusCode.Unauthorized, "device is not enrolled");
                req.Headers.Authorization = new AuthenticationHeaderValue("Device", Token);
            }
            HttpResponseMessage resp;
            try
            {
                resp = await _http.SendAsync(req, ct);
            }
            catch (HttpRequestException e)
            {
                throw new ApiException(null, $"network error: {e.Message}");
            }
            catch (TaskCanceledException) when (!ct.IsCancellationRequested)
            {
                throw new ApiException(null, "request timed out");
            }
            using (resp)
            {
                if (!resp.IsSuccessStatusCode)
                {
                    var text = await resp.Content.ReadAsStringAsync(ct);
                    throw new ApiException(resp.StatusCode, ErrorMessage((int)resp.StatusCode, req.RequestUri, text));
                }
                if (typeof(T) == typeof(object)) return default!;
                return await resp.Content.ReadFromJsonAsync<T>(Json.Options, ct)
                       ?? throw new ApiException(resp.StatusCode, "empty response");
            }
        }
    }

    /// <summary>
    /// "422 /api/agent/events: missing: Field required". Only the status, the path and FastAPI's validation error
    /// types/messages: the body itself echoes what was sent (window titles, links) and must not reach the logs.
    /// </summary>
    internal static string ErrorMessage(int status, Uri? requestUri, string body)
    {
        var path = requestUri is null ? "" : requestUri.IsAbsoluteUri ? requestUri.AbsolutePath : "/" + requestUri.OriginalString.Split('?')[0].TrimStart('/');
        var msg = $"{status} {path}";
        try
        {
            using var doc = System.Text.Json.JsonDocument.Parse(body);
            if (doc.RootElement.ValueKind == System.Text.Json.JsonValueKind.Object
                && doc.RootElement.TryGetProperty("detail", out var detail) && detail.ValueKind == System.Text.Json.JsonValueKind.Array)
            {
                var parts = detail.EnumerateArray().Take(3)
                    .Where(d => d.ValueKind == System.Text.Json.JsonValueKind.Object)
                    .Select(d => $"{Field(d, "type")}: {Field(d, "msg")}");
                var joined = string.Join("; ", parts);
                if (joined.Length > 0) msg += ": " + joined;
            }
        }
        catch (System.Text.Json.JsonException) { }
        return msg;

        static string Field(System.Text.Json.JsonElement e, string name)
        {
            var v = e.TryGetProperty(name, out var p) && p.ValueKind == System.Text.Json.JsonValueKind.String ? p.GetString() ?? "" : "";
            return v.Length > 200 ? v[..200] : v;
        }
    }

    public void Dispose() => _http.Dispose();
}
