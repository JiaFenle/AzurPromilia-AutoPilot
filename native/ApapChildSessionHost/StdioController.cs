using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace Apap.ChildSession;

internal sealed class StdioController(CancellationToken lifetime)
{
    private sealed record SessionState(string State, uint? SessionId, bool PreviewVisible, bool PreviewReadOnly);
    private readonly SemaphoreSlim _commands = new(1);
    private SessionState _state = new("disconnected", null, false, false);
    private StartupGuardLease? _guard;
    private RdpThread? _rdp;
    private bool _logoffOnExit;
    private int _width;
    private int _height;

    // The stdin reader must remain able to cancel while the command loop awaits RDP.
    private readonly System.Collections.Concurrent.ConcurrentDictionary<string, CancellationTokenSource> _requests = new();
    internal bool RouteCancellation(string line)
    {
        try
        {
            using var doc = JsonDocument.Parse(line);
            var cmd = doc.RootElement;
            string action = Required(cmd, "cmd");
            if (action == "cancel")
            {
                if (_requests.TryGetValue(Required(cmd, "target"), out var pending))
                    try { pending.Cancel(); } catch (ObjectDisposedException) { }
                return true;
            }
            if (action is "connect" or "launch")
            {
                var source = CancellationTokenSource.CreateLinkedTokenSource(lifetime);
                if (!_requests.TryAdd(Required(cmd, "id"), source)) source.Dispose();
            }
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException) { }
        return false;
    }

    internal async Task<bool> HandleAsync(string line)
    {
        await _commands.WaitAsync(lifetime);
        JsonElement? id = null;
        try
        {
            using var document = JsonDocument.Parse(line);
            var command = document.RootElement;
            if (command.TryGetProperty("id", out var requestId)) id = requestId.Clone();
            string action = Required(command, "cmd");
            var operation = id is { ValueKind: JsonValueKind.String } key &&
                _requests.TryGetValue(key.GetString()!, out var request) ? request.Token : lifetime;
            operation.ThrowIfCancellationRequested();
            object? data;
            switch (action)
            {
                case "check_env":
                    data = EnvironmentService.CheckEnvironment();
                    break;
                case "repair_env":
                    var repair = await EnvironmentService.RepairWithElevationAsync(Environment.ProcessPath!, lifetime);
                    data = EnvironmentService.CheckEnvironment();
                    Respond(id, repair.Ok, data, repair.Ok ? null : repair.Message);
                    if (repair.Ok) Program.Log("info", repair.Message);
                    return false;
                case "connect":
                    data = await ConnectAsync(command, operation);
                    break;
                case "disconnect":
                    data = await DisconnectAsync(Flag(command, "logoff"), "Disconnected.");
                    break;
                case "set_preview":
                    data = await SetPreviewAsync(Flag(command, "visible"), NullableFlag(command, "read_only"));
                    break;
                case "launch":
                    var launch = await SessionProcessLauncher.LaunchAsync(new(
                        command.GetProperty("session_id").GetUInt32(), Required(command, "exe"),
                        String(command, "args") ?? "", String(command, "cwd"), Flag(command, "no_window"),
                        Flag(command, "elevated")), operation);
                    if (!launch.Ok) Program.Log("error", $"Launch failed: {launch.Message}");
                    Respond(id, launch.Ok, new { launch.Pid, launch.Message }, launch.Ok ? null : launch.Message);
                    return false;
                case "status":
                    data = new
                    {
                        _state.State, _state.SessionId, _state.PreviewVisible, _state.PreviewReadOnly,
                        width = _width, height = _height, env = EnvironmentService.CheckEnvironment()
                    };
                    break;
                case "shutdown":
                    bool shutdownLogoff = Flag(command, "logoff", _logoffOnExit);
                    _logoffOnExit = shutdownLogoff;
                    await DisconnectAsync(shutdownLogoff, "Host shutting down.");
                    if (_rdp is not null)
                    {
                        using var stopping = new CancellationTokenSource(TimeSpan.FromSeconds(4));
                        await _rdp.StopAsync(stopping.Token);
                        _rdp = null;
                    }
                    Respond(id, true, null);
                    return true;
                default:
                    throw new ArgumentException($"Unknown command '{action}'.");
            }
            Respond(id, true, data);
        }
        catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { throw; }
        catch (Exception ex)
        {
            Respond(id, false, null, ex.Message);
            Program.Log("error", ex.Message);
        }
        finally
        {
            if (id is { ValueKind: JsonValueKind.String } key && _requests.TryRemove(key.GetString()!, out var source))
                source.Dispose();
            _commands.Release();
        }
        return false;
    }

    private RdpHostForm.Profile? _preferredProfile;

    // Stored values can only change the ordering of built-in profiles.
    private static class ProfileCache
    {
        private static string CachePath => Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "APAP", "rdp-profile.json");
        private static string Fingerprint => Environment.OSVersion.Version + "/" +
            FileVersionInfo.GetVersionInfo(Path.Combine(Environment.SystemDirectory, "mstscax.dll")).FileVersion;
        internal static RdpHostForm.Profile? Load()
        {
            try
            {
                if (!File.Exists(CachePath) || new FileInfo(CachePath).Length > 2048) return null;
                using var doc = JsonDocument.Parse(File.ReadAllBytes(CachePath));
                var value = doc.RootElement;
                if (value.GetProperty("system").GetString() == Fingerprint)
                    return new(value.GetProperty("clsid").GetString()!, value.GetProperty("late").GetBoolean());
            }
            catch (Exception ex) { Program.Log("warning", $"RDP profile ignored: {ex.GetType().Name}"); }
            return null;
        }
        internal static void Save(RdpHostForm.Profile profile)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(CachePath)!);
                string tmp = CachePath + "." + Guid.NewGuid().ToString("N") + ".tmp";
                try
                {
                    File.WriteAllBytes(tmp, JsonSerializer.SerializeToUtf8Bytes(new {
                        system = Fingerprint, clsid = profile.Clsid, late = profile.LateChildMode }));
                    File.Move(tmp, CachePath, true);
                }
                finally { File.Delete(tmp); }
            }
            catch (Exception ex) { Program.Log("warning", $"RDP profile not saved: {ex.GetType().Name}"); }
        }
    }

    private async Task<SessionState> ConnectAsync(JsonElement command, CancellationToken operation)
    {
        WorkerProcess.EnsureLaunchHostIntegrity();
        int width = Dimension(command, "width", 1920);
        int height = Dimension(command, "height", 1080);
        bool preview = Flag(command, "show_preview");
        bool readOnly = Flag(command, "read_only");
        bool logoff = Flag(command, "logoff_on_exit");
        bool suppress = Flag(command, "suppress_startup");
        if (_state.State == "connected")
        {
            if (_width != width || _height != height)
                throw new InvalidOperationException("Disconnect before changing the remote desktop size.");
            await SetPreviewAsync(preview, readOnly);
            _logoffOnExit = logoff;
            return _state;
        }

        _rdp ??= new RdpThread(form =>
        {
            form.Warning += message => Program.Log("warning", message);
            form.Dropped += message => _ = OnDroppedAsync(message);
            form.PreviewHidden += () => _ = OnPreviewHiddenAsync();
            form.ReadOnlyChanged += ro => _ = OnReadOnlyChangedAsync(ro);
        });
        _width = width;
        _height = height;
        _logoffOnExit = logoff;
        SetState(new("connecting", null, false, false), "Connecting to the Windows child session.");
        try
        {
            var login = await _rdp.InvokeAsync(form => form.EnsureCredentials(), operation)
                ?? throw new InvalidOperationException("Windows credential prompt was canceled.");
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(operation);
            deadline.CancelAfter(TimeSpan.FromSeconds(60));
            try
            {
                if (suppress)
                    _guard = await StartupGuardLease.BeginAsync(message => Program.Log("warning", message), deadline.Token);
                var profiles = RdpHostForm.AvailableProfiles(_preferredProfile ?? ProfileCache.Load());
                Program.Log("info", $"RDP OS={Environment.OSVersion.Version} runtime={Environment.Version} admin={EnvironmentService.IsAdministrator()}");
                foreach (string dll in new[] { "mstscax.dll", "termsrv.dll" })
                {
                    try
                    {
                        var version = FileVersionInfo.GetVersionInfo(Path.Combine(Environment.SystemDirectory, dll));
                        Program.Log("info", $"{dll}={version.FileMajorPart}.{version.FileMinorPart}.{version.FileBuildPart}.{version.FilePrivatePart}");
                    }
                    catch (Exception ex) { Program.Log("warning", $"{dll} version unavailable: {ex.GetType().Name}"); }
                }
                int attempt = 0;
                bool checkUu = UuConsole.EnabledForNewSession();
                uint? resumeSession = null;
                async Task StartAttempt()
                {
                    var profile = profiles[attempt];
                    Program.Log("info", $"RDP attempt={attempt+1}/{profiles.Length} clsid={profile.Clsid} lateChildMode={profile.LateChildMode}");
                    await _rdp.InvokeAsync(form =>
                    {
                        deadline.Token.ThrowIfCancellationRequested();
                        form.Connect(width, height, preview, login, readOnly, profile, attempt > 0);
                        return true;
                    }, deadline.Token);
                }
                await StartAttempt();
                bool waitingDesktopLogged = false;
                while (true)
                {
                    var (connected, loginComplete, failure, visible, actualReadOnly) = await _rdp.InvokeAsync(
                        form => (form.RdpConnected, form.RdpLoginComplete, form.ConnectionFailure, form.PreviewVisible, form.PreviewReadOnly), deadline.Token);
                    if (failure is not null)
                    {
                        bool initial = await _rdp.InvokeAsync(form => form.InitialSocketFailure, deadline.Token);
                        if (initial)
                        {
                            var env = EnvironmentService.CheckEnvironment();
                            failure += $" WTS listeners={EnvironmentService.ListenerStatus()}";
                            Program.Log("info", $"{failure} attempt={attempt+1}, TermService={env.IsTermServiceRunning}, childEnabled={env.IsChildSessionsEnabled}, childExists={env.ActiveChildSessionId.HasValue}");
                            if (attempt + 1 < profiles.Length && env.IsTermServiceRunning && env.IsChildSessionsEnabled && !env.ActiveChildSessionId.HasValue)
                            {
                                await Task.Delay(800, deadline.Token);
                                if (!EnvironmentService.TryGetChildSessionId().HasValue)
                                {
                                    attempt++;
                                    await StartAttempt();
                                    continue;
                                }
                            }
                        }
                        throw new InvalidOperationException(failure);
                    }
                    if (connected && EnvironmentService.TryGetChildSessionId() is uint session)
                    {
                        if (loginComplete || SessionProcessLauncher.HasInteractiveDesktop(session))
                        {
                            if (resumeSession.HasValue && resumeSession != session)
                                throw new InvalidOperationException("UU reconnect returned another child session.");
                            if (checkUu)
                            {
                                checkUu = false;
                                if (await UuConsole.MovedToChild(session, deadline.Token))
                                {
                                    resumeSession = session;
                                    Program.Log("info", $"UU moved to child #{session}; temporarily detaching RDP.");
                                    await _rdp.InvokeAsync(form => { form.Disconnect(keepPreview: true); return true; }, deadline.Token);
                                    await UuConsole.Restore(session, deadline.Token);
                                    deadline.Token.ThrowIfCancellationRequested();
                                    await StartAttempt();
                                    continue;
                                }
                            }
                            if (resumeSession.HasValue) UuConsole.Report();
                            _preferredProfile = profiles[attempt];
                            ProfileCache.Save(_preferredProfile);
                            SetState(new("connected", session, visible, actualReadOnly), "Windows child session connected.");
                            return _state;
                        }
                        if (!waitingDesktopLogged)
                        {
                            waitingDesktopLogged = true;
                            Program.Log("info", $"Child session #{session} connected; waiting for desktop logon...");
                        }
                    }
                    await Task.Delay(150, deadline.Token);
                }
            }
            catch (OperationCanceledException) when (!operation.IsCancellationRequested)
            {
                throw new TimeoutException("The child session did not connect within 60 seconds.");
            }
        }
        catch (Exception ex)
        {
            try { await DisconnectAsync(lifetime.IsCancellationRequested && logoff, ex.Message); }
            catch (Exception cleanup) { Program.Log("warning", cleanup.Message); }
            throw;
        }
    }

    private async Task<object> SetPreviewAsync(bool visible, bool? readOnly = null)
    {
        if (_state.State != "connected" || _rdp is null)
        {
            if (visible) throw new InvalidOperationException("Connect the child session before showing its preview.");
            return new { preview_visible = false, preview_read_only = false };
        }

        var (actualVisible, actualReadOnly) = await _rdp.InvokeAsync(
            form => { form.SetPreview(visible, readOnly); return (form.PreviewVisible, form.PreviewReadOnly); }, lifetime);
        string msg = !actualVisible
            ? "Preview hidden."
            : actualReadOnly ? "Preview shown (read-only)." : "Preview shown (interactive).";
        SetState(_state with { PreviewVisible = actualVisible, PreviewReadOnly = actualReadOnly }, msg);
        return new { preview_visible = actualVisible, preview_read_only = actualReadOnly };
    }

    private async Task OnReadOnlyChangedAsync(bool readOnly)
    {
        await _commands.WaitAsync();
        try
        {
            if (_state.State == "connected" && _rdp is not null)
            {
                var (visible, actualReadOnly) = await _rdp.InvokeAsync(
                    form => (form.PreviewVisible, form.PreviewReadOnly), lifetime);
                SetState(_state with { PreviewVisible = visible, PreviewReadOnly = actualReadOnly },
                    actualReadOnly ? "Preview switched to read-only." : "Preview switched to interactive.");
            }
        }
        catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { }
        catch (Exception ex) { Program.Log("warning", ex.Message); }
        finally { _commands.Release(); }
    }

    private async Task OnPreviewHiddenAsync()
    {
        await _commands.WaitAsync();
        try
        {
            if (_state.PreviewVisible && _rdp is not null)
            {
                bool visible = await _rdp.InvokeAsync(form => form.PreviewVisible, lifetime);
                if (!visible) SetState(_state with { PreviewVisible = false }, "Preview hidden.");
            }
        }
        catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { }
        catch (Exception ex) { Program.Log("warning", ex.Message); }
        finally { _commands.Release(); }
    }

    private async Task OnDroppedAsync(string message)
    {
        if (_state.State == "connected")
            Program.Write(new { type = "event", @event = "transport_lost", message });
        await _commands.WaitAsync();
        try
        {
            if (_state.State == "connected" && _rdp is not null &&
                await _rdp.InvokeAsync(form => form.ConnectionFailure == message, lifetime))
                await DisconnectAsync(false, message);
        }
        catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { }
        catch (Exception ex) { Program.Log("warning", ex.Message); }
        finally { _commands.Release(); }
    }

    private async Task<SessionState> DisconnectAsync(bool logoff, string message)
    {
        uint? session = _state.SessionId;
        if (logoff && session is null && EnvironmentService.TryGetChildSessionId() == _lastSession)
            session = _lastSession;
        if (logoff && session is null && _state.State == "connecting")
            session = EnvironmentService.TryGetChildSessionId();

        var errors = new List<string>();
        try
        {
            if (_guard is not null) await _guard.RestoreAsync();
            _guard = null;
        }
        catch (Exception ex) { errors.Add($"Startup restoration: {ex.Message}"); }

        if (_rdp is not null && _state.State != "disconnected")
        {
            try
            {
                using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(3));
                await _rdp.InvokeAsync(form => { form.Disconnect(); return true; }, timeout.Token);
            }
            catch (Exception ex) { errors.Add($"RDP disconnect: {ex.Message}"); }
        }

        if (logoff && session is uint id)
        {
            bool accepted = EnvironmentService.TryLogoffSession(id);
            int error = Marshal.GetLastWin32Error();
            if (!accepted && EnvironmentService.TryGetChildSessionId() == id)
                errors.Add($"Child session logoff failed: {new Win32Exception(error).Message}");
            else
            {
                var elapsed = Stopwatch.StartNew();
                while (EnvironmentService.TryGetChildSessionId() == id && elapsed.Elapsed < TimeSpan.FromSeconds(10))
                    await Task.Delay(100);
                if (EnvironmentService.TryGetChildSessionId() == id)
                    errors.Add("Child session logoff has not completed.");
            }
        }
        if (session.HasValue && (!logoff || errors.Count != 0))
            _lastSession = session;
        else if (logoff && errors.Count == 0)
            _lastSession = null;
        SetState(new("disconnected", null, false, false), message);
        if (errors.Count != 0) throw new InvalidOperationException(string.Join(" ", errors));
        return _state;
    }

    private uint? _lastSession;

    internal async Task CleanupAsync()
    {
        try { await DisconnectAsync(_logoffOnExit, "Host stopped."); }
        catch (Exception ex) { Program.Log("warning", ex.Message); }
        if (_rdp is null) return;
        try
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(4));
            await _rdp.StopAsync(timeout.Token);
        }
        catch (Exception ex) { Program.Log("warning", $"RDP thread cleanup: {ex.Message}"); }
    }

    private void SetState(SessionState state, string message)
    {
        if (state == _state) return;
        _state = state;
        Program.Write(new { type = "event", @event = "state_changed", state.State, state.SessionId, state.PreviewVisible, state.PreviewReadOnly, message });
    }

    private static void Respond(JsonElement? id, bool ok, object? data, string? message = null)
    {
        if (message is not null) Program.Write(new { type = "response", id, ok, data, message });
        else if (data is not null) Program.Write(new { type = "response", id, ok, data });
        else Program.Write(new { type = "response", id, ok });
    }

    private static bool Flag(JsonElement command, string name, bool fallback = false) =>
        command.TryGetProperty(name, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? value.GetBoolean()
            : fallback;

    private static bool? NullableFlag(JsonElement command, string name) =>
        command.TryGetProperty(name, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? value.GetBoolean()
            : null;

    private static string? String(JsonElement command, string name) =>
        command.TryGetProperty(name, out var value) ? value.GetString() : null;

    private static string Required(JsonElement command, string name) =>
        String(command, name) is { Length: > 0 } value ? value : throw new ArgumentException($"'{name}' is required.");

    private static int Dimension(JsonElement command, string name, int fallback)
    {
        int value = command.TryGetProperty(name, out var property) ? property.GetInt32() : fallback;
        if (value is < 200 or > 8192) throw new ArgumentOutOfRangeException(name);
        return value;
    }
}
