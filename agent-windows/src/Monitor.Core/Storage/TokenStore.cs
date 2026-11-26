using System.Security.Cryptography;
using System.Text;

namespace Monitor.Core.Storage;

/// <summary>
/// Device token at rest, encrypted with DPAPI (LocalMachine scope). The file lives in %ProgramData%\MonitorAgent,
/// which the installer restricts to SYSTEM and Administrators.
/// </summary>
public sealed class TokenStore(string path)
{
    private static readonly byte[] Entropy = "MonitorAgent.device-token.v1"u8.ToArray();

    public string? Load()
    {
        if (!File.Exists(path)) return null;
        try
        {
            var plain = ProtectedData.Unprotect(File.ReadAllBytes(path), Entropy, DataProtectionScope.LocalMachine);
            return Encoding.UTF8.GetString(plain);
        }
        catch (CryptographicException)
        {
            return null;
        }
    }

    public void Save(string token)
    {
        var data = ProtectedData.Protect(Encoding.UTF8.GetBytes(token), Entropy, DataProtectionScope.LocalMachine);
        var tmp = path + ".tmp";
        File.WriteAllBytes(tmp, data);
        File.Move(tmp, path, overwrite: true);
    }

    public void Delete()
    {
        if (File.Exists(path)) File.Delete(path);
    }
}
