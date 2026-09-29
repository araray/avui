import CAvui
import Foundation

/// Box holding a Swift closure across the C callback boundary. Passed to the
/// ABI as a retained `Unmanaged` pointer in `user_data`; the retain is
/// balanced when the registration is torn down (after the ABI guarantees no
/// callback is in flight).
final class LogSinkBox {
    let sink: (LogLevel, String) -> Void
    init(_ sink: @escaping (LogLevel, String) -> Void) { self.sink = sink }
}

/// @convention(c) trampoline for `avui_log_fn`. The message is borrowed for
/// the invocation only, so it is decoded eagerly.
private let avuiLogTrampoline: avui_log_fn = { userData, level, message, messageLen in
    guard let userData = userData else { return }
    let box = Unmanaged<LogSinkBox>.fromOpaque(userData).takeUnretainedValue()
    box.sink(LogLevel(rawValue: level) ?? .error, avuiString(message, messageLen))
}

/// Owned wrapper over `avui_runtime_h` (AVUI-ABI-002/003). Creating a runtime
/// is side-effect-free; destruction happens exactly once in `deinit` and
/// detaches any live app handles. Child wrappers (`App`, `TerminalSession`)
/// retain their runtime, so ARC enforces child-before-parent destruction
/// order.
public final class Runtime {
    let handle: avui_runtime_h
    private var logSinkContext: UnsafeMutableRawPointer?

    /// Probes ABI compatibility first: a runtime is never created against an
    /// incompatible library major.
    public init(options: RuntimeOptions = RuntimeOptions()) throws {
        try AvuiABI.requireCompatible()

        var cOpts = avui_runtime_options_t()
        cOpts.size = UInt32(MemoryLayout<avui_runtime_options_t>.size)
        cOpts.worker_threads = options.workerThreads
        cOpts.worker_queue_capacity = options.workerQueueCapacity
        cOpts.max_backend_events_per_cycle = options.maxBackendEventsPerCycle
        cOpts.max_idle_wait_ms = options.maxIdleWaitMilliseconds

        var logContext: UnsafeMutableRawPointer?
        if let sink = options.logSink {
            let box = Unmanaged.passRetained(LogSinkBox(sink))
            cOpts.log_sink = avuiLogTrampoline
            cOpts.log_user_data = box.toOpaque()
            logContext = box.toOpaque()
        }

        var handle: avui_runtime_h? = nil
        var err = avuiFreshError()
        let status = withAvuiUTF8(options.appID ?? "") { ptr, len in
            if options.appID != nil {
                cOpts.app_id = ptr
                cOpts.app_id_len = len
            }
            return avui_runtime_create(&cOpts, &handle, &err)
        }
        do {
            try avuiCheck(status, err)
        } catch {
            // Creation failed: no runtime owns the sink registration, so the
            // retained box is balanced here.
            if let logContext = logContext {
                Unmanaged<LogSinkBox>.fromOpaque(logContext).release()
            }
            throw error
        }
        self.handle = handle!
        self.logSinkContext = logContext
    }

    deinit {
        // The destroy joins the runtime's threads; only afterwards is the
        // log sink guaranteed unreachable and its box releasable.
        avui_runtime_destroy(handle)
        if let logSinkContext = logSinkContext {
            Unmanaged<LogSinkBox>.fromOpaque(logSinkContext).release()
        }
    }

    /// The runtime's canonical application as an owned app handle. The handle
    /// owns its subscription registry only; destroying it never destroys the
    /// application.
    public func application() throws -> App {
        var handle: avui_app_h? = nil
        var err = avuiFreshError()
        try avuiCheck(avui_runtime_app(self.handle, &handle, &err), err)
        return App(handle: handle!, runtime: self)
    }

    /// Owned copy of the runtime's application id, decoded from the
    /// length-bearing buffer returned by `avui_runtime_app_id_copy`
    /// (embedded NULs preserved) and released with the paired `avui_free`.
    public func applicationID() throws -> String {
        var ptr: UnsafeMutablePointer<CChar>?
        var len = 0
        var err = avuiFreshError()
        try avuiCheck(avui_runtime_app_id_copy(handle, &ptr, &len, &err), err)
        defer { avui_free(ptr) }
        return avuiString(ptr, len)
    }

    /// Thread-safe shutdown request entering queue lane 0 (the emergency
    /// lane); never makes the calling thread a terminal writer.
    public func requestShutdown(reason: String) throws {
        var err = avuiFreshError()
        try withAvuiUTF8(reason) { ptr, len in
            try avuiCheck(avui_runtime_request_shutdown(handle, ptr, len, &err), err)
        }
    }

    /// Host-driven queue drain for runtimes without an active run loop:
    /// drains up to `maxMessages` queued messages on the calling thread
    /// (which then stands in as the UI thread for `.ui` callbacks) and
    /// returns the drained count. Must not run concurrently with a run loop
    /// or another drain.
    @discardableResult
    public func drain(maxMessages: UInt32 = UInt32.max) throws -> UInt32 {
        var drained: UInt32 = 0
        var err = avuiFreshError()
        try avuiCheck(avui_runtime_drain(handle, maxMessages, &drained, &err), err)
        return drained
    }

    /// Acquires the terminal through the runtime's backend (or the headless
    /// backend when requested) and binds the calling thread as the UI writer.
    /// A second acquisition on a busy runtime throws the structured
    /// "terminal.already_acquired" error.
    public func acquireTerminal(options: TerminalOptions = TerminalOptions()) throws -> TerminalSession {
        var cOpts = avui_terminal_options_t()
        cOpts.size = UInt32(MemoryLayout<avui_terminal_options_t>.size)
        cOpts.input_mode_flags = options.inputModes.rawValue
        cOpts.max_backend_events_per_cycle = options.maxBackendEventsPerCycle
        cOpts.max_idle_wait_ms = options.maxIdleWaitMilliseconds
        cOpts.use_headless_backend = options.useHeadlessBackend ? 1 : 0
        cOpts.headless_width = options.headlessWidth
        cOpts.headless_height = options.headlessHeight

        var handle: avui_session_h? = nil
        var err = avuiFreshError()
        try avuiCheck(avui_terminal_acquire(self.handle, &cOpts, &handle, &err), err)
        return TerminalSession(handle: handle!, runtime: self)
    }
}

/// Owned terminal session over `avui_session_h`.
public final class TerminalSession {
    let handle: avui_session_h
    private let runtime: Runtime
    private let lock = NSLock()
    private var released = false

    init(handle: avui_session_h, runtime: Runtime) {
        self.handle = handle
        self.runtime = runtime
    }

    /// Releases the terminal, restoring the prior terminal state before
    /// returning. Idempotent; the handle stays valid for destruction.
    public func release() {
        lock.lock()
        defer { lock.unlock() }
        guard !released else { return }
        released = true
        avui_session_release(handle)
    }

    deinit {
        lock.lock()
        let needsRelease = !released
        lock.unlock()
        if needsRelease {
            avui_session_release(handle)
        }
        avui_session_destroy(handle)
    }
}
