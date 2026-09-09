// SafeHandle ownership of the opaque avui_c handles (AVUI-ABI-002/003).
// Each handle is destroyed exactly once by the paired destroy entry point;
// the destroy functions are NULL-safe and never propagate. The GC finalizer
// is a backstop only — the public wrappers implement deterministic Dispose.
using System;
using System.Runtime.InteropServices;

namespace Avui.Native;

internal sealed class RuntimeHandle : SafeHandle
{
    // GCHandle of the log-sink state, rooted for the runtime's lifetime.
    // Freed inside ReleaseHandle so the finalizer path cannot leak it: once
    // avui_runtime_destroy returns, no log invocation can ever run again.
    internal GCHandle LogState;

    public RuntimeHandle() : base(IntPtr.Zero, ownsHandle: true)
    {
    }

    public override bool IsInvalid => handle == IntPtr.Zero;

    protected override bool ReleaseHandle()
    {
        NativeMethods.avui_runtime_destroy(handle);
        if (LogState.IsAllocated)
        {
            LogState.Free();
        }

        return true;
    }
}

internal sealed class AppHandle : SafeHandle
{
    public AppHandle() : base(IntPtr.Zero, ownsHandle: true)
    {
    }

    public override bool IsInvalid => handle == IntPtr.Zero;

    protected override bool ReleaseHandle()
    {
        NativeMethods.avui_app_destroy(handle);
        return true;
    }
}

internal sealed class SessionHandle : SafeHandle
{
    public SessionHandle() : base(IntPtr.Zero, ownsHandle: true)
    {
    }

    public override bool IsInvalid => handle == IntPtr.Zero;

    protected override bool ReleaseHandle()
    {
        NativeMethods.avui_session_destroy(handle);
        return true;
    }
}
