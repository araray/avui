//! Acceptance tests for the safe wrapper, linked against the real avui_c
//! static archive (see bindings/rust/scripts/build_native.sh).

use std::sync::mpsc;
use std::sync::{Arc, Mutex};

use avui::{sys, CallbackThread, ErrorCategory, Runtime, RuntimeOptions, Status,
           TerminalOptions};

#[test]
fn abi_version_matches_compiled_constants() {
    assert_eq!(avui::abi_version(), (sys::AVUI_C_ABI_MAJOR << 16) | sys::AVUI_C_ABI_MINOR);
    assert_eq!(avui::abi_major_minor(), (1, 0));
    assert!(avui::is_compatible());
    assert!(avui::supports_minor(0));
}

#[test]
fn runtime_defaults_are_inert_and_app_id_roundtrips() {
    let rt = Runtime::new().expect("default runtime");
    assert_eq!(rt.app_id().unwrap(), b"avui.embedded");

    let rt = Runtime::with_options(RuntimeOptions::new().app_id("com.example.test"))
        .expect("custom runtime");
    assert_eq!(rt.app_id().unwrap(), b"com.example.test");
}

#[test]
fn app_id_preserves_embedded_nul() {
    let rt = Runtime::with_options(RuntimeOptions::new().app_id_bytes(b"avui\0nul"))
        .expect("runtime with embedded NUL app id");
    assert_eq!(rt.app_id().unwrap(), b"avui\0nul");
}

#[test]
fn invalid_utf8_is_rejected_with_structured_error() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    let err = app
        .emit_event([0x61, 0xFF, 0x62]) // invalid UTF-8
        .expect_err("invalid UTF-8 must be rejected");
    assert_eq!(err.status, Status::InvalidArgument);
    assert_eq!(err.code_string, "abi.invalid_utf8");
    assert_ne!(err.code, 0);
    assert!(!err.message.is_empty());
}

#[test]
fn calling_thread_callback_runs_synchronously() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    let seen = Arc::new(Mutex::new(Vec::<Vec<u8>>::new()));
    let seen2 = Arc::clone(&seen);
    app.on_event_on(CallbackThread::Calling, "sync.*", move |event| {
        seen2.lock().unwrap().push(event.to_vec());
    })
    .unwrap();
    app.emit_event("sync.event").unwrap();
    // CALLING-thread subscribers run before emit returns.
    assert_eq!(seen.lock().unwrap().as_slice(), [b"sync.event"]);
}

#[test]
fn ui_thread_callback_runs_on_drain() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    let (tx, rx) = mpsc::channel();
    app.on_event("ui.event", move |event| {
        tx.send(event.to_vec()).unwrap();
    })
    .unwrap();
    app.emit_event("ui.event").unwrap();
    // Queued, not yet delivered: the UI thread only runs inside drain.
    assert!(rx.try_recv().is_err());
    let drained = rt.drain(16).unwrap();
    assert!(drained >= 1);
    assert_eq!(rx.recv().unwrap(), b"ui.event");
}

#[test]
fn event_names_preserve_embedded_nul() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    let (tx, rx) = mpsc::channel();
    app.on_event_on(CallbackThread::Calling, "*", move |event| {
        tx.send(event.to_vec()).unwrap();
    })
    .unwrap();
    app.emit_event(b"with\0nul").unwrap();
    assert_eq!(rx.recv().unwrap(), b"with\0nul");
}

#[test]
fn off_event_stops_callbacks_and_reclaims() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    let count = Arc::new(Mutex::new(0u32));
    let count2 = Arc::clone(&count);
    let sub = app
        .on_event_on(CallbackThread::Calling, "*", move |_| {
            *count2.lock().unwrap() += 1;
        })
        .unwrap();
    app.emit_event("one").unwrap();
    app.off_event(sub).unwrap();
    app.emit_event("two").unwrap();
    assert_eq!(*count.lock().unwrap(), 1);
    // Unknown subscription is a quiet no-op.
    app.off_event(sub).unwrap();
}

#[test]
fn panicking_callback_is_contained() {
    let rt = Runtime::new().unwrap();
    let app = rt.app().unwrap();
    app.on_event_on(CallbackThread::Calling, "*", |_| {
        panic!("callback panic must not cross the FFI boundary");
    })
    .unwrap();
    // The panic is caught inside the trampoline; emit still reports success.
    app.emit_event("boom").unwrap();
}

#[test]
fn headless_session_acquire_release_destroy() {
    let rt = Runtime::new().unwrap();
    let mut session = rt
        .acquire_terminal(&TerminalOptions::headless(100, 30))
        .expect("headless acquisition");

    // Second acquisition on a busy runtime fails with the structured error.
    let err = match rt.acquire_terminal(&TerminalOptions::headless(80, 24)) {
        Ok(_) => panic!("second terminal acquisition must fail"),
        Err(e) => e,
    };
    assert_eq!(err.code_string, "terminal.already_acquired");
    assert_eq!(err.category, ErrorCategory::Runtime);

    session.release();
    session.release(); // idempotent
    drop(session); // destroy
}

#[test]
fn request_shutdown_is_accepted() {
    let rt = Runtime::new().unwrap();
    rt.request_shutdown("test teardown").unwrap();
}

#[test]
fn send_sync_truth() {
    fn assert_send_sync<T: Send + Sync>() {}
    assert_send_sync::<Runtime>();
    assert_send_sync::<avui::App>();
    assert_send_sync::<avui::Error>();
    // Session is deliberately !Send/!Sync (acquisition binds the calling
    // thread as the UI writer); that is a compile-time property of its
    // definition and can't be negatively asserted without extra crates.
}
