using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Storage;
using Monitor.Service;

namespace Monitor.Tests;

/// <summary>The daily idle limit is checked on the server: the laptop shows the server's lock text for it.</summary>
public class IdleDailyTests
{
    private static LocalStore Store(TempDir dir) => new(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));

    private static AgentRuntime Runtime(LocalStore store)
    {
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance)
        { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
        rt.ApplyState(new AgentStateDto
        {
            State = DeviceStates.Working,
            Config = new AgentConfig { Lock = new LockConfig { Message = "closed!" } },
        });
        return rt;
    }

    [Fact]
    public void A_lock_pushed_by_the_server_shows_its_text()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store);
        rt.ApplyStateChanged(DeviceStates.Locked, 7, "daily!");
        Assert.Equal("daily!", rt.LockScreen!.Message);
    }

    [Fact]
    public void The_text_also_comes_with_the_state_and_survives_a_restart()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store);
        rt.ApplyState(new AgentStateDto { State = DeviceStates.Locked, LockEventId = 8, LockStatus = "locked", LockMessage = "daily!" });
        Assert.Equal("daily!", rt.LockScreen!.Message);
        var again = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        Assert.Equal("daily!", again.LockScreen!.Message);
    }

    [Fact]
    public void Without_a_text_the_laptops_own_is_shown()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = Runtime(store);
        rt.ApplyStateChanged(DeviceStates.Locked, 9);
        Assert.Equal("closed!", rt.LockScreen!.Message);
    }

    [Fact]
    public void Server_field_name_matches()
    {
        var m = Json.Deserialize<ServerMessage>("""{"type":"state.changed","state":"LOCKED","lock_event_id":8,"lock_message":"daily!"}""")!;
        Assert.Equal("daily!", m.LockMessage);
    }
}
