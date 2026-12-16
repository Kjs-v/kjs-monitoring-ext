using Monitor.Core;
using Monitor.Core.Api;
using Monitor.Core.Ipc;
using Monitor.Core.Storage;

namespace Monitor.Service;

/// <summary>
/// The agent's view of the world: server state (cached across reboots), effective config, lock screen state,
/// connectivity and clock offset. The server owns the state; this class only caches and obeys it.
/// </summary>
public sealed class AgentRuntime
{
    private readonly LocalStore _store;
    private readonly Signals _signals;
    private readonly ILogger<AgentRuntime> _log;
    private readonly Lock _gate = new();

    private string _state;
    private long? _lockEventId;
    private string? _lockStatus;
    private string? _lockComment;
    private string? _lockMessage;
    private List<string>? _lockReasons;
    private string? _lockError;
    private bool _localCheck;
    private AgentConfig _config;
    private string? _configVersion;
    private bool _online;
    private bool _revoked;
    private TimeSpan _clockOffset;

    public AgentRuntime(LocalStore store, Signals signals, ILogger<AgentRuntime> log)
    {
        _store = store;
        _signals = signals;
        _log = log;
        _state = store.Get("state") ?? DeviceStates.OffDuty;
        _lockEventId = long.TryParse(store.Get("lock_event_id"), out var id) ? id : null;
        _lockStatus = store.Get("lock_status");
        _config = store.GetJson<AgentConfig>("config") ?? new AgentConfig();
        _configVersion = store.Get("config_version");
        _localCheck = store.Get("local_check") == "1";
        _revoked = store.Get("revoked") == "1";
        _lockMessage = store.Get("lock_message");
        if (long.TryParse(store.Get("clock_offset_ms"), out var ms)) _clockOffset = TimeSpan.FromMilliseconds(ms);
    }

    /// <summary>Raised after any change that the tray / native host must know about.</summary>
    public event Action? Changed;

    public ApiClient? Api { get; set; }

    /// <summary>True while the WebSocket is open (state pushes arrive). When false, the heartbeat polls the state.</summary>
    public bool SocketOpen { get => Volatile.Read(ref _socketOpen); set => Volatile.Write(ref _socketOpen, value); }
    private bool _socketOpen;

    public bool Enrolled => Api?.Token is not null;

    public string State { get { lock (_gate) return _state; } }
    public long? LockEventId { get { lock (_gate) return _lockEventId; } }
    public AgentConfig Config { get { lock (_gate) return _config; } }
    public string? ConfigVersion { get { lock (_gate) return _configVersion; } }
    public bool Online { get { lock (_gate) return _online; } }
    public bool Revoked { get { lock (_gate) return _revoked; } }

    /// <summary>Collect activity and screenshots only while WORKING and not behind a lock screen.</summary>
    public bool Tracking
    {
        get
        {
            lock (_gate)
                return Enrolled && !_revoked && !_localCheck && _state == DeviceStates.Working && _config.Tracking.Enabled;
        }
    }

    /// <summary>Count idle time towards a lock: while tracking, or with idle_lock_always in every state. Never when
    /// already locked, and never when nobody could approve an unlock (not enrolled, removed).</summary>
    public bool IdleLockOn
    {
        get
        {
            lock (_gate)
            {
                if (!Enrolled || _revoked || _localCheck || _state is DeviceStates.Locked or DeviceStates.Meeting) return false;
                var cfg = _config.Lock;
                return cfg.Enabled && cfg.IdleLockMin > 0 && (cfg.IdleLockAlways || Tracking);
            }
        }
    }

    public LockScreenInfo? LockScreen
    {
        get
        {
            lock (_gate)
            {
                if (_revoked || (!_localCheck && _state != DeviceStates.Locked)) return null; // removed: nobody could unlock it
                var phase = _localCheck ? LockPhases.Checking
                    : _lockStatus == "pending" ? LockPhases.Pending
                    : _lockStatus == "rejected" ? LockPhases.Rejected
                    : LockPhases.ChooseReason;
                return new LockScreenInfo
                {
                    Phase = phase,
                    Message = _lockMessage ?? _config.Lock.Message,
                    Reasons = _lockReasons ?? _config.Lock.Reasons,
                    Comment = _lockComment,
                    Error = _lockError,
                    Online = _online,
                };
            }
        }
    }

    public PipeMessage StatusMessage() => new()
    {
        Type = PipeTypes.Status,
        State = State,
        Tracking = Tracking,
        IdleLock = IdleLockOn,
        Config = Config,
        LockScreen = LockScreen,
    };

    // ---- server input ---------------------------------------------------------------------------------------
    public void ApplyState(AgentStateDto s)
    {
        lock (_gate)
        {
            SetStateLocked(s.State, s.LockEventId);
            if (s.State == DeviceStates.Locked)
            {
                // lock_status from the server is the truth (locked / pending / rejected)
                _lockStatus = s.LockStatus;
                if (s.LockMessage is not null) _lockMessage = s.LockMessage;
            }
            if (s.Config is not null) SetConfigLocked(s.Config, s.ConfigVersion);
            if (s.ServerTime is { } t) UpdateClockLocked(t);
            _online = true;
        }
        Persist();
    }

    public void ApplyStateChanged(string state, long? lockEventId, string? lockMessage = null)
    {
        bool needRefresh;
        lock (_gate)
        {
            SetStateLocked(state, lockEventId);
            if (state == DeviceStates.Locked && lockMessage is not null) _lockMessage = lockMessage;
            needRefresh = state == DeviceStates.Locked && _lockEventId is null;
        }
        Persist();
        if (needRefresh) _signals.RefreshState.Set();
    }

    public void ApplyConfig(AgentConfig config, string? version)
    {
        lock (_gate) SetConfigLocked(config, version);
        _log.LogInformation("Config updated to version {Version}", version);
        Persist();
    }

    /// <summary>Server answer to a lock report.</summary>
    public void ApplyLockDecision(LockEventResponse r)
    {
        lock (_gate)
        {
            _localCheck = false;
            if (r.Action == "lock" && r.LockEventId is { } id)
            {
                if (_lockEventId != id) { _lockStatus = "locked"; _lockComment = null; }
                _state = DeviceStates.Locked;
                _lockEventId = id;
                _lockMessage = r.Message;
                _lockReasons = r.Reasons;
                _lockError = null;
            }
            else if (_state != DeviceStates.Locked) _lockMessage = null;
        }
        _log.LogInformation("Lock decision: {Action} ({Reason}, {Gap:F1} working min)", r.Action, r.Reason, r.WorkingGapMin);
        Persist();
        _signals.RefreshState.Set();
    }

    /// <summary>A long gap was detected while working: show the lock screen until the server answers.</summary>
    public void BeginLocalCheck(string? message = null)
    {
        lock (_gate)
        {
            if (_revoked) return;
            if (_state != DeviceStates.Locked) _lockMessage = message;
            _localCheck = true;
        }
        Persist();
    }

    /// <summary>The server rejected the lock report itself (bad request): drop the local lock screen.</summary>
    public void CancelLocalCheck()
    {
        lock (_gate) _localCheck = false;
        Persist();
        _signals.RefreshState.Set();
    }

    /// <summary>About to be enrolled again, maybe for someone else: nothing recorded before is theirs. Called before
    /// the new token can be used.</summary>
    public void StartNewEnrollment()
    {
        _store.ClearQueue();
        lock (_gate)
        {
            _localCheck = false;
            SetStateLocked(DeviceStates.OffDuty, null);
        }
        Persist();
    }

    public void SetUnlockPending()
    {
        lock (_gate) { _lockStatus = "pending"; _lockError = null; }
        Persist();
    }

    public void SetUnlockRejected(long? lockEventId, string? comment)
    {
        lock (_gate)
        {
            if (lockEventId is not null && _lockEventId is not null && lockEventId != _lockEventId) return;
            _lockStatus = "rejected";
            _lockComment = comment;
        }
        Persist();
    }

    public void SetUnlockApproved(long? lockEventId)
    {
        lock (_gate)
        {
            if (lockEventId is not null && _lockEventId is not null && lockEventId != _lockEventId) return;
            // Leave LOCKED until the server says the new state, but drop the screen now: the admin approved.
            _state = DeviceStates.OffDuty;
            ClearLockLocked();
        }
        Persist();
        _signals.RefreshState.Set();
    }

    public void SetLockError(string? error)
    {
        lock (_gate) _lockError = error;
        Changed?.Invoke();
    }

    public void SetOnline(bool online)
    {
        bool changed;
        lock (_gate) { changed = _online != online; _online = online; }
        if (changed) Changed?.Invoke();
    }

    /// <summary>The server refused the token (401 only). Nobody can approve an unlock for a removed laptop, so it is
    /// never left locked. A refusal by mistake locks again with the next state from the server.</summary>
    public void SetRevoked(bool revoked)
    {
        bool changed;
        lock (_gate)
        {
            changed = _revoked != revoked;
            _revoked = revoked;
            if (changed && revoked)
            {
                _localCheck = false;
                SetStateLocked(DeviceStates.OffDuty, null);
            }
        }
        if (changed)
        {
            _log.LogWarning(revoked ? "Device token rejected by server (revoked?). Tracking stopped." : "Device token accepted again.");
            Persist();
        }
    }

    public void UpdateClock(DateTimeOffset serverTime)
    {
        lock (_gate) UpdateClockLocked(serverTime);
    }

    /// <summary>Local clock corrected by the server offset (only when the difference is noticeable).</summary>
    public DateTimeOffset ToServerTime(DateTimeOffset local)
    {
        lock (_gate) return (local + _clockOffset).ToUniversalTime();
    }

    /// <summary>The pictures of all monitors come one after the other with one time: it is converted only once.</summary>
    public DateTimeOffset ShotTime(DateTimeOffset local)
    {
        lock (_gate)
        {
            if (_shot.Local != local) _shot = (local, ToServerTime(local));
            return _shot.Server;
        }
    }

    private (DateTimeOffset Local, DateTimeOffset Server) _shot;

    // ---- helpers --------------------------------------------------------------------------------------------
    private void SetStateLocked(string state, long? lockEventId)
    {
        if (state != _state) _log.LogInformation("State {Old} -> {New}", _state, state);
        _state = state;
        if (state == DeviceStates.Locked)
        {
            if (lockEventId is not null && lockEventId != _lockEventId)
            {
                _lockEventId = lockEventId;
                _lockStatus = "locked";
                _lockComment = null;
            }
        }
        else
        {
            ClearLockLocked();
        }
    }

    private void ClearLockLocked()
    {
        _lockEventId = null;
        _lockStatus = null;
        _lockComment = null;
        if (!_localCheck) _lockMessage = null; // keep the text while the server is still being asked
        _lockReasons = null;
        _lockError = null;
    }

    private void SetConfigLocked(AgentConfig config, string? version)
    {
        _config = config;
        _configVersion = version;
    }

    private void UpdateClockLocked(DateTimeOffset serverTime)
    {
        var offset = serverTime - DateTimeOffset.UtcNow;
        offset = Math.Abs(offset.TotalSeconds) > 30 ? offset : TimeSpan.Zero;
        // Kept for a start without network. Saved only when it really changed: this runs with every message.
        if ((offset - _clockOffset).Duration() > TimeSpan.FromSeconds(30) || (offset == TimeSpan.Zero) != (_clockOffset == TimeSpan.Zero))
            _store.Set("clock_offset_ms", offset == TimeSpan.Zero ? null : ((long)offset.TotalMilliseconds).ToString());
        _clockOffset = offset;
    }

    private void Persist()
    {
        lock (_gate)
        {
            _store.Set("state", _state);
            _store.Set("lock_event_id", _lockEventId?.ToString());
            _store.Set("lock_status", _lockStatus);
            _store.Set("lock_message", _lockMessage);
            _store.SetJson("config", _config);
            _store.Set("config_version", _configVersion);
            _store.Set("local_check", _localCheck ? "1" : null);
            _store.Set("revoked", _revoked ? "1" : null); // a restart without network must not lock it again
        }
        Changed?.Invoke();
    }
}
