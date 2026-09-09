// Structured error projection (Schema 12.1, AVUI-ABI-007/008). A bare status
// integer is never the only error channel: every non-OK status is thrown as
// an AvuiException carrying a deep-copied snapshot of the avui_error_t.
using System;
using System.Collections.Generic;
using Avui.Native;

namespace Avui;

/// <summary>One entry of the sanitized cause chain, outermost cause first.</summary>
public sealed class AvuiErrorCause
{
    internal AvuiErrorCause(string type, string message)
    {
        Type = type;
        Message = message;
    }

    public string Type { get; }
    public string Message { get; }
}

/// <summary>
/// Structured failure of an avui_c call. The strings are deep-copied through
/// avui_error_copy at throw time, so the snapshot outlives later calls on the
/// throwing thread.
/// </summary>
public class AvuiException : Exception
{
    internal AvuiException(AvuiStatus status, int code, string codeString,
        AvuiErrorCategory category, bool retryable, bool fatal, string message,
        string? contextJson, IReadOnlyList<AvuiErrorCause> causes)
        : base($"{codeString}: {message}")
    {
        Status = status;
        Code = code;
        CodeString = codeString;
        Category = category;
        Retryable = retryable;
        Fatal = fatal;
        ContextJson = contextJson;
        Causes = causes;
    }

    /// <summary>The raw avui_status of the failed call.</summary>
    public AvuiStatus Status { get; }
    /// <summary>Stable string-mapped numeric code (FNV-1a of CodeString); 0 when no error.</summary>
    public int Code { get; }
    /// <summary>Authoritative dotted code text (for example "abi.invalid_utf8").</summary>
    public string CodeString { get; }
    public AvuiErrorCategory Category { get; }
    /// <summary>True when the failure may succeed after correction.</summary>
    public bool Retryable { get; }
    /// <summary>True when the failure is fatal-classified (AVUI_STATUS_FATAL class).</summary>
    public bool Fatal { get; }
    /// <summary>Optional JSON context object; null when absent.</summary>
    public string? ContextJson { get; }
    /// <summary>Sanitized cause chain, outermost cause first.</summary>
    public IReadOnlyList<AvuiErrorCause> Causes { get; }
}

/// <summary>Thrown when the loaded avui_c library reports an incompatible ABI major.</summary>
public sealed class AvuiAbiMismatchException : AvuiException
{
    internal AvuiAbiMismatchException(uint packed)
        : base(AvuiStatus.Fatal, 0, "abi.version_mismatch", AvuiErrorCategory.Runtime,
            false, true,
            $"loaded avui_c reports ABI {packed >> 16}.{packed & 0xFFFF}; " +
            $"this binding requires major {AvuiAbi.ExpectedMajor}",
            null, Array.Empty<AvuiErrorCause>())
    {
        PackedVersion = packed;
    }

    public uint PackedVersion { get; }
}

internal static class ErrorCheck
{
    // Runs a fallible entry point and throws a structured snapshot on non-OK.
    internal static void ThrowOnFailure(int status, ref AvuiErrorNative err)
    {
        if (status == (int)AvuiStatus.Ok)
        {
            return;
        }

        // Deep-copy into caller-owned storage so the snapshot is stable no
        // matter what runs later on this thread; fall back to the borrowed
        // projection when the copy itself cannot allocate.
        AvuiErrorNative owned = AvuiErrorNative.Create();
        bool ownedOk = NativeMethods.avui_error_copy(ref err, ref owned) == (int)AvuiStatus.Ok;
        try
        {
            throw Build(status, ref (ownedOk ? ref owned : ref err));
        }
        finally
        {
            if (ownedOk)
            {
                NativeMethods.avui_error_free_contents(ref owned);
            }
        }
    }

    private static AvuiException Build(int status, ref AvuiErrorNative err)
    {
        string message = Utf8Buffer.ToString(err.Message, err.MessageLen);
        string codeString = Utf8Buffer.ToString(err.CodeString, err.CodeStringLen);
        string context = Utf8Buffer.ToString(err.ContextJson, err.ContextJsonLen);
        string? contextJson = err.ContextJson == IntPtr.Zero ? null : context;

        var causes = new List<AvuiErrorCause>();
        uint count = NativeMethods.avui_error_cause_count(ref err);
        for (uint i = 0; i < count; i++)
        {
            AvuiErrorCauseNative cause = AvuiErrorCauseNative.Create();
            if (NativeMethods.avui_error_cause(ref err, i, ref cause) != (int)AvuiStatus.Ok)
            {
                break;
            }

            causes.Add(new AvuiErrorCause(
                Utf8Buffer.ToString(cause.Type, cause.TypeLen),
                Utf8Buffer.ToString(cause.Message, cause.MessageLen)));
        }

        return new AvuiException((AvuiStatus)status, err.Code, codeString,
            (AvuiErrorCategory)err.Category, err.Retryable != 0, err.Fatal != 0,
            message, contextJson, causes);
    }
}
