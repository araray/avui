// Application handle: owns its subscription registry only. Dispose
// unregisters every subscription and waits out any in-flight invocation
// before returning, so no callback runs after Dispose returns.
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Avui.Native;

namespace Avui;

/// <summary>An owned handle on the runtime's canonical application.</summary>
public sealed class AvuiApp : IDisposable
{
    private readonly object _sync = new();
    private readonly List<AvuiSubscription> _subscriptions = new();
    private readonly AvuiRuntime _runtime;
    private AppHandle _handle;

    internal AvuiApp(AvuiRuntime runtime, AppHandle handle)
    {
        _runtime = runtime;
        _handle = handle;
    }

    /// <summary>
    /// Subscribes to events on the runtime/UI thread. Pattern is an exact
    /// event name, a prefix pattern ending in ".*", or "*" for all events.
    /// The callback never runs after the returned subscription is disposed
    /// or this handle is disposed.
    /// </summary>
    public AvuiSubscription OnEvent(string pattern, Action<string> handler,
        CallbackThread thread = CallbackThread.UI)
    {
        ArgumentNullException.ThrowIfNull(pattern);
        ArgumentNullException.ThrowIfNull(handler);

        var state = new EventCallbackState { Handler = handler };
        GCHandle stateHandle = GCHandle.Alloc(state);
        AvuiErrorNative err = AvuiErrorNative.Create();
        using var patternBuffer = new Utf8Buffer(pattern);
        var native = new AvuiEventSubscriptionNative
        {
            Size = (uint)Marshal.SizeOf<AvuiEventSubscriptionNative>(),
            Pattern = patternBuffer.Ptr,
            PatternLen = patternBuffer.Length,
            Fn = CallbackThunks.EventThunkPtr,
            UserData = GCHandle.ToIntPtr(stateHandle),
            Thread = (int)thread,
        };

        int status;
        using (var pinned = new PinnedStruct<AvuiEventSubscriptionNative>(ref native))
        {
            status = NativeMethods.avui_on_event_ex(_handle, pinned.Ptr, out _, ref err);
        }

        if (status != (int)AvuiStatus.Ok)
        {
            stateHandle.Free();
            ErrorCheck.ThrowOnFailure(status, ref err);
        }

        var subscription = new AvuiSubscription(this, state, stateHandle);
        lock (_sync)
        {
            _subscriptions.Add(subscription);
        }

        return subscription;
    }

    /// <summary>
    /// Emits a host-originated event (UTF-8, embedded NULs preserved).
    /// Calling-thread subscribers run synchronously before return; UI-thread
    /// subscribers run when the runtime queue drains (see AvuiRuntime.Drain).
    /// </summary>
    public void EmitEvent(string eventName)
    {
        ArgumentNullException.ThrowIfNull(eventName);
        AvuiErrorNative err = AvuiErrorNative.Create();
        using var buffer = new Utf8Buffer(eventName);
        int status = NativeMethods.avui_app_emit_event(_handle, buffer.Ptr, buffer.Length,
            ref err);
        ErrorCheck.ThrowOnFailure(status, ref err);
    }

    // Test hook: emits pre-encoded bytes to exercise the native
    // abi.invalid_utf8 rejection path.
    internal void EmitEventBytes(byte[] utf8)
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        using var buffer = new Utf8Buffer(utf8);
        int status = NativeMethods.avui_app_emit_event(_handle, buffer.Ptr, buffer.Length,
            ref err);
        ErrorCheck.ThrowOnFailure(status, ref err);
    }

    public void Dispose()
    {
        AvuiSubscription[] subscriptions;
        lock (_sync)
        {
            subscriptions = _subscriptions.ToArray();
            _subscriptions.Clear();
        }

        // Destroy unregisters everything and waits out in-flight invocations;
        // only then may the per-subscription GCHandles be freed.
        _handle.Dispose();
        foreach (AvuiSubscription subscription in subscriptions)
        {
            subscription.MarkDisposedByOwner();
        }

        _runtime.Detach(this);
    }

    // Unregisters (fn, userData); after this returns no matching callback is
    // in flight or will ever run again, so the caller may free the GCHandle.
    internal void Unregister(IntPtr fn, IntPtr userData)
    {
        AvuiErrorNative err = AvuiErrorNative.Create();
        bool success = false;
        _handle.DangerousAddRef(ref success);
        try
        {
            int status = NativeMethods.avui_off_event(_handle, fn, userData, ref err);
            ErrorCheck.ThrowOnFailure(status, ref err);
        }
        finally
        {
            if (success)
            {
                _handle.DangerousRelease();
            }
        }
    }

    internal void Detach(AvuiSubscription subscription)
    {
        lock (_sync)
        {
            _subscriptions.Remove(subscription);
        }
    }
}

/// <summary>
/// An owned event subscription. Dispose unregisters it and blocks until no
/// invocation is in flight; the callback never runs after Dispose returns.
/// </summary>
public sealed class AvuiSubscription : IDisposable
{
    private readonly AvuiApp _app;
    private readonly EventCallbackState _state;
    private GCHandle _stateHandle;
    private bool _disposed;

    internal AvuiSubscription(AvuiApp app, EventCallbackState state, GCHandle stateHandle)
    {
        _app = app;
        _state = state;
        _stateHandle = stateHandle;
    }

    /// <summary>The first exception thrown by the callback, contained at the ABI boundary.</summary>
    public Exception? CallbackError => _state.Error;

    public void Dispose()
    {
        if (_disposed)
        {
            return; // already unregistered directly or via AvuiApp.Dispose
        }

        _disposed = true;
        _app.Unregister(CallbackThunks.EventThunkPtr, GCHandle.ToIntPtr(_stateHandle));
        MarkDisposedByOwner();
    }

    // The native side is already unregistered (app destroy); release roots.
    internal void MarkDisposedByOwner()
    {
        _disposed = true;
        _app.Detach(this);
        if (_stateHandle.IsAllocated)
        {
            _stateHandle.Free();
        }
    }
}
