import Avui

// Headless end-to-end walk of the avui_c facade from Swift (AVUI-ABI-014):
// version probing, side-effect-free runtime creation, headless terminal
// acquisition, event subscribe/emit on both callback threads, structured
// errors, and explicit shutdown.

func run() throws {
    print("avui_c ABI loaded: \(AvuiABI.loaded)")
    print("avui_c ABI compiled against: \(AvuiABI.compiled)")
    try AvuiABI.requireCompatible()

    let runtime = try Runtime(options: RuntimeOptions(
        appID: "avui.swift.example",
        logSink: { level, message in print("[log:\(level)] \(message)") }
    ))
    print("application id: \(try runtime.applicationID())")

    // Deterministic in-memory headless backend — no TTY required.
    let session = try runtime.acquireTerminal(options: TerminalOptions(
        useHeadlessBackend: true, headlessWidth: 100, headlessHeight: 30
    ))

    let app = try runtime.application()

    var received: [String] = []
    let subscription = try app.onEvent("demo.*", thread: .calling) { event in
        received.append(event)
    }
    print("subscription id: \(subscription.id)")

    // .calling subscribers run synchronously before emit returns.
    try app.emit("demo.start")
    try app.emit("demo.stop")
    print("calling-thread events: \(received)")

    // .ui subscribers run when the queue drains.
    var uiReceived: [String] = []
    let uiSubscription = try app.onEvent("*", thread: .ui) { event in
        uiReceived.append(event)
    }
    try app.emit("demo.queued")
    let drained = try runtime.drain()
    print("drained \(drained) message(s); ui-thread events: \(uiReceived)")

    // Unregister lifetime: after cancel returns, the handler never runs again.
    subscription.cancel()
    uiSubscription.cancel()
    try app.emit("demo.ignored")
    _ = try runtime.drain()
    print("after cancel: calling=\(received.count) ui=\(uiReceived.count) (no new events)")

    // Explicit shutdown ahead of ARC-driven destruction.
    session.release()
    try runtime.requestShutdown(reason: "example complete")
    print("shutdown requested")
}

do {
    try run()
} catch let error as AvuiError {
    print("avui error [\(error.codeString)] status=\(error.status) category=\(error.category)")
    print("  message: \(error.message)")
    print("  retryable=\(error.isRetryable) fatal=\(error.isFatal)")
    if let context = error.contextJSON {
        print("  context: \(context)")
    }
    for cause in error.causes {
        print("  caused by \(cause.type): \(cause.message)")
    }
} catch {
    print("error: \(error)")
}
