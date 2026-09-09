import CAvui

/// Host diagnostics level (`avui::observability::LogLevel` ordinals).
public enum LogLevel: Int32 {
    case debug = 0
    case info = 1
    case warning = 2
    case error = 3
}

/// Size-versioned runtime options (`avui_runtime_options_t`). All defaults
/// are inert and side-effect-free (AVUI-CPP-017); a nil appID selects the
/// "avui.embedded" default.
public struct RuntimeOptions {
    public var appID: String?
    /// 0 selects the bounded default pool.
    public var workerThreads: UInt32 = 0
    /// 0 selects the bounded default capacity.
    public var workerQueueCapacity: UInt32 = 0
    /// 0 selects the default.
    public var maxBackendEventsPerCycle: UInt32 = 0
    /// Negative selects the default.
    public var maxIdleWaitMilliseconds: Int64 = -1
    /// Diagnostics sink. Invoked on runtime-internal threads (never
    /// concurrently with itself for one runtime) and must not block on UI
    /// state. The closure is retained until the runtime is destroyed.
    public var logSink: ((LogLevel, String) -> Void)?

    public init(appID: String? = nil,
                workerThreads: UInt32 = 0,
                workerQueueCapacity: UInt32 = 0,
                maxBackendEventsPerCycle: UInt32 = 0,
                maxIdleWaitMilliseconds: Int64 = -1,
                logSink: ((LogLevel, String) -> Void)? = nil) {
        self.appID = appID
        self.workerThreads = workerThreads
        self.workerQueueCapacity = workerQueueCapacity
        self.maxBackendEventsPerCycle = maxBackendEventsPerCycle
        self.maxIdleWaitMilliseconds = maxIdleWaitMilliseconds
        self.logSink = logSink
    }
}

/// Input-mode bits negotiated at terminal acquisition
/// (`AVUI_INPUT_MODE_*`). Unsupported modes drop out at discovery.
public struct InputModes: OptionSet {
    public let rawValue: UInt32
    public init(rawValue: UInt32) { self.rawValue = rawValue }

    public static let bracketedPaste = InputModes(rawValue: 1 << 0)
    public static let focusEvents = InputModes(rawValue: 1 << 1)
    public static let mouseSGR1006 = InputModes(rawValue: 1 << 2)
    public static let kittyKeyboard = InputModes(rawValue: 1 << 3)

    /// The E1 defaults applied when the ABI field is absent: all four modes
    /// requested.
    public static let all: InputModes = [.bracketedPaste, .focusEvents, .mouseSGR1006, .kittyKeyboard]
}

/// Size-versioned per-acquisition terminal options (`avui_terminal_options_t`).
public struct TerminalOptions {
    /// Defaults to `.all`, matching the E1 defaults the ABI applies when the
    /// field is absent.
    public var inputModes: InputModes = .all
    /// 0 inherits the runtime bound.
    public var maxBackendEventsPerCycle: UInt32 = 0
    /// Negative inherits the runtime bound.
    public var maxIdleWaitMilliseconds: Int64 = -1
    /// Selects the deterministic in-memory headless backend (golden tests and
    /// embedding without a TTY) instead of the runtime backend factory.
    public var useHeadlessBackend: Bool = false
    /// 0 selects 80.
    public var headlessWidth: UInt32 = 0
    /// 0 selects 24.
    public var headlessHeight: UInt32 = 0

    public init(inputModes: InputModes = .all,
                maxBackendEventsPerCycle: UInt32 = 0,
                maxIdleWaitMilliseconds: Int64 = -1,
                useHeadlessBackend: Bool = false,
                headlessWidth: UInt32 = 0,
                headlessHeight: UInt32 = 0) {
        self.inputModes = inputModes
        self.maxBackendEventsPerCycle = maxBackendEventsPerCycle
        self.maxIdleWaitMilliseconds = maxIdleWaitMilliseconds
        self.useHeadlessBackend = useHeadlessBackend
        self.headlessWidth = headlessWidth
        self.headlessHeight = headlessHeight
    }
}
