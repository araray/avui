//! Runtime and application handles, event subscriptions, and the callback
//! trampolines (AVUI-ABI-002/003/005).

use std::collections::HashMap;
use std::marker::PhantomData;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr::{null_mut, NonNull};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use avui_sys as ffi;

use crate::error::{checked, Error, Status};
use crate::terminal::{Session, TerminalOptions};

/// Declared invoking thread of a callback registration.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CallbackThread {
    /// The runtime/UI thread: the run loop, or the thread inside
    /// [`Runtime::drain`] when no run loop drives the queue.
    Ui,
    /// The thread calling [`App::emit_event`]: the callback runs
    /// synchronously before the emit returns. A `Calling`-thread callback
    /// must not reentrantly emit an event that reaches the same callback
    /// (the binding serializes each callback behind a mutex; a reentrant
    /// invocation would deadlock).
    Calling,
}

impl CallbackThread {
    fn to_raw(self) -> ffi::avui_callback_thread {
        match self {
            CallbackThread::Ui => ffi::AVUI_CALLBACK_THREAD_UI,
            CallbackThread::Calling => ffi::AVUI_CALLBACK_THREAD_CALLING,
        }
    }
}

type LogSink = Box<dyn FnMut(i32, &[u8]) + Send>;
// Boxed twice so the raw `user_data` pointer stays thin.
type EventCallback = Mutex<Box<dyn FnMut(&[u8]) + Send>>;

/// Box a log sink into the raw `user_data` pointer carried by the C options
/// struct. Ownership returns to Rust via [`reclaim_log_sink`].
fn export_log_sink(sink: LogSink) -> *mut core::ffi::c_void {
    Box::into_raw(Box::new(sink)) as *mut core::ffi::c_void
}

/// # Safety
/// `ptr` must have come from [`export_log_sink`] and no log invocation may be
/// in flight or possible in the future.
unsafe fn reclaim_log_sink(ptr: *mut core::ffi::c_void) {
    if !ptr.is_null() {
        drop(Box::from_raw(ptr as *mut LogSink));
    }
}

/// Box an event callback into the raw `user_data` pointer carried by the C
/// subscription. Ownership returns to Rust via [`reclaim_event_callback`].
fn export_event_callback<F>(f: F) -> *mut core::ffi::c_void
where
    F: FnMut(&[u8]) + Send + 'static,
{
    let boxed: Box<EventCallback> = Box::new(Mutex::new(Box::new(f)));
    Box::into_raw(boxed) as *mut core::ffi::c_void
}

/// # Safety
/// `ptr` must have come from [`export_event_callback`] and the C side must
/// have unregistered the subscription and waited out in-flight invocations
/// (avui_off_event / avui_app_destroy semantics).
unsafe fn reclaim_event_callback(ptr: *mut core::ffi::c_void) {
    if !ptr.is_null() {
        drop(Box::from_raw(ptr as *mut EventCallback));
    }
}

/// Borrowed UTF-8 bytes of a callback string argument. NULL with nonzero
/// length is a C-side contract violation; degrade to empty rather than
/// forming an invalid slice.
unsafe fn arg_bytes<'a>(ptr: *const core::ffi::c_char, len: usize) -> &'a [u8] {
    if ptr.is_null() {
        &[]
    } else {
        std::slice::from_raw_parts(ptr as *const u8, len)
    }
}

/// Log trampoline. The C side invokes it on runtime-internal threads, never
/// concurrently with itself for one runtime. Panics are contained at the FFI
/// boundary: a panic unwinding into C would be undefined behavior, so it is
/// caught and dropped.
unsafe extern "C" fn log_trampoline(
    user_data: *mut core::ffi::c_void,
    level: i32,
    message: *const core::ffi::c_char,
    message_len: usize,
) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        let sink = &mut *(user_data as *mut LogSink);
        sink(level, arg_bytes(message, message_len));
    }));
}

/// Event trampoline. Each callback is serialized behind a mutex because
/// `Calling`-thread subscriptions may be invoked concurrently by emitters on
/// different threads. Panics are contained (see [`log_trampoline`]).
unsafe extern "C" fn event_trampoline(
    user_data: *mut core::ffi::c_void,
    event_utf8: *const core::ffi::c_char,
    event_len: usize,
) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        let callback = &*(user_data as *const EventCallback);
        let event = arg_bytes(event_utf8, event_len);
        if let Ok(mut f) = callback.lock() {
            f(event);
        }
    }));
}

/// Size-versioned runtime options. `Default` matches
/// `AVUI_RUNTIME_OPTIONS_INIT`: inert and side-effect-free.
#[derive(Default)]
pub struct RuntimeOptions {
    app_id: Option<Vec<u8>>,
    worker_threads: u32,
    worker_queue_capacity: u32,
    max_backend_events_per_cycle: u32,
    max_idle_wait_ms: i64,
    log_sink: Option<LogSink>,
}

impl RuntimeOptions {
    pub fn new() -> Self {
        Self::default()
    }

    /// Application id (UTF-8). Default: `"avui.embedded"`.
    pub fn app_id(mut self, id: impl AsRef<str>) -> Self {
        self.app_id = Some(id.as_ref().as_bytes().to_vec());
        self
    }

    /// Application id as raw bytes. Embedded NULs are preserved by the ABI;
    /// invalid UTF-8 is rejected with the structured `abi.invalid_utf8`
    /// error at create time.
    pub fn app_id_bytes(mut self, id: impl Into<Vec<u8>>) -> Self {
        self.app_id = Some(id.into());
        self
    }

    /// 0 selects the bounded default pool.
    pub fn worker_threads(mut self, n: u32) -> Self {
        self.worker_threads = n;
        self
    }

    /// 0 selects the bounded default capacity.
    pub fn worker_queue_capacity(mut self, n: u32) -> Self {
        self.worker_queue_capacity = n;
        self
    }

    /// 0 selects the default.
    pub fn max_backend_events_per_cycle(mut self, n: u32) -> Self {
        self.max_backend_events_per_cycle = n;
        self
    }

    /// Negative selects the default.
    pub fn max_idle_wait_ms(mut self, ms: i64) -> Self {
        self.max_idle_wait_ms = ms;
        self
    }

    /// Host diagnostics sink (`level`: 0=debug … 3=error). Invoked on
    /// runtime-internal threads, never concurrently with itself; panics are
    /// contained at the FFI boundary.
    pub fn log_sink<F>(mut self, sink: F) -> Self
    where
        F: FnMut(i32, &[u8]) + Send + 'static,
    {
        self.log_sink = Some(Box::new(sink));
        self
    }
}

/// Owned runtime handle. Creating it is side-effect-free (no terminal,
/// thread, signal, locale, stdio, network, or filesystem interaction).
///
/// `Send + Sync` honesty: `request_shutdown` is documented thread-safe by
/// the C ABI; `app_id`, `app`, and `acquire_terminal` take fresh handles or
/// read immutable state; `drain` is guarded against concurrent/reentrant
/// invocation by an atomic flag because the C contract forbids overlapping
/// drains but cannot enforce it.
pub struct Runtime {
    handle: NonNull<ffi::avui_runtime_s>,
    log_sink: Option<*mut core::ffi::c_void>,
    draining: AtomicBool,
}

unsafe impl Send for Runtime {}
unsafe impl Sync for Runtime {}

impl Runtime {
    /// Create a runtime with default options.
    pub fn new() -> Result<Runtime, Error> {
        Self::with_options(RuntimeOptions::default())
    }

    pub fn with_options(options: RuntimeOptions) -> Result<Runtime, Error> {
        let mut raw = ffi::avui_runtime_options_t {
            worker_threads: options.worker_threads,
            worker_queue_capacity: options.worker_queue_capacity,
            max_backend_events_per_cycle: options.max_backend_events_per_cycle,
            max_idle_wait_ms: options.max_idle_wait_ms,
            ..ffi::avui_runtime_options_t::default()
        };
        let app_id = options.app_id.unwrap_or_default();
        if !app_id.is_empty() {
            raw.app_id = app_id.as_ptr() as *const core::ffi::c_char;
            raw.app_id_len = app_id.len();
        }
        let mut log_sink_ptr = null_mut();
        if let Some(sink) = options.log_sink {
            raw.log_sink = Some(log_trampoline);
            log_sink_ptr = export_log_sink(sink);
            raw.log_user_data = log_sink_ptr;
        }

        let mut out: ffi::avui_runtime_h = null_mut();
        // On failure the C side owns nothing of ours; reclaim the sink box.
        let result = unsafe {
            checked(|err| ffi::avui_runtime_create(&raw, &mut out, err))
        };
        match result {
            Ok(()) => Ok(Runtime {
                handle: NonNull::new(out).expect("OK with NULL runtime handle"),
                log_sink: if log_sink_ptr.is_null() {
                    None
                } else {
                    Some(log_sink_ptr)
                },
                draining: AtomicBool::new(false),
            }),
            Err(e) => {
                unsafe { reclaim_log_sink(log_sink_ptr) };
                Err(e)
            }
        }
    }

    /// Owned copy of the runtime's application id (embedded NULs preserved).
    pub fn app_id(&self) -> Result<Vec<u8>, Error> {
        let mut ptr: *mut core::ffi::c_char = null_mut();
        let mut len: usize = 0;
        let rt = self.handle.as_ptr();
        unsafe {
            checked(|err| ffi::avui_runtime_app_id_copy(rt, &mut ptr, &mut len, err))?;
            let bytes = if ptr.is_null() {
                Vec::new()
            } else {
                let v = std::slice::from_raw_parts(ptr as *const u8, len).to_vec();
                ffi::avui_free(ptr as *mut core::ffi::c_void);
                v
            };
            Ok(bytes)
        }
    }

    /// Thread-safe shutdown request entering queue lane 0. `reason` is UTF-8;
    /// embedded NULs are preserved, invalid UTF-8 is rejected.
    pub fn request_shutdown(&self, reason: impl AsRef<[u8]>) -> Result<(), Error> {
        let reason = reason.as_ref();
        let rt = self.handle.as_ptr();
        unsafe {
            checked(|err| {
                ffi::avui_runtime_request_shutdown(
                    rt,
                    reason.as_ptr() as *const core::ffi::c_char,
                    reason.len(),
                    err,
                )
            })
        }
    }

    /// Host-driven queue drain for runtimes without an active run loop. The
    /// calling thread stands in as the UI thread for `Ui` callbacks. The C
    /// contract forbids running this concurrently with a run loop or another
    /// drain; overlapping calls fail with a binding-local error instead of
    /// violating that contract.
    pub fn drain(&self, max_messages: u32) -> Result<u32, Error> {
        if self
            .draining
            .compare_exchange(false, true, Ordering::Acquire, Ordering::Relaxed)
            .is_err()
        {
            return Err(Error {
                status: Status::Error,
                code: 0,
                code_string: "rust.drain_busy".to_string(),
                category: crate::ErrorCategory::Runtime,
                retryable: true,
                fatal: false,
                message: "avui_runtime_drain must not overlap a run loop or \
                          another drain"
                    .to_string(),
                context_json: None,
                causes: Vec::new(),
            });
        }
        let mut drained: u32 = 0;
        let rt = self.handle.as_ptr();
        let result = unsafe {
            checked(|err| ffi::avui_runtime_drain(rt, max_messages, &mut drained, err))
        };
        self.draining.store(false, Ordering::Release);
        result.map(|()| drained)
    }

    /// Borrow the runtime's canonical application as an owned app handle.
    /// The handle owns its subscription registry only; destroying it never
    /// destroys the application. The Rust lifetime ties the handle to the
    /// runtime, enforcing the child-before-parent destruction order.
    pub fn app(&self) -> Result<App<'_>, Error> {
        let mut out: ffi::avui_app_h = null_mut();
        let rt = self.handle.as_ptr();
        unsafe { checked(|err| ffi::avui_runtime_app(rt, &mut out, err)) }?;
        Ok(App {
            handle: NonNull::new(out).expect("OK with NULL app handle"),
            _runtime: PhantomData,
            subscriptions: Mutex::new(HashMap::new()),
        })
    }

    /// Acquire the terminal through the runtime's backend (or the headless
    /// backend when requested) and bind the calling thread as the UI writer.
    /// A second acquisition on a busy runtime fails with the structured
    /// `terminal.already_acquired` error.
    pub fn acquire_terminal(&self, options: &TerminalOptions) -> Result<Session<'_>, Error> {
        let raw = options.to_raw();
        let mut out: ffi::avui_session_h = null_mut();
        let rt = self.handle.as_ptr();
        unsafe { checked(|err| ffi::avui_terminal_acquire(rt, &raw, &mut out, err)) }?;
        Ok(Session {
            handle: NonNull::new(out).expect("OK with NULL session handle"),
            _runtime: PhantomData,
        })
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        // Detaches any live app handles and best-effort releases a live
        // session; in safe code the borrow checker has already dropped those
        // first. After destroy returns, the runtime can no longer invoke the
        // log sink, so reclaiming the box is safe.
        unsafe {
            ffi::avui_runtime_destroy(self.handle.as_ptr());
            if let Some(ptr) = self.log_sink.take() {
                reclaim_log_sink(ptr);
            }
        }
    }
}

/// Identifier of a live event subscription (from `avui_on_event_ex`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Subscription {
    id: u64,
}

impl Subscription {
    pub fn id(self) -> u64 {
        self.id
    }
}

/// Owned application handle (a borrow of the runtime's canonical
/// application plus an owned subscription registry).
///
/// `Send + Sync` honesty: the C implementation guards the subscription
/// registry with a mutex and `avui_app_emit_event` is documented as
/// callable from foreign threads (it is the entry point that runs
/// `Calling`-thread subscribers).
pub struct App<'rt> {
    handle: NonNull<ffi::avui_app_s>,
    _runtime: PhantomData<&'rt Runtime>,
    /// Subscription id → boxed callback, reclaimed after the C side has
    /// unregistered and waited out in-flight invocations.
    subscriptions: Mutex<HashMap<u64, *mut core::ffi::c_void>>,
}

unsafe impl Send for App<'_> {}
unsafe impl Sync for App<'_> {}

impl<'rt> App<'rt> {
    /// Subscribe to events on the runtime/UI thread. `pattern` is an exact
    /// event name, a prefix pattern ending in `.*`, or `*` for all events.
    pub fn on_event<F>(&self, pattern: impl AsRef<[u8]>, callback: F) -> Result<Subscription, Error>
    where
        F: FnMut(&[u8]) + Send + 'static,
    {
        self.on_event_on(CallbackThread::Ui, pattern, callback)
    }

    /// Subscribe with an explicit invoking-thread declaration.
    pub fn on_event_on<F>(
        &self,
        thread: CallbackThread,
        pattern: impl AsRef<[u8]>,
        callback: F,
    ) -> Result<Subscription, Error>
    where
        F: FnMut(&[u8]) + Send + 'static,
    {
        let pattern = pattern.as_ref();
        let user_data = export_event_callback(callback);
        let raw = ffi::avui_event_subscription_t {
            pattern: pattern.as_ptr() as *const core::ffi::c_char,
            pattern_len: pattern.len(),
            r#fn: Some(event_trampoline),
            user_data,
            thread: thread.to_raw(),
            ..ffi::avui_event_subscription_t::default()
        };
        let mut id: u64 = 0;
        let app = self.handle.as_ptr();
        let result =
            unsafe { checked(|err| ffi::avui_on_event_ex(app, &raw, &mut id, err)) };
        match result {
            Ok(()) => {
                self.subscriptions
                    .lock()
                    .expect("subscription registry poisoned")
                    .insert(id, user_data);
                Ok(Subscription { id })
            }
            Err(e) => {
                // The C side never invoked or retained the callback.
                unsafe { reclaim_event_callback(user_data) };
                Err(e)
            }
        }
    }

    /// Unregister a subscription. After this returns, no matching callback
    /// is in flight or will ever run again; the boxed closure is reclaimed.
    pub fn off_event(&self, subscription: Subscription) -> Result<(), Error> {
        let user_data = self
            .subscriptions
            .lock()
            .expect("subscription registry poisoned")
            .remove(&subscription.id);
        let Some(user_data) = user_data else {
            return Ok(()); // unknown subscription: quiet no-op, like the C API
        };
        let app = self.handle.as_ptr();
        let result = unsafe {
            checked(|err| {
                ffi::avui_off_event(app, Some(event_trampoline), user_data, err)
            })
        };
        // Whether the C unregister succeeded or not, its contract is that no
        // callback is in flight after return, so the box can be reclaimed.
        unsafe { reclaim_event_callback(user_data) };
        result
    }

    /// Emit a host-originated event (UTF-8, embedded NULs preserved; invalid
    /// UTF-8 is rejected with the structured `abi.invalid_utf8` error).
    /// `Calling`-thread subscribers run synchronously before return.
    pub fn emit_event(&self, event: impl AsRef<[u8]>) -> Result<(), Error> {
        let event = event.as_ref();
        let app = self.handle.as_ptr();
        unsafe {
            checked(|err| {
                ffi::avui_app_emit_event(
                    app,
                    event.as_ptr() as *const core::ffi::c_char,
                    event.len(),
                    err,
                )
            })
        }
    }
}

impl Drop for App<'_> {
    fn drop(&mut self) {
        // Unregisters every subscription and waits out in-flight invocations
        // before returning, so no callback can touch the boxes afterwards.
        unsafe { ffi::avui_app_destroy(self.handle.as_ptr()) };
        let mut registry = self.subscriptions.lock().expect("subscription registry poisoned");
        for (_, user_data) in registry.drain() {
            unsafe { reclaim_event_callback(user_data) };
        }
    }
}
