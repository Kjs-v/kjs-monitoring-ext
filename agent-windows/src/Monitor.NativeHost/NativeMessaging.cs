using System.Buffers.Binary;
using Monitor.Core.Api;

namespace Monitor.NativeHost;

/// <summary>Native-messaging framing (4-byte little-endian length + UTF-8 JSON) and the event batch rules.</summary>
internal static class NativeMessaging
{
    /// <summary>Events per pipe message to the service (the service takes at most 5000 per message).</summary>
    public const int EventsPerPipeMessage = 1000;

    public enum ReadResult { Message, Skipped, Closed, Broken }

    /// <summary>
    /// Reads one message. A message longer than <paramref name="maxBytes"/> is read and thrown away (Skipped), so one
    /// oversized batch does not end the host. Closed: the browser closed the port. Broken: a length that cannot be right.
    /// </summary>
    public static async Task<(ReadResult Result, byte[]? Body)> ReadAsync(Stream input, int maxBytes)
    {
        var header = new byte[4];
        if (!await ReadExactly(input, header)) return (ReadResult.Closed, null);
        var len = BinaryPrimitives.ReadInt32LittleEndian(header);
        if (len <= 0) return (ReadResult.Broken, null);
        if (len > maxBytes)
            return await Skip(input, len) ? (ReadResult.Skipped, null) : (ReadResult.Closed, null);
        var body = new byte[len];
        return await ReadExactly(input, body) ? (ReadResult.Message, body) : (ReadResult.Closed, null);
    }

    private static async Task<bool> Skip(Stream s, int len)
    {
        var scratch = new byte[64 * 1024];
        while (len > 0)
        {
            var n = await s.ReadAsync(scratch.AsMemory(0, Math.Min(scratch.Length, len)));
            if (n == 0) return false;
            len -= n;
        }
        return true;
    }

    private static async Task<bool> ReadExactly(Stream s, byte[] buffer)
    {
        var read = 0;
        while (read < buffer.Length)
        {
            var n = await s.ReadAsync(buffer.AsMemory(read));
            if (n == 0) return false;
            read += n;
        }
        return true;
    }

    /// <summary>
    /// Hands all events to the service, in chunks. True when every chunk was sent (then the batch may be acked).
    /// Stops at the first failed chunk: the extension sends the whole batch again and the server drops the duplicates.
    /// </summary>
    public static async Task<bool> ForwardAsync(IReadOnlyList<ActivityEvent> events, Func<List<ActivityEvent>, Task<bool>> send)
    {
        foreach (var chunk in events.Chunk(EventsPerPipeMessage))
            if (!await send([.. chunk])) return false;
        return true;
    }
}
