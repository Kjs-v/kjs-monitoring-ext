namespace Monitor.Core;

/// <summary>Install-time settings written by the installer to agent.json.</summary>
public sealed class AgentSettings
{
    public string ServerUrl { get; set; } = "";
    /// <summary>One-time enrollment token; removed after successful registration.</summary>
    public string? EnrollToken { get; set; }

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
