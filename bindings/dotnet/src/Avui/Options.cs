// Size-versioned option records of the managed surface. Every field maps to
// the documented default of the corresponding C struct when left unset; the
// managed defaults reproduce AVUI_RUNTIME_OPTIONS_INIT / AVUI_TERMINAL_OPTIONS_INIT.
using System;
using Avui.Native;

namespace Avui;

/// <summary>Ordinal of the avui::observability::LogLevel carried by the log sink.</summary>
public enum AvuiLogLevel
{
    Debug = 0,
    Info = 1,
    Warning = 2,
    Error = 3,
}

/// <summary>Size-versioned runtime options (avui_runtime_options_t).</summary>
public sealed class RuntimeOptions
{
    /// <summary>Application id (UTF-8, embedded NULs preserved); null selects "avui.embedded".</summary>
    public string? AppId { get; set; }
    /// <summary>0 selects the bounded default pool.</summary>
    public uint WorkerThreads { get; set; }
    /// <summary>0 selects the bounded default capacity.</summary>
    public uint WorkerQueueCapacity { get; set; }
    /// <summary>0 selects the default.</summary>
    public uint MaxBackendEventsPerCycle { get; set; }
    /// <summary>A negative value selects the default.</summary>
    public long MaxIdleWaitMs { get; set; } = -1;
    /// <summary>
    /// Diagnostics sink invoked on runtime-internal threads (never concurrently
    /// with itself); must not block on UI state. Null drops diagnostics.
    /// </summary>
    public Action<AvuiLogLevel, string>? LogSink { get; set; }
}

/// <summary>Size-versioned per-acquisition terminal options (avui_terminal_options_t).</summary>
public sealed class TerminalOptions
{
    /// <summary>
    /// Requested input modes. Null reproduces the absent-field E1 default: all
    /// four modes requested, unsupported modes dropping out at discovery.
    /// </summary>
    public InputModes? Modes { get; set; }
    /// <summary>0 inherits the runtime bound.</summary>
    public uint MaxBackendEventsPerCycle { get; set; }
    /// <summary>A negative value inherits the runtime bound.</summary>
    public long MaxIdleWaitMs { get; set; } = -1;
    /// <summary>
    /// Selects the deterministic in-memory headless backend (golden tests and
    /// embedding without a TTY) instead of the runtime backend factory.
    /// </summary>
    public bool UseHeadlessBackend { get; set; }
    /// <summary>Headless width in cells; 0 selects 80.</summary>
    public uint HeadlessWidth { get; set; }
    /// <summary>Headless height in cells; 0 selects 24.</summary>
    public uint HeadlessHeight { get; set; }

    /// <summary>Options selecting the headless backend, 80x24 by default.</summary>
    public static TerminalOptions Headless(uint width = 0, uint height = 0) =>
        new() { UseHeadlessBackend = true, HeadlessWidth = width, HeadlessHeight = height };

    internal AvuiTerminalOptionsNative ToNative()
    {
        const InputModes defaultModes = InputModes.BracketedPaste | InputModes.FocusEvents
            | InputModes.MouseSgr1006 | InputModes.KittyKeyboard;
        return new AvuiTerminalOptionsNative
        {
            Size = (uint)System.Runtime.InteropServices.Marshal.SizeOf<AvuiTerminalOptionsNative>(),
            InputModeFlags = (uint)(Modes ?? defaultModes),
            MaxBackendEventsPerCycle = MaxBackendEventsPerCycle,
            MaxIdleWaitMs = MaxIdleWaitMs,
            UseHeadlessBackend = UseHeadlessBackend ? 1u : 0u,
            HeadlessWidth = HeadlessWidth,
            HeadlessHeight = HeadlessHeight,
        };
    }
}
