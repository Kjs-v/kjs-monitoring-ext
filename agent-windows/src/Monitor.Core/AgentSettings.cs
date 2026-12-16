namespace Monitor.Core;

/// <summary>Install-time settings written by the installer to agent.json.</summary>
public sealed class AgentSettings
{
    public string ServerUrl { get; set; } = "";
    /// <summary>One-time enrollment token; removed after successful registration.</summary>
    public string? EnrollToken { get; set; }

    /// <summary>
    /// The server address if it is usable: HTTPS, or plain HTTP only to this machine (localhost, 127.0.0.1, ::1;
    /// development). Plain HTTP to another host would send the device token and screenshots unencrypted.
    /// </summary>
    public static Uri? ParseServerUrl(string? value)
    {
        if (!Uri.TryCreate(value, UriKind.Absolute, out var url)) return null;
        if (url.Scheme == Uri.UriSchemeHttps) return url;
        if (url.Scheme != Uri.UriSchemeHttp) return null;
        return url.IsLoopback ? url : null; // localhost, 127.x.x.x, [::1]
    }

    public static AgentSettings Load(string? path = null)
    {
        path ??= AgentPaths.SettingsFile;
        if (!File.Exists(path)) return new AgentSettings();
        return Json.Deserialize<AgentSettings>(File.ReadAllText(path)) ?? new AgentSettings();
    }

    public void Save(string? path = null)
    {
        path ??= AgentPaths.SettingsFile;
        var tmp = path + ".tmp";
        File.WriteAllText(tmp, Json.Serialize(this));
        File.Move(tmp, path, overwrite: true);
    }
}
