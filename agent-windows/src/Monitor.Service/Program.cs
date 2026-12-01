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

builder.Services.AddSingleton(_ => new LocalStore(AgentPaths.DatabaseFile, AgentPaths.ShotsDir));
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
host.Services.GetRequiredService<ILogger<AgentRuntime>>()
    .LogInformation("Monitor agent {Version} starting (data: {Dir}, service: {IsService})", AgentInfo.Version, AgentPaths.DataDir, isService);
host.Run();
