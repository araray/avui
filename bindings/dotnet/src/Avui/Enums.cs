// Managed projections of the avui_c enums (manifest cpp/abi/avui_c_abi.json).
using System;

namespace Avui;

/// <summary>Status returned by every fallible avui_c entry point (avui_status).</summary>
public enum AvuiStatus
{
    /// <summary>Success.</summary>
    Ok = 0,
    /// <summary>Domain/runtime failure; a structured error projection was filled.</summary>
    Error = 1,
    /// <summary>Boundary contract violation (bad size, invalid UTF-8, null out pointer).</summary>
    InvalidArgument = 2,
    /// <summary>Unrecoverable failure; only destroy/release remains meaningful.</summary>
    Fatal = 3,
}

/// <summary>Closed category set of the Schema 12.1 error projection.</summary>
public enum AvuiErrorCategory
{
    Runtime = 0,
    Config = 1,
    Protocol = 2,
    Io = 3,
    Capability = 4,
}

/// <summary>Declared invoking thread of a callback registration (avui_callback_thread).</summary>
public enum CallbackThread
{
    /// <summary>The runtime/UI thread — the run loop, or the thread inside Drain.</summary>
    UI = 0,
    /// <summary>The thread calling EmitEvent; the callback runs before emit returns.</summary>
    Calling = 1,
}

/// <summary>Input-mode bits negotiated at terminal acquisition (AVUI_INPUT_MODE_*).</summary>
[Flags]
public enum InputModes : uint
{
    BracketedPaste = 1u << 0,
    FocusEvents = 1u << 1,
    MouseSgr1006 = 1u << 2,
    KittyKeyboard = 1u << 3,
}
