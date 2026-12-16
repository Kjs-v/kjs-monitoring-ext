using Monitor.Core.Tracking;

namespace Monitor.Tests;

public class SentSpansTests
{
    private static readonly DateTimeOffset T = new(2026, 12, 15, 6, 0, 0, TimeSpan.Zero);

    [Fact]
    public void A_span_sent_again_is_skipped_the_second_time()
    {
        var s = new SentSpans();
        Assert.True(s.FirstTime("web", T, T.AddMinutes(2), null, "a.com"));
        Assert.False(s.FirstTime("web", T, T.AddMinutes(2), null, "a.com"));
        // The same instant written in another time zone is the same span
        Assert.False(s.FirstTime("web", T.ToOffset(TimeSpan.FromHours(5.5)), T.AddMinutes(2), null, "a.com"));
    }

    [Fact]
    public void Different_spans_all_go_through()
    {
        var s = new SentSpans();
        Assert.True(s.FirstTime("web", T, T.AddMinutes(2), null, "a.com"));
        Assert.True(s.FirstTime("web", T, T.AddMinutes(2), null, "b.com"));
        Assert.True(s.FirstTime("web", T, T.AddMinutes(3), null, "a.com"));
        Assert.True(s.FirstTime("app", T, T.AddMinutes(2), null, "a.com"));
        Assert.True(s.FirstTime("app", T, T.AddMinutes(2), "excel.exe", "a.com"));
    }

    [Fact]
    public void Only_the_most_recent_spans_are_remembered()
    {
        var s = new SentSpans(capacity: 2);
        Assert.True(s.FirstTime("web", T, T.AddMinutes(1), null, "a.com"));
        Assert.True(s.FirstTime("web", T, T.AddMinutes(1), null, "b.com"));
        Assert.True(s.FirstTime("web", T, T.AddMinutes(1), null, "c.com")); // a.com forgotten
        Assert.True(s.FirstTime("web", T, T.AddMinutes(1), null, "a.com"));
        Assert.False(s.FirstTime("web", T, T.AddMinutes(1), null, "c.com"));
    }
}
