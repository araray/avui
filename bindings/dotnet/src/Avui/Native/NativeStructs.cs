// Native projections of the avui_c size-versioned structs (AVUI-ABI-006).
// Layout matches cpp/include/avui/c/*.h exactly: every struct begins with an
// explicit `size` field that the callee uses to gate trailing fields.
using System;
using System.Runtime.InteropServices;

namespace Avui.Native;

[StructLayout(LayoutKind.Sequential)]
internal struct AvuiErrorNative
{
    public uint Size;
    public int Code;
    public int Category;
    public int Retryable;
    public IntPtr Message;
    public UIntPtr MessageLen;
    public IntPtr ContextJson;
    public UIntPtr ContextJsonLen;
    public int Fatal;
    public IntPtr CodeString;
    public UIntPtr CodeStringLen;
    public IntPtr InternalStore;

    internal static AvuiErrorNative Create() =>
        new() { Size = (uint)Marshal.SizeOf<AvuiErrorNative>() };
}

[StructLayout(LayoutKind.Sequential)]
internal struct AvuiErrorCauseNative
{
    public uint Size;
    public IntPtr Type;
    public UIntPtr TypeLen;
    public IntPtr Message;
    public UIntPtr MessageLen;

    internal static AvuiErrorCauseNative Create() =>
        new() { Size = (uint)Marshal.SizeOf<AvuiErrorCauseNative>() };
}

[StructLayout(LayoutKind.Sequential)]
internal struct AvuiRuntimeOptionsNative
{
    public uint Size;
    public IntPtr AppId;
    public UIntPtr AppIdLen;
    public uint WorkerThreads;
    public uint WorkerQueueCapacity;
    public uint MaxBackendEventsPerCycle;
    public long MaxIdleWaitMs;
    public IntPtr LogSink;
    public IntPtr LogUserData;
}

[StructLayout(LayoutKind.Sequential)]
internal struct AvuiTerminalOptionsNative
{
    public uint Size;
    public uint InputModeFlags;
    public uint MaxBackendEventsPerCycle;
    public long MaxIdleWaitMs;
    public uint UseHeadlessBackend;
    public uint HeadlessWidth;
    public uint HeadlessHeight;
}

[StructLayout(LayoutKind.Sequential)]
internal struct AvuiEventSubscriptionNative
{
    public uint Size;
    public IntPtr Pattern;
    public UIntPtr PatternLen;
    public IntPtr Fn;
    public IntPtr UserData;
    public int Thread;
}

[UnmanagedFunctionPointer(CallingConvention.Cdecl)]
internal delegate void AvuiEventFnNative(IntPtr userData, IntPtr eventUtf8, UIntPtr eventLen);

[UnmanagedFunctionPointer(CallingConvention.Cdecl)]
internal delegate void AvuiLogFnNative(IntPtr userData, int level, IntPtr message, UIntPtr messageLen);
