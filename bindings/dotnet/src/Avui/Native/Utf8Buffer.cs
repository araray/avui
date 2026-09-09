// Length-bearing UTF-8 marshalling (AVUI-ABI-004). Strings cross the ABI as
// pointer+length buffers; embedded NUL bytes are preserved end to end.
// A null managed string maps to NULL+0 (documented default); an empty
// managed string maps to a non-NULL pointer with length 0, which the ABI
// reads as the empty string (NULL+0 would select defaults in some options).
using System;
using System.Runtime.InteropServices;
using System.Text;

namespace Avui.Native;

internal sealed class Utf8Buffer : IDisposable
{
    // Strict: unpaired surrogates in a managed string are a boundary contract
    // violation and throw EncoderFallbackException rather than being silently
    // replaced, mirroring the ABI's "never truncated or silently sanitized".
    private static readonly Encoding StrictUtf8 = new UTF8Encoding(false, true);
    private GCHandle _pin;

    public Utf8Buffer(string? value)
        : this(value is null ? null : StrictUtf8.GetBytes(value))
    {
    }

    // Raw byte form (internal): exercises the native abi.invalid_utf8 path.
    internal Utf8Buffer(byte[]? bytes)
    {
        if (bytes is null)
        {
            Ptr = IntPtr.Zero;
            Length = UIntPtr.Zero;
            return;
        }

        byte[] storage = bytes.Length == 0 ? new byte[1] : bytes;
        _pin = GCHandle.Alloc(storage, GCHandleType.Pinned);
        Ptr = _pin.AddrOfPinnedObject();
        Length = (UIntPtr)bytes.Length;
    }

    public IntPtr Ptr { get; }
    public UIntPtr Length { get; }

    public void Dispose()
    {
        if (_pin.IsAllocated)
        {
            _pin.Free();
        }
    }

    // Decodes exactly `length` bytes; embedded NULs survive in the string.
    internal static string ToString(IntPtr ptr, UIntPtr length)
    {
        if (ptr == IntPtr.Zero || length == UIntPtr.Zero)
        {
            return string.Empty;
        }

        return Marshal.PtrToStringUTF8(ptr, checked((int)length)) ?? string.Empty;
    }
}

// Pins a blittable struct for the duration of one native call.
internal sealed class PinnedStruct<T> : IDisposable where T : struct
{
    private GCHandle _pin;

    public PinnedStruct(ref T value)
    {
        _pin = GCHandle.Alloc(value, GCHandleType.Pinned);
        Ptr = _pin.AddrOfPinnedObject();
    }

    public IntPtr Ptr { get; }

    public void Dispose()
    {
        if (_pin.IsAllocated)
        {
            _pin.Free();
        }
    }
}
