using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.ServiceProcess;
using Microsoft.Win32;

namespace Apap.ChildSession;

internal sealed record EnvironmentStatus(
    [property: System.Text.Json.Serialization.JsonPropertyName("is_windows_64bit")] bool IsWindows64bit, bool IsSystemSupported, string OsDisplayName, bool IsChildSessionsEnabled,
    bool IsTermServiceRunning, bool IsScheduleServiceRunning, bool IsRdpHardwareGpuEnabled,
    uint? ActiveChildSessionId, bool IsReady, string[] Diagnostics);

internal sealed record RepairResult(bool Ok, string Message);

internal static class EnvironmentService
{
    private const string Policy = @"SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services";
    private const string GpuValue = "bEnumerateHWBeforeSW";

    public static EnvironmentStatus CheckEnvironment()
    {
        using var os = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion");
        using var policy = Registry.LocalMachine.OpenSubKey(Policy);
        var version = Environment.OSVersion.Version;
        string edition = os?.GetValue("EditionID") as string ?? "";
        string name = os?.GetValue("ProductName") as string ?? "Windows";
        if (version.Build >= 22000 && name.StartsWith("Windows 10", StringComparison.Ordinal))
            name = "Windows 11" + name[10..];
        bool x64 = Environment.Is64BitOperatingSystem;
        bool editionAllowsRdp = SLGetWindowsInformationDWORD(
            "TerminalServices-RemoteConnectionManager-AllowRemoteConnections", out uint allowed) == 0
            ? allowed != 0
            : !new[] { "Core", "Home", "Starter", "Cloud" }.Any(
                prefix => edition.StartsWith(prefix, StringComparison.OrdinalIgnoreCase));
        bool supported = x64 && version >= new Version(6, 2) && editionAllowsRdp
            && policy?.GetValue("fDenyTSConnections") is not 1;

        var diagnostics = new List<string>();
        bool Check(bool condition, string message)
        {
            if (!condition) diagnostics.Add(message);
            return condition;
        }

        Check(supported, "Windows version, edition, or Remote Desktop policy does not support child sessions.");
        bool enabled = Check(WTSIsChildSessionsEnabled(out bool value) && value, "Windows child sessions are disabled.");
        bool term = Check(IsRunning("TermService"), "Remote Desktop Services (TermService) is not running.");
        bool schedule = Check(IsRunning("Schedule"), "Task Scheduler (Schedule) is not running.");
        bool gpu = Check(policy?.GetValue(GpuValue) is 1, "Remote Desktop hardware GPU policy is not enabled.");
        return new(x64, supported, $"{name} (build {version.Build})", enabled, term, schedule, gpu,
            TryGetChildSessionId(), supported && enabled && term && schedule, diagnostics.ToArray());
    }

    public static uint? TryGetChildSessionId() =>
        WTSGetChildSessionId(out uint id) && id is > 0 and < uint.MaxValue ? id : null;

    public static bool TryLogoffSession(uint sessionId, bool wait = false) =>
        WTSLogoffSession(IntPtr.Zero, sessionId, wait);

    [StructLayout(LayoutKind.Sequential)]
    private struct SessionInfo
    {
        public uint Id;
        public IntPtr Name;
        public int State;
    }

    [DllImport("wtsapi32.dll", SetLastError = true)]
    private static extern bool WTSEnumerateSessionsW(IntPtr server, int reserved, int version, out IntPtr buffer, out int count);
    [DllImport("wtsapi32.dll")]
    private static extern void WTSFreeMemory(IntPtr buffer);

    internal static bool IsDisconnected(uint id)
    {
        if (!WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out var buffer, out int count)) return false;
        try
        {
            for (int i = 0; i < count; i++)
            {
                var row = Marshal.PtrToStructure<SessionInfo>(buffer + i * Marshal.SizeOf<SessionInfo>());
                if (row.Id == id) return row.State == 4; // WTSDisconnected
            }
            return false;
        }
        finally { WTSFreeMemory(buffer); }
    }

    // Counts all WTS listeners, not proof that a specific child endpoint is usable.
    internal static string ListenerStatus()
    {
        if (!WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out var buffer, out int count))
            return $"unknown(win32={Marshal.GetLastWin32Error()})";
        try
        {
            int listeners = 0;
            for (int i = 0; i < count; i++)
                if (Marshal.PtrToStructure<SessionInfo>(buffer + i * Marshal.SizeOf<SessionInfo>()).State == 6) // WTSListen
                    listeners++;
            return listeners.ToString();
        }
        finally { WTSFreeMemory(buffer); }
    }

    public static bool IsAdministrator()
    {
        using var identity = WindowsIdentity.GetCurrent();
        return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
    }

    public static RepairResult RepairInProcess()
    {
        var errors = new List<string>();
        void Apply(Action repair)
        {
            try { repair(); }
            catch (Exception ex) { errors.Add(ex.Message); }
        }

        Apply(() => EnsureRunning("TermService", "demand"));
        Apply(() => EnsureRunning("Schedule", "auto"));
        Apply(() =>
        {
            if (!WTSEnableChildSessions(true))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Could not enable Windows child sessions.");
        });
        Apply(() =>
        {
            using var policy = Registry.LocalMachine.CreateSubKey(Policy);
            policy.SetValue(GpuValue, 1, RegistryValueKind.DWord);
        });
        return errors.Count == 0
            ? new(true, "Child Session environment repaired.")
            : new(false, string.Join(" ", errors));
    }

    public static async Task<RepairResult> RepairWithElevationAsync(string currentExe, CancellationToken cancellation)
    {
        if (IsAdministrator()) return await Task.Run(RepairInProcess, cancellation);
        return await WorkerProcess.RunElevatedAsync<RepairResult>(currentExe, ["--repair-env-worker"], cancellation);
    }

    private static bool IsRunning(string name)
    {
        try
        {
            using var service = new ServiceController(name);
            return service.Status == ServiceControllerStatus.Running;
        }
        catch (InvalidOperationException) { return false; }
    }

    private static void EnsureRunning(string name, string startMode)
    {
        using var service = new ServiceController(name);
        if (service.StartType == ServiceStartMode.Disabled)
        {
            using var sc = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "sc.exe"))
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                ArgumentList = { "config", name, "start=", startMode }
            }) ?? throw new InvalidOperationException($"Could not configure {name}.");
            if (!sc.WaitForExit(10000) || sc.ExitCode != 0)
                throw new InvalidOperationException($"Could not configure {name}.");
        }

        if (service.Status == ServiceControllerStatus.StopPending)
            service.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(10));
        if (service.Status == ServiceControllerStatus.Stopped)
            service.Start();
        service.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(15));
    }

    [DllImport("slc.dll", CharSet = CharSet.Unicode)]
    private static extern int SLGetWindowsInformationDWORD(string name, out uint value);
    [DllImport("wtsapi32.dll", SetLastError = true)]
    private static extern bool WTSEnableChildSessions(bool enable);
    [DllImport("wtsapi32.dll")]
    private static extern bool WTSIsChildSessionsEnabled(out bool enabled);
    [DllImport("wtsapi32.dll")]
    private static extern bool WTSGetChildSessionId(out uint sessionId);
    [DllImport("wtsapi32.dll", SetLastError = true)]
    private static extern bool WTSLogoffSession(IntPtr server, uint sessionId, bool wait);
}
