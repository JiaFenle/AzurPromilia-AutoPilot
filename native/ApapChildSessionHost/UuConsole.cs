using System.Diagnostics;
using System.Runtime.InteropServices;
using System.ServiceProcess;

namespace Apap.ChildSession;

// Opt-in only. A UU service restart interrupts phone connections. Never touch
// an existing child desktop or restart anything after the game has launched.
internal static class UuConsole
{
    [DllImport("kernel32.dll")]
    private static extern uint WTSGetActiveConsoleSessionId();

    private static bool ServerIn(uint session)
    {
        if (session == uint.MaxValue) return false;
        Process[] servers;
        try { servers = Process.GetProcessesByName("GameViewerServer"); }
        catch (Exception) { return false; }
        try { return servers.Length == 1 && servers[0].SessionId == session; }
        catch (Exception) { return false; }
        finally { foreach (var p in servers) p.Dispose(); }
    }

    internal static bool EnabledForNewSession()
    {
        string marker = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                    "APAP", "uu-keep-console.enabled");
        if (!File.Exists(marker) || EnvironmentService.TryGetChildSessionId().HasValue) return false;
        using var self = Process.GetCurrentProcess();
        return self.SessionId == WTSGetActiveConsoleSessionId() && ServerIn((uint)self.SessionId);
    }

    internal static async Task<bool> MovedToChild(uint id, CancellationToken token)
    {
        for (int i = 0; i < 16; i++)
        {
            await Task.Delay(500, token);
            if (id != WTSGetActiveConsoleSessionId() && ServerIn(id)) return true;
        }
        return false;
    }

    internal static async Task Restore(uint id, CancellationToken token)
    {
        using var self = Process.GetCurrentProcess();
        uint main = (uint)self.SessionId;
        for (int i = 0; i < 20 && !EnvironmentService.IsDisconnected(id); i++)
            await Task.Delay(250, token);
        await Task.Delay(1500, token);
        if (ServerIn(main)) return;
        if (main != WTSGetActiveConsoleSessionId() || !EnvironmentService.IsDisconnected(id)
            || !ServerIn(id) || EnvironmentService.TryGetChildSessionId() != id)
        {
            Program.Log("warning", "UU session changed; skipping service restart.");
            return;
        }
        try
        {
            using var service = new ServiceController("GameViewerService");
            if (service.Status != ServiceControllerStatus.Running || !service.CanStop) return;
            token.ThrowIfCancellationRequested();
            Program.Log("info", "UU console recovery: restarting GameViewerService once.");
            // Once the stop is requested, finish restoring service even if APAP is cancelled.
            try
            {
                service.Stop(false);
                service.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(12));
            }
            finally
            {
                service.Refresh();
                if (service.Status == ServiceControllerStatus.StopPending)
                    service.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(8));
                if (service.Status == ServiceControllerStatus.Stopped) service.Start();
            }
            service.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(6));
            for (int i = 0; i < 20 && !ServerIn(main); i++) await Task.Delay(400, token);
            await Task.Delay(2000, token);
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            Program.Log("warning", $"UU recovery failed: {ex.Message}");
        }
        Report();
    }

    internal static void Report()
    {
        uint main = WTSGetActiveConsoleSessionId();
        if (ServerIn(main)) Program.Log("info", $"UU server in console #{main}.");
        else Program.Log("warning", "UU server not confirmed on console.");
    }
}
