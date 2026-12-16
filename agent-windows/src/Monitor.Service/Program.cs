using Microsoft.Extensions.Hosting.WindowsServices;
using Monitor.Core;
using Monitor.Core.Logging;
using Monitor.Core.Storage;
using Monitor.Service;
using Monitor.Service.Workers;

var builder = Host.CreateApplicationBuilder(args);
var isService = WindowsServiceHelpers.IsWindowsService();

builder.Services.AddWindowsService(o => o.ServiceName = AgentPaths.ServiceName);
if (isService) builder.Services.AddSingleton<IHostLifetime, AgentServiceLifetime>();
builder.Services.Configure<HostOptions>(o =>
{
    // A crashed worker stops the process; Windows service recovery restarts it.
    o.BackgroundServiceExceptionBehavior = BackgroundServiceExceptionBehavior.StopHost;
    o.ShutdownTimeout = TimeSpan.FromSeconds(10);
});

builder.Logging.ClearProviders();
builder.Logging.AddProvider(new FileLoggerProvider(AgentPaths.LogsDir, "service"));
if (!isService) builder.Logging.AddSimpleConsole(o => { o.SingleLine = true; o.TimestampFormat = "HH:mm:ss "; });

builder.Services.AddSingleton(sp => new LocalStore(AgentPaths.DatabaseFile, AgentPaths.ShotsDir, sp.GetRequiredService<ILogger<LocalStore>>()));
builder.Services.AddSingleton(_ => new TokenStore(AgentPaths.TokenFile));
builder.Services.AddSingleton<Signals>();
builder.Services.AddSingleton<AgentRuntime>();
builder.Services.AddSingleton<GapWorker>();
builder.Services.AddSingleton<OpenItemQueue>();
builder.Services.AddSingleton<TrayHub>();

builder.Services.AddHostedService(sp => sp.GetRequiredService<GapWorker>());
builder.Services.AddHostedService(sp => sp.GetRequiredService<TrayHub>());
builder.Services.AddHostedService<ConnectionWorker>();
builder.Services.AddHostedService<HeartbeatWorker>();
builder.Services.AddHostedService<UploadWorker>();
builder.Services.AddHostedService<ProcessWatcher>();
if (isService) builder.Services.AddHostedService<TrayWatchdog>();

var host = builder.Build();
var startLog = host.Services.GetRequiredService<ILogger<AgentRuntime>>();
startLog.LogInformation("Monitor agent {Version} starting (data: {Dir}, service: {IsService})", AgentInfo.Version, AgentPaths.DataDir, isService);

// Run() disposes the host, so collect what is needed afterwards now.
var workers = host.Services.GetServices<IHostedService>().OfType<BackgroundService>().ToList();
var serviceBase = host.Services.GetService<IHostLifetime>() as System.ServiceProcess.ServiceBase;
host.Services.GetRequiredService<IHostApplicationLifetime>().ApplicationStopping.Register(() =>
{
    var faulted = Faulted(workers);
    if (faulted.Count == 0) return;
    startLog.LogCritical("A worker crashed ({Workers}): stopping with exit code 1 so the service is restarted", string.Join(", ", faulted));
    // The SCM only runs the recovery actions for a stop it is told was a failure (sc failureflag 1).
    if (serviceBase is not null) serviceBase.ExitCode = 1;
});
host.Run();
if (Faulted(workers).Count > 0) Environment.Exit(1);

static List<string> Faulted(List<BackgroundService> workers) =>
    [.. workers.Where(w => w.ExecuteTask is { IsFaulted: true }).Select(w => w.GetType().Name)];
