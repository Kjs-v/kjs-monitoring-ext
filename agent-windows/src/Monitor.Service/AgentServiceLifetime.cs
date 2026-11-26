using System.ServiceProcess;
using Microsoft.Extensions.Hosting.WindowsServices;
using Microsoft.Extensions.Options;
using Monitor.Service.Workers;

namespace Monitor.Service;

/// <summary>Windows service lifetime that also receives power (sleep/resume) and session (logon) events.</summary>
public sealed class AgentServiceLifetime : WindowsServiceLifetime
{
    private readonly IServiceProvider _services;

    public AgentServiceLifetime(
        IHostEnvironment environment,
        IHostApplicationLifetime applicationLifetime,
        ILoggerFactory loggerFactory,
        IOptions<HostOptions> optionsAccessor,
        IOptions<WindowsServiceLifetimeOptions> windowsServiceOptionsAccessor,
        IServiceProvider services)
        : base(environment, applicationLifetime, loggerFactory, optionsAccessor, windowsServiceOptionsAccessor)
    {
        _services = services;
        CanHandlePowerEvent = true;
        CanHandleSessionChangeEvent = true;
        CanShutdown = true;
    }

    protected override bool OnPowerEvent(PowerBroadcastStatus powerStatus)
    {
        var gaps = _services.GetService<GapWorker>();
        switch (powerStatus)
        {
            case PowerBroadcastStatus.Suspend:
                gaps?.OnSuspend();
                break;
            case PowerBroadcastStatus.ResumeAutomatic:
            case PowerBroadcastStatus.ResumeSuspend:
            case PowerBroadcastStatus.ResumeCritical:
                gaps?.OnResume();
                _services.GetService<Signals>()?.TrayCheck.Set();
                break;
        }
        return true;
    }

    protected override void OnSessionChange(SessionChangeDescription changeDescription)
    {
        if (changeDescription.Reason is SessionChangeReason.SessionLogon or SessionChangeReason.ConsoleConnect
            or SessionChangeReason.SessionUnlock or SessionChangeReason.RemoteConnect)
            _services.GetService<Signals>()?.TrayCheck.Set();
        base.OnSessionChange(changeDescription);
    }
}
