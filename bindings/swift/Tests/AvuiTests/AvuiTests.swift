import CAvui
import XCTest
@testable import Avui

/// Headless tests for the Swift binding (AVUI-ABI-014). All tests run against
/// the deterministic in-memory headless backend or no backend at all.
final class AvuiTests: XCTestCase {

    func testABIVersionProbe() {
        let loaded = AvuiABI.loaded
        let compiled = AvuiABI.compiled
        XCTAssertEqual(compiled.major, 1)
        XCTAssertEqual(compiled.minor, 0)
        XCTAssertEqual(loaded.packed, (loaded.major << 16) | loaded.minor)
        XCTAssertEqual(loaded.major, compiled.major)
        XCTAssertTrue(AvuiABI.isCompatible)
    }

    func testRuntimeLifecycleAndApplicationID() throws {
        let runtime = try Runtime(options: RuntimeOptions(appID: "avui.swift.tests"))
        XCTAssertEqual(try runtime.applicationID(), "avui.swift.tests")
        try runtime.requestShutdown(reason: "test done")
    }

    func testDefaultApplicationID() throws {
        let runtime = try Runtime()
        XCTAssertEqual(try runtime.applicationID(), "avui.embedded")
    }

    func testEmbeddedNULSurvivesRoundTrip() throws {
        // The ABI string contract preserves embedded NULs; the wrapper must
        // not truncate at them the way withCString would.
        let runtime = try Runtime(options: RuntimeOptions(appID: "avui\0swift"))
        XCTAssertEqual(try runtime.applicationID(), "avui\0swift")
    }

    func testHeadlessTerminalAcquireAndRelease() throws {
        let runtime = try Runtime()
        let session = try runtime.acquireTerminal(options: TerminalOptions(
            useHeadlessBackend: true, headlessWidth: 100, headlessHeight: 30
        ))
        session.release()
        session.release() // idempotent
    }

    func testSecondTerminalAcquisitionFails() throws {
        let runtime = try Runtime()
        let first = try runtime.acquireTerminal(options: TerminalOptions(useHeadlessBackend: true))
        _ = first
        XCTAssertThrowsError(try runtime.acquireTerminal(options: TerminalOptions(useHeadlessBackend: true))) { error in
            guard let avuiError = error as? AvuiError else {
                return XCTFail("expected AvuiError, got \(error)")
            }
            XCTAssertEqual(avuiError.codeString, "terminal.already_acquired")
        }
    }

    func testCallingThreadEventRoundTrip() throws {
        let runtime = try Runtime()
        let app = try runtime.application()
        var received: [String] = []
        let subscription = try app.onEvent("demo.*", thread: .calling) { received.append($0) }
        try app.emit("demo.one")
        XCTAssertEqual(received, ["demo.one"]) // synchronous before emit returns
        subscription.cancel()
        try app.emit("demo.two")
        XCTAssertEqual(received, ["demo.one"]) // no callback after cancel
    }

    func testUIThreadEventsRunOnDrain() throws {
        let runtime = try Runtime()
        let app = try runtime.application()
        var received: [String] = []
        let subscription = try app.onEvent("demo.*", thread: .ui) { received.append($0) }
        try app.emit("demo.queued")
        XCTAssertEqual(received, []) // queued, not yet delivered
        _ = try runtime.drain()
        XCTAssertEqual(received, ["demo.queued"])
        subscription.cancel()
    }

    func testEventNameWithEmbeddedNUL() throws {
        let runtime = try Runtime()
        let app = try runtime.application()
        var received: [String] = []
        let subscription = try app.onEvent("*", thread: .calling) { received.append($0) }
        try app.emit("demo\0event")
        XCTAssertEqual(received, ["demo\0event"])
        subscription.cancel()
    }

    func testStructuredErrorOnInvalidUTF8() throws {
        // Drives the C ABI directly with invalid UTF-8 to observe the
        // structured Schema 12.1 projection (Swift Strings are always valid
        // UTF-8, so the wrapper cannot produce this failure itself).
        let runtime = try Runtime()
        let app = try runtime.application()
        var err = avui_error_t()
        err.size = UInt32(MemoryLayout<avui_error_t>.size)
        var bad: [UInt8] = [0xFF, 0xFE]
        let status = bad.withUnsafeBytes { raw in
            avui_app_emit_event(app.handle, raw.baseAddress?.assumingMemoryBound(to: CChar.self), raw.count, &err)
        }
        XCTAssertEqual(status.rawValue, AVUI_STATUS_INVALID_ARGUMENT.rawValue)
        let projected = AvuiError(status: status, projection: err)
        XCTAssertEqual(projected.status, .invalidArgument)
        XCTAssertEqual(projected.codeString, "abi.invalid_utf8")
        XCTAssertEqual(projected.code, fnv1a32("abi.invalid_utf8"))
        XCTAssertFalse(projected.message.isEmpty)
        _ = projected.causes // readable without crashing; content is ABI-defined
    }

    /// 32-bit FNV-1a of the dotted code text, cast to int32_t (the stable
    /// string-mapped numeric code of Schema 12.1).
    private func fnv1a32(_ string: String) -> Int32 {
        var hash: UInt32 = 0x811C9DC5
        for byte in string.utf8 {
            hash = (hash ^ UInt32(byte)) &* 0x01000193
        }
        return Int32(bitPattern: hash == 0 ? UInt32(bitPattern: -1) : hash)
    }
}
