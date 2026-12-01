using System.IO.Pipes;
using Monitor.Core.Ipc;
using Monitor.Service.Workers;

namespace Monitor.Tests;

/// <summary>
/// The tray runs as a normal user, the service as SYSTEM. Run these tests NOT elevated: an administrator gets
/// full access to the pipe and would hide the problem (dev mode hid it too: every laptop's tray was refused).
/// </summary>
public class PipeAclTests
{
    [Fact]
    public async Task Normal_user_tray_can_open_the_real_service_pipe_both_ways()
    {
        var name = "MonitorAgent.Test." + Guid.NewGuid().ToString("N");
        using var server = NamedPipeServerStreamAcl.Create(name, PipeDirection.InOut, 2, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | PipeOptions.FirstPipeInstance, 64 * 1024, 64 * 1024, TrayHub.PipeAcl(devMode: false));
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        var accepted = server.WaitForConnectionAsync(cts.Token);
        using var client = PipeClient.Open(name);
        await client.ConnectAsync(3000, cts.Token);
        await accepted;

        using var s = new PipeChannel(server);
        using var c = new PipeChannel(client);
        await c.WriteAsync(new PipeMessage { Type = PipeTypes.Hello, Role = "tray" }, cts.Token);
        Assert.Equal("tray", (await s.ReadAsync(cts.Token))!.Role);
        // a screenshot-sized message
        var image = new string('A', 1_000_000);
        var send = c.WriteAsync(new PipeMessage { Type = PipeTypes.Screenshot, ImageBase64 = image }, cts.Token);
        Assert.Equal(image.Length, (await s.ReadAsync(cts.Token))!.ImageBase64!.Length);
        await send;
        await s.WriteAsync(new PipeMessage { Type = PipeTypes.Status, State = "WORKING" }, cts.Token);
        Assert.Equal("WORKING", (await c.ReadAsync(cts.Token))!.State);

        Assert.NotNull(PipePeer.ServerImagePath(client)); // the peer checks work with these rights too
        Assert.NotNull(PipePeer.ClientImagePath(server));
    }
}
