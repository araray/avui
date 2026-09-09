// Callback trampolines (AVUI-ABI-005). A single static native thunk per
// signature is rooted for the process lifetime; the per-registration state
// is a GCHandle passed as user_data, freed only after the matching
// unregister/destroy has returned — at which point the ABI guarantees no
// callback is in flight or will ever run again.
//
// Containment: a managed exception never escapes a reverse P/Invoke; the
// thunks capture it on the state object instead.
using System;
using System.Runtime.InteropServices;

namespace Avui.Native;

internal sealed class EventCallbackState
{
    public required Action<string> Handler;
    public volatile Exception? Error;
}

internal sealed class LogSinkState
{
    public required Action<AvuiLogLevel, string> Handler;
    public volatile Exception? Error;
}

internal static class CallbackThunks
{
    internal static readonly AvuiEventFnNative EventThunk = OnEvent;
    internal static readonly IntPtr EventThunkPtr =
        Marshal.GetFunctionPointerForDelegate(EventThunk);

    internal static readonly AvuiLogFnNative LogThunk = OnLog;
    internal static readonly IntPtr LogThunkPtr =
        Marshal.GetFunctionPointerForDelegate(LogThunk);

    private static void OnEvent(IntPtr userData, IntPtr eventUtf8, UIntPtr eventLen)
    {
        object? target = GCHandle.FromIntPtr(userData).Target;
        if (target is not EventCallbackState state)
        {
            return;
        }

        try
        {
            state.Handler(Utf8Buffer.ToString(eventUtf8, eventLen));
        }
        catch (Exception ex)
        {
            state.Error = ex;
        }
    }

    private static void OnLog(IntPtr userData, int level, IntPtr message, UIntPtr messageLen)
    {
        object? target = GCHandle.FromIntPtr(userData).Target;
        if (target is not LogSinkState state)
        {
            return;
        }

        try
        {
            state.Handler((AvuiLogLevel)level, Utf8Buffer.ToString(message, messageLen));
        }
        catch (Exception ex)
        {
            state.Error = ex;
        }
    }
}
