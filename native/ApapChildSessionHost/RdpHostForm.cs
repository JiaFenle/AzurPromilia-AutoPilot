using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.CSharp.RuntimeBinder;

namespace Apap.ChildSession;

internal sealed class RdpHostForm : Form
{
    private const int ToolWindow = 0x80, AppWindow = 0x40000, NoActivate = 0x08000000;
    private const int ExStyleIndex = -20;
    private static readonly Point HiddenLocation = new(-32000, -32000);
    private static readonly Guid EventInterface = new("336D5562-EFA8-482E-8CB3-C5C0FC7A7DB6");
    private Rectangle _previewBounds = new(80, 80, 1280, 760);
    private readonly HashSet<string> _rejectedCredentials = [];
    private readonly Panel _toolbar;
    private readonly Panel _hostPanel;
    private readonly Label _modeLabel;
    private readonly Button _toggleReadOnlyButton;
    private readonly Button _topMostButton;
    private RdpControl? _control;
    private Task _taskbarUpdate = Task.CompletedTask;
    private int _styleGeneration;
    private bool _hideQueued;
    private bool _preview;
    private bool _readOnly;
    private RdpCredentials.Login? _login;

    internal bool PreviewVisible => _preview && Visible;
    internal bool PreviewReadOnly => _readOnly;
    internal bool RdpConnected { get; private set; }
    internal bool RdpLoginComplete { get; private set; }
    internal bool InitialSocketFailure { get; private set; }
    internal static bool CanRetry(int reason, bool connected, bool loggedIn) =>
        reason == 516 && !connected && !loggedIn;
    internal string? ConnectionFailure { get; private set; }
    internal event Action<string>? Dropped;
    internal event Action? PreviewHidden;
    internal event Action<bool>? ReadOnlyChanged;
    internal event Action<string>? Warning;

    internal RdpHostForm()
    {
        Text = "APAP — Windows 子会话预览";
        StartPosition = FormStartPosition.Manual;
        Bounds = new(HiddenLocation, _previewBounds.Size);
        ShowInTaskbar = false;
        Opacity = 0;

        _hostPanel = new Panel
        {
            Dock = DockStyle.Fill,
            BackColor = Color.Black
        };

        _toolbar = new Panel
        {
            Dock = DockStyle.Top,
            Height = 32,
            Visible = false,
            Padding = new Padding(10, 4, 8, 4),
            BackColor = Color.FromArgb(24, 34, 42)
        };

        _modeLabel = new Label
        {
            Dock = DockStyle.Fill,
            AutoEllipsis = true,
            ForeColor = Color.FromArgb(228, 238, 245),
            TextAlign = ContentAlignment.MiddleLeft,
            Font = new Font("Microsoft YaHei UI", 8.5f, FontStyle.Regular)
        };

        _toggleReadOnlyButton = CreateToolbarButton("允许操作", 88);
        _toggleReadOnlyButton.Click += (_, _) =>
        {
            _readOnly = !_readOnly;
            ApplyReadOnlyState();
            ReadOnlyChanged?.Invoke(_readOnly);
        };

        _topMostButton = CreateToolbarButton("置顶", 64);
        _topMostButton.Click += (_, _) =>
        {
            TopMost = !TopMost;
            UpdateToolbarVisuals();
        };

        _toolbar.Controls.Add(_modeLabel);
        _toolbar.Controls.Add(_toggleReadOnlyButton);
        _toolbar.Controls.Add(_topMostButton);

        Controls.Add(_hostPanel);
        Controls.Add(_toolbar);

        Deactivate += (_, _) => ReleaseFocus();
    }

    private static Button CreateToolbarButton(string text, int width)
    {
        var button = new Button
        {
            Text = text,
            Dock = DockStyle.Right,
            Width = width,
            FlatStyle = FlatStyle.Flat,
            ForeColor = Color.White,
            BackColor = Color.FromArgb(46, 62, 74),
            TabStop = false,
            Cursor = Cursors.Hand,
            Font = new Font("Microsoft YaHei UI", 8.5f, FontStyle.Regular),
            Margin = new Padding(6, 0, 0, 0)
        };
        button.FlatAppearance.BorderSize = 1;
        button.FlatAppearance.BorderColor = Color.FromArgb(78, 98, 114);
        return button;
    }

    protected override bool ShowWithoutActivation => !_preview;

    protected override CreateParams CreateParams
    {
        get
        {
            var parameters = base.CreateParams;
            parameters.ExStyle = (int)ComputePreviewExStyle(parameters.ExStyle, _preview);
            return parameters;
        }
    }

    internal static nint ComputePreviewExStyle(nint style, bool visible) =>
        visible ? (style & ~(ToolWindow | NoActivate)) | AppWindow
                : (style & ~AppWindow) | ToolWindow | NoActivate;

    internal RdpCredentials.Login? EnsureCredentials() => RdpCredentials.Get(_rejectedCredentials);

    internal sealed record Profile(string Clsid, bool LateChildMode);
    internal const string Client9 = "{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}";
    internal static Profile[] Profiles(string primary, bool hasClient9, Profile? preferred = null)
    {
        var options = new List<Profile> { new(primary, false) };
        if (hasClient9) options.Add(new(Client9, true));
        options.Add(new(primary, true));
        return options.Distinct().OrderByDescending(x => x == preferred).ToArray();
    }

    internal static Profile[] AvailableProfiles(Profile? preferred)
    {
        using var key = Microsoft.Win32.Registry.ClassesRoot.OpenSubKey($@"CLSID\{Client9}\InprocServer32");
        return Profiles(ResolveClsid(), key != null, preferred);
    }

    internal void Connect(int width, int height, bool preview, RdpCredentials.Login login, bool readOnly,
        Profile profile, bool retry)
    {
        Disconnect(keepPreview: retry);
        ConnectionFailure = null;
        InitialSocketFailure = false;
        try { RdpCredentials.TrustLocalCertificate(); }
        catch (Exception ex) when (ex is System.Security.Cryptography.CryptographicException or InvalidOperationException
            or UnauthorizedAccessException)
        {
            Warning?.Invoke(ex.Message);
        }

        if (!retry) SetPreview(preview, readOnly);
        // Allow ActiveX initialization before applying the input gate after Connect.
        _hostPanel.Enabled = true;
        if (!Visible) Show();
        ApplyPreviewStyle();
        var control = new RdpControl(profile.Clsid) { Dock = DockStyle.Fill };
        _control = control;
        var initialize = (ISupportInitialize)control;
        initialize.BeginInit();
        _hostPanel.Controls.Add(control);
        initialize.EndInit();
        control.CreateControl();

        object ocx = control.Ocx;
        ComEventsHelper.Combine(ocx, EventInterface, 2, (Action)(() => { if (_control == control) { RdpConnected = true; } }));
        ComEventsHelper.Combine(ocx, EventInterface, 3, (Action)(() => { if (_control != control) return; RdpLoginComplete = true; SaveLogin(); }));
        ComEventsHelper.Combine(ocx, EventInterface, 4, (Action<int>)(reason =>
        {
            if (_control != control || ConnectionFailure != null) return;
            InitialSocketFailure = CanRetry(reason, RdpConnected, RdpLoginComplete);
            int? extended = null;
            try { extended = (int)((dynamic)ocx).ExtendedDisconnectReason; }
            catch (Exception ex) when (ex is COMException or RuntimeBinderException or InvalidOperationException) { }
            ReportFailure($"RDP disconnected (reason {reason}). extended={extended?.ToString() ?? "unknown"}, connected={RdpConnected}, login={RdpLoginComplete}"
                + (reason == 516 ? " 本机子会话连接失败，请检查远程桌面服务及本地监听状态。首次启用后可重启电脑再试。" : ""),
                rejectCredential: reason != 516);
        }));
        ComEventsHelper.Combine(ocx, EventInterface, 10, (Action<int>)(code => { if (_control == control && ConnectionFailure == null) ReportFailure($"RDP fatal error ({code})."); }));
        _login = login;

        object childMode = true;
        var settings = (IRdpExtendedSettings)ocx;
        if (!profile.LateChildMode) settings.SetProperty("ConnectToChildSession", ref childMode);
        dynamic rdp = ocx;
        rdp.Server = "localhost";
        rdp.DesktopWidth = width;
        rdp.DesktopHeight = height;
        rdp.ColorDepth = 32;
        int separator = login.User.IndexOf('\\');
        if (separator > 0) rdp.Domain = login.User[..separator];
        rdp.UserName = separator > 0 ? login.User[(separator + 1)..] : login.User;
        rdp.AdvancedSettings2.ClearTextPassword = login.Password;

        Configure(() => rdp.SecuredSettings2.KeyboardHookMode = 0,
            () => rdp.SecuredSettings.KeyboardHookMode = 0, "KeyboardHookMode");
        ConfigureAdvanced(ocx, a => a.EnableWindowsKey = 0, "EnableWindowsKey");
        ConfigureAdvanced(ocx, a => a.GrabFocusOnConnect = false, "GrabFocusOnConnect");
        ConfigureAdvanced(ocx, a => a.allowBackgroundInput = 0, "allowBackgroundInput");
        ConfigureAdvanced(ocx, a => a.DisplayConnectionBar = false, "DisplayConnectionBar");
        ConfigureAdvanced(ocx, a => a.PinConnectionBar = false, "PinConnectionBar");
        ConfigureAdvanced(ocx, a => a.SmartSizing = true, "SmartSizing");
        // Skip wallpaper, full-window drag, menu animation and themes in this RDP connection.
        ConfigureAdvanced(ocx, a => a.PerformanceFlags = 0x0F, "PerformanceFlags");
        ConfigureAdvanced(ocx, a => a.RedirectDrives = false, "RedirectDrives");
        ConfigureAdvanced(ocx, a => a.RedirectPrinters = false, "RedirectPrinters");
        ConfigureAdvanced(ocx, a => a.EnableCredSspSupport = true, "EnableCredSspSupport");
        ConfigureAdvanced(ocx, a => a.AuthenticationLevel = 2u, "AuthenticationLevel");
        EnableCredentialSaving(ocx);
        if (profile.LateChildMode) settings.SetProperty("ConnectToChildSession", ref childMode);
        rdp.Connect();
        ApplyReadOnlyState();
    }

    private void ConfigureAdvanced(object rdp, Action<dynamic> write, string setting)
    {
        dynamic client = rdp;
        Configure(() => write(client.AdvancedSettings9), () => write(client.AdvancedSettings2), setting);
    }

    private void Configure(Action primary, Action fallback, string setting)
    {
        try { primary(); }
        catch (Exception ex) when (ex is COMException or RuntimeBinderException)
        {
            try { fallback(); }
            catch (Exception retry) when (retry is COMException or RuntimeBinderException)
            { Warning?.Invoke($"RDP could not apply {setting}: {retry.Message}"); }
        }
    }

    private unsafe void EnableCredentialSaving(object ocx)
    {
        var iid = new Guid("F50FA8AA-1C7D-4F59-B15C-A90CACAE1FCB");
        IntPtr unknown = Marshal.GetIUnknownForObject(ocx);
        try
        {
            int status = Marshal.QueryInterface(unknown, in iid, out IntPtr settings);
            if (status != 0)
            {
                Warning?.Invoke($"RDP credential saving interface unavailable (0x{status:X8}).");
                return;
            }
            try
            {
                const int AllowCredentialSavingSlot = 45; // IMsRdpClientNonScriptable4 property setter.
                var method = (delegate* unmanaged[Stdcall]<IntPtr, short, int>)
                    Marshal.ReadIntPtr(Marshal.ReadIntPtr(settings), AllowCredentialSavingSlot * IntPtr.Size);
                status = method(settings, -1);
                if (status < 0) Warning?.Invoke($"RDP credential saving could not be enabled (0x{status:X8}).");
            }
            finally { Marshal.Release(settings); }
        }
        finally { Marshal.Release(unknown); }
    }

    private void SaveLogin()
    {
        var login = _login;
        _login = null;
        if (login is not { Save: true }) return;
        try { RdpCredentials.Save(login); }
        catch (Win32Exception ex) { Warning?.Invoke($"Could not save APAP credentials: {ex.Message}"); }
    }

    private void ReportFailure(string message, bool rejectCredential = true)
    {
        if (_control is null) return;
        if (rejectCredential && _login?.Source is { } source) _rejectedCredentials.Add(source);
        _login = null;
        RdpConnected = false;
        RdpLoginComplete = false;
        ConnectionFailure = message;
        // Defer UI changes until after returning from the ActiveX connection point.
        var sourceControl = _control;
        BeginInvoke(() =>
        {
            if (_control == sourceControl && ConnectionFailure == message) Dropped?.Invoke(message);
        });
    }

    internal void Disconnect(bool keepPreview = false)
    {
        if (_control is { } control)
        {
            _control = null;
            try
            {
                dynamic rdp = control.Ocx;
                if ((short)rdp.Connected != 0) rdp.Disconnect();
            }
            catch (Exception ex) when (ex is COMException or InvalidOperationException or RuntimeBinderException)
            {
                Warning?.Invoke($"RDP disconnect: {ex.Message}");
            }
            finally
            {
                _hostPanel.Controls.Remove(control);
                control.Dispose();
            }
        }
        _login = null;
        RdpConnected = false;
        RdpLoginComplete = false;
        if (keepPreview) return;
        TopMost = false;
        SetPreview(false, readOnly: false);
    }

    internal static bool AcceptInput(bool visible, bool readOnly) => visible && !readOnly;

    internal void SetPreview(bool visible, bool? readOnly = null)
    {
        bool changing = _preview != visible;
        if (_preview && !visible && WindowState == FormWindowState.Normal)
            _previewBounds = Bounds;
        _preview = visible;
        if (readOnly.HasValue) _readOnly = readOnly.Value;
        if (!visible)
        {
            if (TopMost) TopMost = false;
            Opacity = 0;
        }
        ApplyReadOnlyState();
        _toolbar.Visible = visible;
        if (!changing) return;
        WindowState = FormWindowState.Normal;
        Bounds = visible ? _previewBounds : new Rectangle(HiddenLocation, _previewBounds.Size);
        if (visible && !Visible) Show();
        ApplyPreviewStyle();
        if (visible)
        {
            Opacity = 1;
            if (!_readOnly) Activate();
        }
    }

    private void ApplyReadOnlyState()
    {
        bool enabled = AcceptInput(_preview, _readOnly);
        if (!enabled) ReleaseFocus();
        _hostPanel.Enabled = enabled;
        if (_control is not null) _control.Enabled = enabled;
        UpdateToolbarVisuals();
    }

    private void UpdateToolbarVisuals()
    {
        Text = _readOnly
            ? "APAP — Windows 子会话预览（只读 · 不可点击）"
            : "APAP — Windows 子会话预览（可操作）";
        _toolbar.BackColor = _readOnly
            ? Color.FromArgb(20, 42, 46)
            : Color.FromArgb(46, 36, 22);
        _modeLabel.Text = _readOnly
            ? "只读模式：仅观看画面，已锁定键鼠输入（防误触游戏）"
            : "可操作模式：鼠标与键盘输入将发送到子会话";
        _toggleReadOnlyButton.Text = _readOnly ? "允许操作" : "切回只读";
        _topMostButton.Text = TopMost ? "取消置顶" : "置顶";
    }

    private void ReleaseFocus()
    {
        if (_control is not { IsDisposed: false } control) return;
        if (control.Capture) control.Capture = false;
        if (ActiveControl == control || control.ContainsFocus) ActiveControl = null;
    }

    private void ApplyPreviewStyle()
    {
        if (!IsHandleCreated) return;
        nint style = GetWindowLongPtr(Handle, ExStyleIndex);
        nint next = ComputePreviewExStyle(style, _preview);
        if (style != next) SetWindowLongPtr(Handle, ExStyleIndex, next);
        const uint FrameChangedNoActivate = 0x20 | 0x10 | 0x02 | 0x01;
        SetWindowPos(Handle, _preview ? IntPtr.Zero : new IntPtr(1), 0, 0, 0, 0,
            FrameChangedNoActivate | (_preview ? 0x04u : 0)); // HWND_BOTTOM for the hidden window.
        // Explorer can be busy building Task View. Never wait on shell COM
        // from the window thread, especially inside WM_SYSCOMMAND.
        var window = Handle;
        var show = _preview;
        int generation = Interlocked.Increment(ref _styleGeneration);
        _taskbarUpdate = _taskbarUpdate.ContinueWith(_ =>
        {
            if (generation != Volatile.Read(ref _styleGeneration)) return;
            ITaskbarList? tabs = null;
            try
            {
                var type = Type.GetTypeFromCLSID(new Guid("56FDF344-FD6D-11D0-958A-006097C9A090"))!;
                tabs = (ITaskbarList)Activator.CreateInstance(type)!;
                tabs.HrInit();
                if (generation != Volatile.Read(ref _styleGeneration)) return;
                if (show) tabs.AddTab(window);
                else tabs.DeleteTab(window);
            }
            catch (COMException) { /* Explorer may be restarting. */ }
            finally { if (tabs is not null) Marshal.ReleaseComObject(tabs); }
        }, TaskScheduler.Default);
    }

    protected override void WndProc(ref Message message)
    {
        if (!_preview && message.Msg == 0x0021) // WM_MOUSEACTIVATE
        {
            message.Result = new IntPtr(4); // MA_NOACTIVATEANDEAT
            return;
        }
        if (!_preview && message.Msg == 0x0086) message.WParam = IntPtr.Zero; // WM_NCACTIVATE
        if (message.Msg == 0x0112 && ((long)message.WParam & 0xFFF0) == 0xF020) // SC_MINIMIZE
        {
            if (_preview && !_hideQueued)
            {
                _hideQueued = true;
                int generation = _styleGeneration;
                BeginInvoke(() =>
                {
                    _hideQueued = false;
                    if (!IsDisposed && _preview && generation == _styleGeneration) HidePreview();
                });
            }
            return;
        }
        base.WndProc(ref message);
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            HidePreview();
        }
        base.OnFormClosing(e);
    }

    private void HidePreview()
    {
        SetPreview(false);
        PreviewHidden?.Invoke();
    }

    protected override void Dispose(bool disposing)
    {
        Interlocked.Increment(ref _styleGeneration);
        base.Dispose(disposing);
    }

    private static string ResolveClsid()
    {
        for (int version = 12; version >= 10; version--)
            {
            using var key = Microsoft.Win32.Registry.ClassesRoot.OpenSubKey($@"MsTscAx.MsTscAx.{version}\CLSID");
            if (key?.GetValue(null) is string value && Guid.TryParse(value, out Guid clsid))
                return clsid.ToString("B");
        }
        return Client9;
    }

    private sealed class RdpControl(string clsid) : AxHost(clsid)
    {
        public object Ocx => GetOcx() ?? throw new InvalidOperationException("RDP ActiveX is unavailable.");
    }

    [ComImport, Guid("302D8188-0052-4807-806A-362B628F9AC5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IRdpExtendedSettings
    {
        void SetProperty([MarshalAs(UnmanagedType.BStr)] string name, [In] ref object value);
    }

    [ComImport, Guid("56FDF342-FD6D-11D0-958A-006097C9A090"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ITaskbarList
    {
        void HrInit();
        void AddTab(IntPtr window);
        void DeleteTab(IntPtr window);
    }

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")]
    private static extern nint GetWindowLongPtr(IntPtr window, int index);
    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")]
    private static extern nint SetWindowLongPtr(IntPtr window, int index, nint value);
    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, uint flags);
}
