import CAvui
import Foundation

/// Declared invoking thread of a callback registration (`avui_callback_thread`).
public enum CallbackThread: Int32 {
    /// The runtime/UI thread: the thread running the run loop, or the thread
    /// inside `Runtime.drain` when no terminal session drives the queue.
    case ui = 0
    /// The thread calling `App.emit`: the callback runs synchronously before
    /// the emit call returns.
    case calling = 1
}

/// Box holding a Swift event handler across the C callback boundary
/// (`avui_event_fn.user_data`).
final class EventHandlerBox {
    let handler: (String) -> Void
    init(_ handler: @escaping (String) -> Void) { self.handler = handler }
}

/// @convention(c) trampoline for `avui_event_fn`. The event name is borrowed
/// for the invocation only, so it is decoded eagerly; embedded NULs survive
/// the length-bearing decode.
private let avuiEventTrampoline: avui_event_fn = { userData, event, eventLen in
    guard let userData = userData else { return }
    let box = Unmanaged<EventHandlerBox>.fromOpaque(userData).takeUnretainedValue()
    box.handler(avuiString(event, eventLen))
}

/// Owned application handle over `avui_app_h`. Owns only its subscription
/// registry; destroying the handle (deinit) unregisters every subscription
/// and drains any in-flight invocation before returning, so no callback runs
/// after deinit — matching `avui_app_destroy`.
public final class App {
    let handle: avui_app_h
    private let runtime: Runtime

    /// Retained callback contexts, keyed by their `user_data` pointer. A
    /// context is released only after the ABI guarantees no matching callback
    /// is in flight or will ever run again (after `avui_off_event` or
    /// `avui_app_destroy` has returned).
    private let lock = NSLock()
    private var handlerContexts = Set<UnsafeMutableRawPointer>()
    private var isDestroyed = false

    init(handle: avui_app_h, runtime: Runtime) {
        self.handle = handle
        self.runtime = runtime
    }

    deinit {
        avui_app_destroy(handle)
        lock.lock()
        let contexts = handlerContexts
        handlerContexts.removeAll()
        isDestroyed = true
        lock.unlock()
        for context in contexts {
            Unmanaged<EventHandlerBox>.fromOpaque(context).release()
        }
    }

    /// Subscribes to events. `pattern` is an exact event name, a prefix
    /// pattern ending in ".*", or "*" for all events. The handler runs on
    /// the declared thread and never after `cancel()` on the returned
    /// subscription (or App deinit) has returned.
    @discardableResult
    public func onEvent(_ pattern: String,
                        thread: CallbackThread = .ui,
                        handler: @escaping (String) -> Void) throws -> EventSubscription {
        let box = Unmanaged.passRetained(EventHandlerBox(handler))
        let context = box.toOpaque()

        var sub = avui_event_subscription_t()
        sub.size = UInt32(MemoryLayout<avui_event_subscription_t>.size)
        sub.fn = avuiEventTrampoline
        sub.user_data = context
        sub.thread = thread.rawValue

        var err = avuiFreshError()
        var id: UInt64 = 0
        let status = withAvuiUTF8(pattern) { ptr, len in
            sub.pattern = ptr
            sub.pattern_len = len
            return avui_on_event_ex(handle, &sub, &id, &err)
        }
        guard status.rawValue == AVUI_STATUS_OK.rawValue else {
            box.release()
            throw AvuiError(status: status, projection: err)
        }

        lock.lock()
        if isDestroyed {
            lock.unlock()
            var ignored = avuiFreshError()
            _ = avui_off_event(handle, avuiEventTrampoline, context, &ignored)
            box.release()
            throw AvuiError(status: AVUI_STATUS_ERROR, projection: ignored)
        }
        handlerContexts.insert(context)
        lock.unlock()

        return EventSubscription(app: self, id: id, context: context)
    }

    /// Emits a host-originated event (UTF-8, embedded NULs preserved).
    /// `.calling` subscribers run synchronously before return; `.ui`
    /// subscribers are queued and run when the runtime queue drains.
    public func emit(_ event: String) throws {
        var err = avuiFreshError()
        try withAvuiUTF8(event) { ptr, len in
            try avuiCheck(avui_app_emit_event(handle, ptr, len, &err), err)
        }
    }

    /// Unregisters the subscription identified by `context`, then balances
    /// its retained handler box. Called by `EventSubscription.cancel()`.
    func unsubscribe(context: UnsafeMutableRawPointer) {
        lock.lock()
        let wasRegistered = handlerContexts.remove(context) != nil
        let alive = !isDestroyed
        lock.unlock()
        guard wasRegistered else { return }
        if alive {
            var err = avuiFreshError()
            // After this returns, no matching callback is in flight or will
            // ever run again, so releasing the box below is safe.
            _ = avui_off_event(handle, avuiEventTrampoline, context, &err)
        }
        Unmanaged<EventHandlerBox>.fromOpaque(context).release()
    }
}

/// Token for one event registration. `cancel()` unregisters exactly once;
/// deinit cancels automatically. The registration's handler closure is kept
/// alive until cancel/deinit — after the ABI guarantees no callback is in
/// flight.
public final class EventSubscription {
    /// The subscription id assigned by `avui_on_event_ex`.
    public let id: UInt64
    private let app: App
    private let lock = NSLock()
    private var context: UnsafeMutableRawPointer?

    init(app: App, id: UInt64, context: UnsafeMutableRawPointer) {
        self.app = app
        self.id = id
        self.context = context
    }

    public func cancel() {
        lock.lock()
        let context = self.context
        self.context = nil
        lock.unlock()
        if let context = context {
            app.unsubscribe(context: context)
        }
    }

    deinit { cancel() }
}
