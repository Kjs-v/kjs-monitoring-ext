using Microsoft.Extensions.Logging.Abstractions;
using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Storage;
using Monitor.Core.Tracking;
using Monitor.Service;

namespace Monitor.Tests;

public class OpenItemTrackerTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);
    private static SeenItem Win(string item, string title) => new("window", item, "a.exe", title);

    [Fact]
    public void An_open_window_keeps_its_start_and_grows()
    {
        var t = new OpenItemTracker();
        t.Update(T, [Win("1", "A")]);
        t.Update(T.AddSeconds(2), [Win("1", "A")]);
        var first = Assert.Single(t.Take());
        t.Update(T.AddSeconds(4), [Win("1", "A")]);
        var second = Assert.Single(t.Take());
        Assert.Equal((T, T.AddSeconds(2)), (first.StartedAt, first.EndedAt));
        Assert.Equal((T, T.AddSeconds(4)), (second.StartedAt, second.EndedAt));
    }

    [Fact]
    public void Opened_and_closed_between_two_uploads_is_not_lost_and_is_handed_out_once()
    {
        var t = new OpenItemTracker();
        t.Update(T, []);
        t.Update(T.AddSeconds(2), [Win("1", "A")]);
        t.Update(T.AddSeconds(4), []);
        var x = Assert.Single(t.Take());
        Assert.Equal((T.AddSeconds(2), T.AddSeconds(4)), (x.StartedAt, x.EndedAt));
        Assert.Empty(t.Take());
    }

    [Fact]
    public void Two_windows_with_the_same_title_are_two_items()
    {
        var t = new OpenItemTracker();
        t.Update(T, [Win("1", "A"), Win("2", "A")]);
        t.Update(T.AddSeconds(2), [Win("1", "A"), Win("2", "A")]);
        Assert.Equal(["1", "2"], t.Take().Select(i => i.Item).Order());
    }

    [Fact]
    public void Sleep_and_a_clock_set_back_end_everything_at_the_last_look()
    {
        foreach (var later in new[] { T.AddHours(3), T.AddHours(-3) })
        {
            var t = new OpenItemTracker();
            t.Update(T, [Win("1", "A")]);
            t.Update(T.AddSeconds(2), [Win("1", "A")]);
            t.Update(later, [Win("1", "A")]);
            t.Update(later.AddSeconds(2), [Win("1", "A")]);
            var items = t.Take().OrderBy(i => i.EndedAt - i.StartedAt).ToList();
            Assert.Equal([TimeSpan.FromSeconds(2), TimeSpan.FromSeconds(2)], items.Select(i => i.EndedAt - i.StartedAt));
            Assert.Equal([T, later], items.Select(i => i.StartedAt).OrderBy(x => x != T));
        }
    }

    [Fact]
    public void A_break_ends_everything()
    {
        var t = new OpenItemTracker();
        t.Update(T, [Win("1", "A")]);
        t.Update(T.AddSeconds(2), [Win("1", "A")]);
        t.Stop();
        Assert.Equal(0, t.OpenCount);
        Assert.Equal(T.AddSeconds(2), Assert.Single(t.Take()).EndedAt);
        t.Stop();
        Assert.Empty(t.Take());
    }

    [Fact]
    public void A_title_that_changes_all_the_time_never_becomes_thousands_of_items()
    {
        var t = new OpenItemTracker();
        var items = new List<OpenItemDto>();
        for (var i = 0; i < 500; i++)
        {
            t.Update(T.AddSeconds(2 * i), [Win("1", $"{i} s left"), Win("2", "calm")]);
            if (i % 30 == 29 || i == 499) items.AddRange(t.Take()); // uploads in between must not start the limit again
        }
        var rows = items.Select(i => (i.Item, i.Title, i.StartedAt)).Distinct().Count();
        Assert.True(rows <= OpenItemTracker.MaxTitlesPerHour + 2, // and one "(changing title)", and the calm window
             $"{rows} rows");
        Assert.Equal(T.AddSeconds(998), items.Where(i => i.Item == "1").Max(i => i.EndedAt)); // still known to be open
        Assert.Contains(items, i => i.Item == "2" && i.StartedAt == T && i.EndedAt == T.AddSeconds(998));
    }

    [Fact]
    public void Switching_between_the_same_two_titles_all_hour_never_hides_a_third()
    {
        var t = new OpenItemTracker();
        for (var i = 0; i < 1000; i++) t.Update(T.AddSeconds(2 * i), [Win("1", i % 2 == 0 ? "A" : "B")]);
        t.Update(T.AddSeconds(2002), [Win("1", "C")]);
        t.Update(T.AddSeconds(2004), [Win("1", "C")]);
        Assert.Contains(t.Take(), x => x.Title == "C");
    }

    [Fact]
    public void Beyond_the_limit_no_wrong_title_is_recorded()
    {
        var t = new OpenItemTracker();
        for (var i = 0; i < 300; i++) t.Update(T.AddSeconds(2 * i), [Win("1", $"{i}")]);
        var last = t.Take().MaxBy(x => x.EndedAt)!;
        Assert.Equal((OpenItemTracker.ChangingTitle, T.AddSeconds(598)), (last.Title, last.EndedAt));
    }

    [Fact]
    public void After_an_hour_new_titles_are_recorded_again()
    {
        var t = new OpenItemTracker();
        for (var i = 0; i <= 3700; i += 2) t.Update(T.AddSeconds(i), [Win("1", $"{i}")]);
        Assert.Contains(t.Take(), x => x.Title == "3610");
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("  ")]
    [InlineData("a|b\n\t\"%")]
    [InlineData("🙂🙂")]
    public void Odd_titles_are_fine(string? title)
    {
        var t = new OpenItemTracker();
        t.Update(T, [new("window", "1", "a.exe", title)]);
        t.Update(T.AddSeconds(2), [new("window", "1", "a.exe", title)]);
        Assert.Equal(title, Assert.Single(t.Take()).Title);
    }

    [Fact]
    public void Very_long_texts_are_cut_and_the_same_thing_seen_twice_counts_once()
    {
        var t = new OpenItemTracker();
        var w = new SeenItem("window", new string('i', 900), new string('a', 9000), new string('t', 9000));
        t.Update(T, [w, w]);
        t.Update(T.AddSeconds(2), [w, w]);
        var x = Assert.Single(t.Take());
        Assert.Equal((200, 500, 2000), (x.Item.Length, x.AppName!.Length, x.Title!.Length));
    }
}

public class OpenItemGiveBackTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);

    [Fact]
    public void What_could_not_be_sent_is_handed_out_again()
    {
        var t = new OpenItemTracker();
        t.Update(T, [new("window", "1", "a.exe", "A")]);
        t.Update(T.AddSeconds(2), []);
        t.GiveBack(t.Take());
        Assert.Equal("1", Assert.Single(t.Take()).Item);
        Assert.Empty(t.Take());
        t.GiveBack(Enumerable.Range(0, 9000).Select(i => new OpenItemDto { Item = $"{i}" }));
        var left = t.Take();
        Assert.Equal((OpenItemTracker.MaxClosed, "8999"), (left.Count, left[^1].Item)); // bounded, the newest stay
    }
}

public class ProcessWatcherTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);

    private static (Monitor.Service.Workers.ProcessWatcher, AgentRuntime, LocalStore) Make(TempDir dir, bool programs = true)
    {
        var store = new LocalStore(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance)
        { Api = new ApiClient(new Uri("http://localhost")) { Token = "t" } };
        var cfg = new AgentConfig { Tracking = new TrackingConfig { OpenItemsEnabled = true, BackgroundPrograms = programs } };
        rt.ApplyState(new AgentStateDto { State = DeviceStates.Working, Config = cfg });
        return (new(rt, new OpenItemQueue(rt, store), NullLogger<Monitor.Service.Workers.ProcessWatcher>.Instance), rt, store);
    }

    [Fact]
    public void One_item_per_program_and_windows_own_programs_are_marked()
    {
        var items = Monitor.Service.Workers.ProcessWatcher.Items(
            [("svchost", 0), ("svchost", 0), ("Spotify", 1), ("chrome", 1), ("Chrome", 0), ("Idle", 0), ("", 1)]).OrderBy(i => i.App).ToList();
        Assert.Equal([("chrome.exe", false), ("spotify.exe", false), ("svchost.exe", true)], items.Select(i => (i.App, i.System)));
    }

    [Fact]
    public void Programs_are_queued_once_and_only_while_tracking_and_switched_on()
    {
        using var dir = new TempDir();
        var (w, rt, store) = Make(dir);
        using (store)
        {
            for (var s = 0; s <= 120; s += 2) w.Tick(T.AddSeconds(s), () => [("spotify", 1)]);
            var one = Assert.Single(store.PeekOpenItems(10)).Item;
            Assert.Equal(("program", "spotify.exe", T), (one.Kind, one.AppName, one.StartedAt));
            rt.ApplyStateChanged(DeviceStates.Break, null);
            var asked = false;
            w.Tick(T.AddSeconds(122), () => { asked = true; return [("spotify", 1)]; });
            Assert.False(asked); // a break: not even looked
            Assert.Equal(T.AddSeconds(120), Assert.Single(store.PeekOpenItems(10)).Item.EndedAt);
        }
    }

    [Fact]
    public void Off_unless_switched_on()
    {
        using var dir = new TempDir();
        var (w, _, store) = Make(dir, programs: false);
        using (store)
        {
            for (var s = 0; s <= 120; s += 2) w.Tick(T.AddSeconds(s), () => [("spotify", 1)]);
            Assert.Empty(store.PeekOpenItems(10));
        }
    }
}

public class OpenItemQueueTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 1, 4, 0, 0, TimeSpan.Zero);
    private static LocalStore Store(TempDir dir) => new(Path.Combine(dir.Path, "a.db"), Path.Combine(dir.Path, "shots"));
    private static OpenItemDto Item(string item, int endSec) => new()
    { Kind = "window", Item = item, AppName = "a.exe", StartedAt = T, EndedAt = T.AddSeconds(endSec) };

    [Fact]
    public void Hours_offline_keep_one_row_per_item_the_newest()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        for (var i = 1; i <= 300; i++) store.EnqueueOpenItems([Item("1", i), Item("2", i)]);
        var batch = store.PeekOpenItems(1000);
        Assert.Equal(["1", "2"], batch.Select(b => b.Item.Item).Order());
        Assert.All(batch, b => Assert.Equal(T.AddSeconds(300), b.Item.EndedAt));
    }

    [Fact]
    public void An_item_that_grew_while_it_was_being_sent_is_sent_again()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        store.EnqueueOpenItems([Item("1", 10), Item("2", 10)]);
        var batch = store.PeekOpenItems(1000);
        store.EnqueueOpenItems([Item("1", 20)]);
        store.DeleteOpenItems(batch.Select(b => b.Id));
        var left = Assert.Single(store.PeekOpenItems(1000));
        Assert.Equal(("1", T.AddSeconds(20)), (left.Item.Item, left.Item.EndedAt));
        Assert.Equal(1, store.QueueLength());
    }

    [Fact]
    public void The_queue_is_bounded_and_survives_a_restart()
    {
        using var dir = new TempDir();
        using (var store = Store(dir))
            store.EnqueueOpenItems(Enumerable.Range(0, LocalStore.MaxQueuedOpenItems + 50).Select(i => Item($"{i}", 1)));
        using var again = Store(dir);
        Assert.Equal(LocalStore.MaxQueuedOpenItems, again.QueueLength());
        Assert.DoesNotContain(again.PeekOpenItems(10), b => b.Item.Item == "0"); // the oldest went
    }

    [Fact]
    public void A_corrected_clock_never_gives_an_open_item_a_new_start()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        var queue = new OpenItemQueue(rt, store);
        rt.UpdateClock(DateTimeOffset.UtcNow.AddMinutes(10));
        queue.Add([Item("1", 10)]);
        var start = Assert.Single(store.PeekOpenItems(10)).Item.StartedAt;
        Assert.True((start - T).TotalMinutes is > 9.9 and < 10.1);
        rt.UpdateClock(DateTimeOffset.UtcNow.AddMinutes(10).AddSeconds(3)); // a little different every time
        queue.Add([Item("1", 20)]);
        Assert.Equal(start, Assert.Single(store.PeekOpenItems(10)).Item.StartedAt);
    }

    private static OpenItemDto Now(string item, DateTimeOffset start, DateTimeOffset end) => new()
    { Kind = "window", Item = item, AppName = "a.exe", StartedAt = start, EndedAt = end };

    [Fact]
    public void A_clock_found_to_be_wrong_later_is_corrected_for_items_still_open()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        var queue = new OpenItemQueue(rt, store);
        var now = DateTimeOffset.UtcNow;
        queue.Add([Now("1", now.AddMinutes(-1), now)]); // started offline: nothing known about the clock yet
        rt.UpdateClock(now.AddMinutes(-10)); // the laptop is 10 min fast
        queue.Add([Now("1", now.AddMinutes(-1), now)]);
        var newest = store.PeekOpenItems(10)[^1].Item;
        Assert.True((newest.EndedAt - now).TotalMinutes is > -10.1 and < -9.9, $"{newest.EndedAt - now}");
    }

    [Fact]
    public void What_closed_before_the_clock_was_put_right_keeps_its_place()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        var queue = new OpenItemQueue(rt, store);
        var now = DateTimeOffset.UtcNow;
        rt.UpdateClock(now.AddMinutes(10)); // 10 min slow
        var (start, end) = (now.AddMinutes(-20), now.AddMinutes(-10)); // local times before Windows moved the clock 10 min on
        queue.Add([Now("1", start, end.AddMinutes(-1))]);
        var first = Assert.Single(store.PeekOpenItems(10)).Item.StartedAt;
        rt.UpdateClock(now); // put right
        queue.Add([Now("1", start, end)]);
        var one = Assert.Single(store.PeekOpenItems(10)).Item;
        Assert.Equal((first, first + (end - start)), (one.StartedAt, one.EndedAt));
    }

    [Fact]
    public void A_clock_half_a_minute_off_never_makes_new_items_again_and_again()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        var rt = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        var queue = new OpenItemQueue(rt, store);
        var start = DateTimeOffset.UtcNow.AddMinutes(-1);
        for (var i = 0; i < 20; i++)
        {
            var now = DateTimeOffset.UtcNow;
            rt.UpdateClock(now.AddSeconds(i % 2 == 0 ? 29.5 : 31));
            queue.Add([Now("1", start, now)]);
        }
        Assert.Single(store.PeekOpenItems(100));
    }

    [Fact]
    public void The_clock_correction_is_known_again_after_a_restart()
    {
        using var dir = new TempDir();
        using var store = Store(dir);
        new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance).UpdateClock(DateTimeOffset.UtcNow.AddMinutes(-10));
        var again = new AgentRuntime(store, new Signals(), NullLogger<AgentRuntime>.Instance);
        Assert.True((again.ToServerTime(T) - T).TotalMinutes is > -10.1 and < -9.9);
    }

    [Fact]
    public void Server_field_names_match()
    {
        var json = Json.Serialize(new OpenItemDto { Kind = "tab", Item = "1", AppName = "a", Title = "t", Domain = "d", Url = "u", System = true, SoundSec = 3, StartedAt = T, EndedAt = T });
        foreach (var name in new[] { "kind", "item", "app_name", "title", "domain", "url", "system", "sound_sec", "started_at", "ended_at" })
            Assert.Contains($"\"{name}\":", json);
        var t = Json.Deserialize<AgentConfig>("""{"tracking":{"open_items_enabled":true,"open_items_sample_sec":3,"open_items_sec":30,"background_programs":true}}""")!.Tracking;
        Assert.Equal((true, 3, 30, true), (t.OpenItemsEnabled, t.OpenItemsSampleSec, t.OpenItemsSec, t.BackgroundPrograms));
        Assert.False(new TrackingConfig().OpenItemsEnabled); // an older server: off
    }
}
