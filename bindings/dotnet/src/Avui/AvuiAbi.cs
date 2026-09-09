// ABI version probing (AVUI-ABI-009). The ABI is versioned as a packed
// major << 16 | minor; within a major every change is additive, so this
// binding (built against major 1) works with any 1.x library.
using Avui.Native;

namespace Avui;

/// <summary>Version contract of the loaded avui_c library.</summary>
public static class AvuiAbi
{
    /// <summary>ABI major this binding was built against.</summary>
    public const int ExpectedMajor = 1;

    /// <summary>Packed ABI version of the loaded library: major &lt;&lt; 16 | minor.</summary>
    public static uint PackedVersion => NativeMethods.avui_abi_version();

    public static int Major => (int)(PackedVersion >> 16);

    public static int Minor => (int)(PackedVersion & 0xFFFF);

    /// <summary>True when the loaded library's major matches this binding.</summary>
    public static bool IsCompatible => Major == ExpectedMajor;

    internal static void EnsureCompatible()
    {
        if (!IsCompatible)
        {
            throw new AvuiAbiMismatchException(PackedVersion);
        }
    }
}
