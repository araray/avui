// Runtime wrapper: creation is side-effect-free (AVUI-CPP-017); Dispose is
// deterministic and child-before-parent (sessions, then apps, then the
// runtime), matching the ownership contract of the C ABI.
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Avui.Native;

namespace Avui;

/// <summary>
/// An owned avui runtime. Dispose destroys sessions first, then app handles,
/// then the runtime itself; disposing twice is safe. Finalizers are a
/// backstop only — call Dispose (or use) deterministically.
/// </summary>
public sealed class AvuiRuntime : IDisposable
{
    private readonly object _sync = new();
    private readonly List<AvuiSession> _sessions = new();
    private readonly List<AvuiApp> _apps = new();
    private RuntimeHandle _handle;

    private AvuiRuntime(RuntimeHandle handle)
    {
        _handle = handle;
    }

    /// <summary>Creates a runtime. Null options select every documented default.</summary>
    public static AvuiRuntime Create(RuntimeOptions? options = null)
    {
        AvuiAbi.EnsureCompatible();

        AvuiErrorNative err = AvuiErrorNative.Create();
        if (options is null)
        {
            int status = NativeMethods.avui_runtime_create(IntPtr.Zero, out RuntimeHandle handle,
                ref err);
            ErrorCheck.ThrowOnFailure(status, ref err);
            return new AvuiRuntime(handle);
        }

        GCHandle stateHandle = default;
        IntPtr logSink = IntPtr.Zero;
        IntPtr logUserData = IntPtr.Zero;
        if (options.LogSink is not null)
        {
            var state = new LogSinkState { Handler = options.LogSink };
            stateHandle = GCHandle.Alloc(state);
            logSink = CallbackThunks.LogThunkPtr;
            logUserData = GCHandle.ToIntPtr(stateHandle);
        }

        using var appId = new Utf8Buffer(options.AppId);
        var native = new AvuiRuntimeOptionsNative
        {
            Size = (uint)Marshal.SizeOf<AvuiRuntimeOptionsNative>(),
            AppId = appId.Ptr,
            AppIdLen = appId.Length,
            WorkerThreads = options.WorkerThreads,
            WorkerQueueCapacity = options.WorkerQueueCapacity,
            MaxBackendEventsPerCycle = options.MaxBackendEventsPerCycle,
            MaxIdleWaitMs = options.MaxIdleWaitMs,
            LogSink = logSink,
            LogUserData = logUserData,
        };

        using var pinned = new PinnedStruct<AvuiRuntimeOptionsNative>(ref native);
        int result = NativeMethods.avui_runtime_create(pinned.Ptr, out RuntimeHandle rt, ref err);
        if (result != (int)AvuiStatus.Ok)
        {
            if (stateHandle.IsAllocated)
            {
                stateHandle.Free();
            }

            ErrorCheck.ThrowOnFailure(result, ref err);
        }

        rt.LogState = stateHandle; // released by RuntimeHandle.ReleaseHandle
        return new AvuiRuntime(rt);
    }

    /// <summary>The runtime's application id (UTF-8, embedded NULs preserved).</summary>
    public string AppId
    {
        get
        {
            AvuiErrorNative err = AvuiErrorNative.Create();
            int status = NativeMethods.avui_runtime_app_id_copy(_handle, out IntPtr ptr,
                out UIntPtr len, ref err);
            ErrorCheck.ThrowOnFailure(status, ref err);
            try
            {
                return Utf8Buffer.ToString(ptr, len);
            }
            finally
            {
                NativeMethods.avui_free(ptr);
            }
        }
    }

    /// <summary>Thread-safe shutdown request entering the emergency queue lane.</summary>
    public void RequestShutdown(string? reason = null)
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        using var buffer = new Utf8Buffer(reason);
        int status = NativeMethods.avui_runtime_request_shutdown(_handle, buffer.Ptr,
            buffer.Length, ref err);
        ErrorCheck.ThrowOnFailure(status, ref err);
    }

    /// <summary>
    /// Host-driven queue drain for runtimes without an active run loop. Up to
    /// maxMessages queued messages run on the calling thread, which stands in
    /// as the UI thread for UI-thread callbacks. Returns the drained count.
    /// Must not run concurrently with a run loop or another drain.
    /// </summary>
    public uint Drain(uint maxMessages = uint.MaxValue)
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        int status = NativeMethods.avui_runtime_drain(_handle, maxMessages, out uint drained,
            ref err);
        ErrorCheck.ThrowOnFailure(status, ref err);
        return drained;
    }

    /// <summary>Borrows the runtime's canonical application as an owned app handle.</summary>
    public AvuiApp App()
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        int status = NativeMethods.avui_runtime_app(_handle, out AppHandle app, ref err);
        ErrorCheck.ThrowOnFailure(status, ref err);
        var result = new AvuiApp(this, app);
        lock (_sync)
        {
            _apps.Add(result);
        }

        return result;
    }

    /// <summary>
    /// Acquires the terminal (or the headless backend when requested) and binds
    /// the calling thread as the UI writer. A second acquisition on a busy
    /// runtime throws with code "terminal.already_acquired".
    /// </summary>
    public AvuiSession AcquireTerminal(TerminalOptions? options = null)
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        SessionHandle session;
        int status;
        if (options is null)
        {
            status = NativeMethods.avui_terminal_acquire(_handle, IntPtr.Zero, out session,
                ref err);
        }
        else
        {
            AvuiTerminalOptionsNative native = options.ToNative();
            using var pinned = new PinnedStruct<AvuiTerminalOptionsNative>(ref native);
            status = NativeMethods.avui_terminal_acquire(_handle, pinned.Ptr, out session,
                ref err);
        }

        ErrorCheck.ThrowOnFailure(status, ref err);
        var result = new AvuiSession(this, session);
        lock (_sync)
        {
            _sessions.Add(result);
        }

        return result;
    }

    public void Dispose()
    {
        AvuiSession[] sessions;
        AvuiApp[] apps;
        lock (_sync)
        {
            sessions = _sessions.ToArray();
            apps = _apps.ToArray();
            _sessions.Clear();
            _apps.Clear();
        }

        foreach (AvuiSession session in sessions)
        {
            session.Dispose();
        }

        foreach (AvuiApp app in apps)
        {
            app.Dispose();
        }

        lock (_sync)
        {
            _handle.Dispose();
        }
    }

    internal RuntimeHandle Handle => _handle;

    internal void Detach(AvuiSession session)
    {
        lock (_sync)
        {
            _sessions.Remove(session);
        }
    }

    internal void Detach(AvuiApp app)
    {
        lock (_sync)
        {
            _apps.Remove(app);
        }
    }
}
