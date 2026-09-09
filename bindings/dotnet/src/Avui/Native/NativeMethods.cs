// P/Invoke surface of the avui_c stable C ABI (ABI major 1,
// cpp/include/avui/c/*.h, manifest cpp/abi/avui_c_abi.json).
//
// AVUI_C_CALL is empty on every supported 64-bit target; CallingConvention.Cdecl
// matches it everywhere (including Win64, which has a single convention).
// Every string crosses the boundary as pointer+length UTF-8 (AVUI-ABI-004);
// nothing here uses CharSet or NUL-terminated marshalling.
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

namespace Avui.Native;

internal static class NativeMethods
{
    internal const string LibraryName = "avui_c";

    static NativeMethods()
    {
        NativeLibrary.SetDllImportResolver(typeof(NativeMethods).Assembly, Resolve);
    }

    private static IntPtr Resolve(string libraryName, Assembly assembly, DllImportSearchPath? searchPath)
    {
        if (libraryName != LibraryName)
        {
            return IntPtr.Zero;
        }

        foreach (string candidate in Candidates())
        {
            if (File.Exists(candidate) && NativeLibrary.TryLoad(candidate, out IntPtr handle))
            {
                return handle;
            }
        }

        return IntPtr.Zero; // fall back to the default platform probing
    }

    private static System.Collections.Generic.IEnumerable<string> Candidates()
    {
        string[] names =
            { "libavui_c.so", "avui_c.dll", "libavui_c.dylib", "libavui_c.so.1" };
        string? direct = Environment.GetEnvironmentVariable("AVUI_NATIVE_LIBRARY");
        if (!string.IsNullOrEmpty(direct))
        {
            yield return direct;
        }

        string? dir = Environment.GetEnvironmentVariable("AVUI_NATIVE_DIR");
        if (!string.IsNullOrEmpty(dir))
        {
            foreach (string name in names)
            {
                yield return Path.Combine(dir, name);
            }
        }

        foreach (string name in names)
        {
            yield return Path.Combine(AppContext.BaseDirectory, name);
        }
    }

    // --- version.h ---

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern uint avui_abi_version();

    // --- error.h ---

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern IntPtr avui_alloc(UIntPtr size);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_free(IntPtr ptr);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_error_clear(ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_error_copy(ref AvuiErrorNative src, ref AvuiErrorNative dst);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_error_free_contents(ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern uint avui_error_cause_count(ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_error_cause(ref AvuiErrorNative err, uint index,
        ref AvuiErrorCauseNative cause);

    // --- runtime.h: runtime lifecycle ---

    // `opts` is a pinned pointer to AvuiRuntimeOptionsNative or IntPtr.Zero.
    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_runtime_create(IntPtr opts, out RuntimeHandle rt,
        ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_runtime_destroy(IntPtr rt);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_runtime_app_id_copy(RuntimeHandle rt, out IntPtr outPtr,
        out UIntPtr outLen, ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_runtime_request_shutdown(RuntimeHandle rt, IntPtr reason,
        UIntPtr reasonLen, ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_runtime_drain(RuntimeHandle rt, uint maxMessages,
        out uint outDrained, ref AvuiErrorNative err);

    // --- runtime.h: application handle ---

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_runtime_app(RuntimeHandle rt, out AppHandle app,
        ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_app_destroy(IntPtr app);

    // --- runtime.h: event subscriptions ---

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_on_event(AppHandle app, IntPtr pattern, UIntPtr patternLen,
        IntPtr fn, IntPtr userData, ref AvuiErrorNative err);

    // `subscription` is a pinned pointer to AvuiEventSubscriptionNative.
    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_on_event_ex(AppHandle app, IntPtr subscription,
        out ulong outId, ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_off_event(AppHandle app, IntPtr fn, IntPtr userData,
        ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_app_emit_event(AppHandle app, IntPtr eventUtf8,
        UIntPtr eventLen, ref AvuiErrorNative err);

    // --- runtime.h: terminal session ---

    // `opts` is a pinned pointer to AvuiTerminalOptionsNative or IntPtr.Zero.
    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int avui_terminal_acquire(RuntimeHandle rt, IntPtr opts,
        out SessionHandle session, ref AvuiErrorNative err);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_session_release(SessionHandle s);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void avui_session_destroy(IntPtr s);
}
