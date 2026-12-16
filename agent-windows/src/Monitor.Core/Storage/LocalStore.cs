using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Data.Sqlite;
using Microsoft.Extensions.Logging;
using Monitor.Core.Api;

namespace Monitor.Core.Storage;

public sealed record QueuedShot(long Id, DateTimeOffset TakenAt, int MonitorCount, string Path, int? Monitor);

/// <param name="Attempts">How often the server already answered this report with an error (5xx / 429).</param>
public sealed record QueuedLockReport(long Id, DateTimeOffset ClosedAt, DateTimeOffset ReopenedAt, string Kind, int Attempts = 0);

/// <summary>
/// Local SQLite store: the offline upload queue (activity, screenshots, lock reports) and small key/value state
/// (cached server state and config, last-alive time). Everything survives reboots and network loss.
/// </summary>
public sealed class LocalStore : IDisposable
{
    public const int MaxQueuedEvents = 200_000;
    public const int MaxQueuedShots = 300; // moments: each can be one picture per monitor
    public const int MaxQueuedOpenItems = 20_000;

    private readonly SqliteConnection _db;
    private readonly Lock _gate = new();
    private readonly string _shotsDir;
    private readonly ILogger? _log;

    public LocalStore(string databaseFile, string shotsDir, ILogger? log = null)
    {
        _log = log;
        _shotsDir = Directory.CreateDirectory(shotsDir).FullName;
        _db = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = databaseFile, Pooling = false }.ToString());
        _db.Open();
        Exec("PRAGMA journal_mode=WAL;");
        Exec("PRAGMA synchronous=NORMAL;");
        Exec("""
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS open_items (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,
                                                   json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS shots (id INTEGER PRIMARY KEY AUTOINCREMENT, taken_at TEXT NOT NULL,
                                              monitor_count INTEGER NOT NULL, path TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS lock_reports (id INTEGER PRIMARY KEY AUTOINCREMENT, closed_at TEXT NOT NULL,
                                                     reopened_at TEXT NOT NULL);
            """);
        // Laptops installed before 0.1.1 have the table without it.
        using (var has = Cmd("SELECT COUNT(*) FROM pragma_table_info('lock_reports') WHERE name='kind'"))
            if (Convert.ToInt64(has.ExecuteScalar()) == 0) Exec("ALTER TABLE lock_reports ADD COLUMN kind TEXT NOT NULL DEFAULT 'closed'");
        // Before 0.2.0: all monitors in one picture.
        using (var has = Cmd("SELECT COUNT(*) FROM pragma_table_info('shots') WHERE name='monitor'"))
            if (Convert.ToInt64(has.ExecuteScalar()) == 0) Exec("ALTER TABLE shots ADD COLUMN monitor INTEGER");
        // Before 0.2.1: no retry count.
        using (var has = Cmd("SELECT COUNT(*) FROM pragma_table_info('lock_reports') WHERE name='attempts'"))
            if (Convert.ToInt64(has.ExecuteScalar()) == 0) Exec("ALTER TABLE lock_reports ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0");
    }

    // ---- key / value ------------------------------------------------------------------------------------------
    public string? Get(string key)
    {
        lock (_gate)
        {
            using var cmd = Cmd("SELECT value FROM kv WHERE key=$k", ("$k", key));
            return cmd.ExecuteScalar() as string;
        }
    }

    public void Set(string key, string? value)
    {
        lock (_gate)
        {
            using var cmd = value is null
                ? Cmd("DELETE FROM kv WHERE key=$k", ("$k", key))
                : Cmd("INSERT INTO kv(key,value) VALUES($k,$v) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      ("$k", key), ("$v", value));
            cmd.ExecuteNonQuery();
        }
    }

    public T? GetJson<T>(string key) where T : class
    {
        var s = Get(key);
        if (s is null) return null;
        try { return Json.Deserialize<T>(s); }
        catch (System.Text.Json.JsonException) { return null; }
    }

    public void SetJson<T>(string key, T? value) where T : class => Set(key, value is null ? null : Json.Serialize(value));

    public DateTimeOffset? GetTime(string key) =>
        Get(key) is { } s && DateTimeOffset.TryParse(s, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out var t) ? t : null;

    public void SetTime(string key, DateTimeOffset? value) => Set(key, value?.ToUniversalTime().ToString("O"));

    // ---- activity events --------------------------------------------------------------------------------------
    public void EnqueueEvents(IEnumerable<ActivityEvent> events)
    {
        lock (_gate)
        {
            using var tx = _db.BeginTransaction();
            foreach (var e in events)
            {
                using var cmd = Cmd("INSERT INTO events(json) VALUES($j)", ("$j", Json.Serialize(e)));
                cmd.Transaction = tx;
                cmd.ExecuteNonQuery();
            }
            // Bounded queue: drop the oldest when offline for a very long time.
            using (var trim = Cmd("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - $max", ("$max", MaxQueuedEvents)))
            {
                trim.Transaction = tx;
                trim.ExecuteNonQuery();
            }
            tx.Commit();
        }
    }

    /// <summary>The oldest; a row that can't be read is dropped, or it would block the queue for ever.</summary>
    public (long MaxId, List<ActivityEvent> Events) PeekEvents(int max)
    {
        lock (_gate)
        {
            var list = new List<ActivityEvent>();
            var bad = new List<long>();
            long maxId = 0;
            using (var cmd = Cmd("SELECT id, json FROM events ORDER BY id LIMIT $n", ("$n", max)))
            using (var r = cmd.ExecuteReader())
                while (r.Read())
                {
                    maxId = r.GetInt64(0);
                    try
                    {
                        if (Json.Deserialize<ActivityEvent>(r.GetString(1)) is { } e) list.Add(e);
                        else bad.Add(maxId);
                    }
                    catch (Exception ex) when (IsBadRow(ex)) { bad.Add(maxId); }
                }
            DropBadRows("events", bad);
            return (maxId, list);
        }
    }

    public void DeleteEventsUpTo(long maxId)
    {
        lock (_gate)
        {
            using var cmd = Cmd("DELETE FROM events WHERE id <= $id", ("$id", maxId));
            cmd.ExecuteNonQuery();
        }
    }

    // ---- open items -------------------------------------------------------------------------------------------
    /// <summary>Only the newest state of each item is kept, so hours offline do not fill the queue.</summary>
    public void EnqueueOpenItems(IEnumerable<OpenItemDto> items)
    {
        lock (_gate)
        {
            using var tx = _db.BeginTransaction();
            foreach (var i in items)
            {
                var text = string.Join('\u001f', i.Kind, i.Item, i.AppName, i.Title, i.Domain, i.Url, i.StartedAt.UtcTicks);
                var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(text)));
                // REPLACE gives a new id: an item that grew while it was being sent is not deleted with the sent one
                using var cmd = Cmd("INSERT OR REPLACE INTO open_items(key, json) VALUES($k,$j)", ("$k", key), ("$j", Json.Serialize(i)));
                cmd.Transaction = tx;
                cmd.ExecuteNonQuery();
            }
            using (var trim = Cmd("DELETE FROM open_items WHERE id NOT IN (SELECT id FROM open_items ORDER BY id DESC LIMIT $max)",
                                  ("$max", MaxQueuedOpenItems)))
            {
                trim.Transaction = tx;
                trim.ExecuteNonQuery();
            }
            tx.Commit();
        }
    }

    /// <summary>The oldest; a row that can't be read is dropped, or it would block the queue for ever.</summary>
    public List<(long Id, OpenItemDto Item)> PeekOpenItems(int max)
    {
        lock (_gate)
        {
            var list = new List<(long, OpenItemDto)>();
            var bad = new List<long>();
            using (var cmd = Cmd("SELECT id, json FROM open_items ORDER BY id LIMIT $n", ("$n", max)))
            using (var r = cmd.ExecuteReader())
                while (r.Read())
                {
                    OpenItemDto? item = null;
                    try { item = Json.Deserialize<OpenItemDto>(r.GetString(1)); }
                    catch (Exception ex) when (IsBadRow(ex)) { }
                    if (item is not null) list.Add((r.GetInt64(0), item));
                    else bad.Add(r.GetInt64(0));
                }
            if (bad.Count > 0) _log?.LogWarning("Dropped {Count} unreadable open item rows", bad.Count);
            DeleteOpenItems(bad);
            return list;
        }
    }

    public void DeleteOpenItems(IEnumerable<long> ids)
    {
        lock (_gate)
        {
            using var tx = _db.BeginTransaction();
            foreach (var id in ids)
            {
                using var cmd = Cmd("DELETE FROM open_items WHERE id=$id", ("$id", id));
                cmd.Transaction = tx;
                cmd.ExecuteNonQuery();
            }
            tx.Commit();
        }
    }

    // ---- screenshots ------------------------------------------------------------------------------------------
    public void EnqueueShot(DateTimeOffset takenAt, int monitorCount, byte[] jpeg, int? monitor = null)
    {
        var path = Path.Combine(_shotsDir, $"{takenAt.UtcDateTime:yyyyMMddHHmmss}-{Guid.NewGuid():N}.jpg");
        File.WriteAllBytes(path, jpeg);
        List<string> dropped = [];
        lock (_gate)
        {
            using (var cmd = Cmd("INSERT INTO shots(taken_at, monitor_count, path, monitor) VALUES($t,$m,$p,$n)",
                                 ("$t", takenAt.ToUniversalTime().ToString("O")), ("$m", monitorCount), ("$p", path),
                                 ("$n", monitor is { } n ? n : DBNull.Value)))
                cmd.ExecuteNonQuery();
            const string tooOld = "FROM shots WHERE taken_at NOT IN (SELECT taken_at FROM shots GROUP BY taken_at ORDER BY MAX(id) DESC LIMIT $max)";
            using (var old = Cmd($"SELECT path {tooOld}", ("$max", MaxQueuedShots)))
            using (var r = old.ExecuteReader())
                while (r.Read()) dropped.Add(r.GetString(0));
            if (dropped.Count > 0)
                using (var del = Cmd($"DELETE {tooOld}", ("$max", MaxQueuedShots)))
                    del.ExecuteNonQuery();
        }
        foreach (var p in dropped) TryDelete(p);
    }

    /// <summary>The oldest; a row that can't be read is dropped (with its file), or it would block the queue for ever.</summary>
    public QueuedShot? PeekShot()
    {
        while (true)
        {
            string? badPath = null;
            lock (_gate)
            {
                long id;
                using (var cmd = Cmd("SELECT id, taken_at, monitor_count, path, monitor FROM shots ORDER BY id LIMIT 1"))
                using (var r = cmd.ExecuteReader())
                {
                    if (!r.Read()) return null;
                    id = r.GetInt64(0);
                    try
                    {
                        return new QueuedShot(id, DateTimeOffset.Parse(r.GetString(1), CultureInfo.InvariantCulture),
                                              r.GetInt32(2), r.GetString(3), r.IsDBNull(4) ? null : r.GetInt32(4));
                    }
                    catch (Exception ex) when (IsBadRow(ex))
                    {
                        badPath = r.IsDBNull(3) ? null : r.GetValue(3) as string;
                    }
                }
                DropBadRows("shots", [id]);
            }
            if (badPath is not null && Path.GetDirectoryName(Path.GetFullPath(badPath)) is { } dir
                && string.Equals(dir.TrimEnd('\\'), _shotsDir.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase))
                TryDelete(badPath);
        }
    }

    public void DeleteShot(QueuedShot shot)
    {
        lock (_gate)
        {
            using var cmd = Cmd("DELETE FROM shots WHERE id=$id", ("$id", shot.Id));
            cmd.ExecuteNonQuery();
        }
        TryDelete(shot.Path);
    }

    // ---- lock reports -----------------------------------------------------------------------------------------
    public void EnqueueLockReport(DateTimeOffset closedAt, DateTimeOffset reopenedAt, string kind = "closed")
    {
        lock (_gate)
        {
            using var cmd = Cmd("INSERT INTO lock_reports(closed_at, reopened_at, kind) VALUES($c,$r,$k)",
                                ("$c", closedAt.ToUniversalTime().ToString("O")), ("$r", reopenedAt.ToUniversalTime().ToString("O")), ("$k", kind));
            cmd.ExecuteNonQuery();
        }
    }

    /// <summary>The oldest; a row that can't be read is dropped, or it would block the queue for ever.</summary>
    public QueuedLockReport? PeekLockReport()
    {
        lock (_gate)
        {
            while (true)
            {
                long id;
                using (var cmd = Cmd("SELECT id, closed_at, reopened_at, kind, attempts FROM lock_reports ORDER BY id LIMIT 1"))
                using (var r = cmd.ExecuteReader())
                {
                    if (!r.Read()) return null;
                    id = r.GetInt64(0);
                    try
                    {
                        return new QueuedLockReport(id, DateTimeOffset.Parse(r.GetString(1), CultureInfo.InvariantCulture),
                                                    DateTimeOffset.Parse(r.GetString(2), CultureInfo.InvariantCulture), r.GetString(3),
                                                    r.GetInt32(4));
                    }
                    catch (Exception ex) when (IsBadRow(ex)) { }
                }
                DropBadRows("lock_reports", [id]);
            }
        }
    }

    /// <summary>The server answered this report with an error; returns the new count.</summary>
    public int AddLockReportAttempt(long id)
    {
        lock (_gate)
        {
            using var cmd = Cmd("UPDATE lock_reports SET attempts = attempts + 1 WHERE id=$id RETURNING attempts", ("$id", id));
            return Convert.ToInt32(cmd.ExecuteScalar() ?? 0, CultureInfo.InvariantCulture);
        }
    }

    public void DeleteLockReport(long id)
    {
        lock (_gate)
        {
            using var cmd = Cmd("DELETE FROM lock_reports WHERE id=$id", ("$id", id));
            cmd.ExecuteNonQuery();
        }
    }

    /// <summary>Everything not sent yet, with the screenshot files.</summary>
    public void ClearQueue()
    {
        List<string> files = [];
        lock (_gate)
        {
            using (var cmd = Cmd("SELECT path FROM shots"))
            using (var r = cmd.ExecuteReader())
                while (r.Read()) files.Add(r.GetString(0));
            Exec("DELETE FROM lock_reports; DELETE FROM events; DELETE FROM open_items; DELETE FROM shots;");
        }
        foreach (var f in files) TryDelete(f);
    }

    public int LockReportCount() => Count("lock_reports");

    public int QueueLength() => Count("events") + Count("open_items") + Count("shots") + Count("lock_reports");

    private int Count(string table)
    {
        lock (_gate)
        {
            using var cmd = Cmd($"SELECT COUNT(*) FROM {table}");
            return Convert.ToInt32(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    // ---- helpers ----------------------------------------------------------------------------------------------
    private static bool IsBadRow(Exception e) =>
        e is System.Text.Json.JsonException or FormatException or InvalidCastException or OverflowException or ArgumentException;

    /// <summary>Caller holds <see cref="_gate"/>.</summary>
    private void DropBadRows(string table, List<long> ids)
    {
        if (ids.Count == 0) return;
        _log?.LogWarning("Dropped {Count} unreadable rows from the {Table} queue", ids.Count, table);
        foreach (var id in ids)
        {
            using var cmd = Cmd($"DELETE FROM {table} WHERE id=$id", ("$id", id));
            cmd.ExecuteNonQuery();
        }
    }

    private void Exec(string sql)
    {
        using var cmd = Cmd(sql);
        cmd.ExecuteNonQuery();
    }

    private SqliteCommand Cmd(string sql, params (string Name, object Value)[] args)
    {
        var cmd = _db.CreateCommand();
        cmd.CommandText = sql;
        foreach (var (n, v) in args) cmd.Parameters.AddWithValue(n, v);
        return cmd;
    }

    private static void TryDelete(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    public void Dispose() => _db.Dispose();
}
