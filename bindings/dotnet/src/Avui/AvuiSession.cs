// Terminal session handle. Release is idempotent and restores the prior
// terminal state before returning (AVUI-REL-011/012); Dispose releases (if
// needed) and destroys the handle exactly once.
using Avui.Native;

namespace Avui;

/// <summary>An owned terminal session acquired through a runtime.</summary>
public sealed class AvuiSession : System.IDisposable
{
    private readonly AvuiRuntime _runtime;
    private SessionHandle _handle;

    internal AvuiSession(AvuiRuntime runtime, SessionHandle handle)
    {
        _runtime = runtime;
        _handle = handle;
    }

    /// <summary>
    /// Releases the terminal, restoring the prior terminal state before
    /// returning. Idempotent; the handle stays valid for Dispose.
    /// </summary>
    public void Release()
    {
        if (!_handle.IsInvalid && !_handle.IsClosed)
        {
            NativeMethods.avui_session_release(_handle);
        }
    }

    public void Dispose()
    {
        _handle.Dispose();
        _runtime.Detach(this);
    }
}
