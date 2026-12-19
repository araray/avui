//! Diagnostics: host log-sink attachment with a record counter, shutdown
//! request, and the parent-first destruction contract (the runtime is
//! destroyed while a live app handle remains; the ABI detaches the handle
//! instead of invalidating it).
//!
//! Run with: cargo run -p avui --example 05_diagnostics --quiet

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use avui::{App, Runtime, RuntimeOptions, Status};

fn main() -> Result<(), avui::Error> {
    println!("avui diagnostics");

    let records = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&records);
    let runtime = Runtime::with_options(
        RuntimeOptions::new().log_sink(move |_level, _message| {
            counted.fetch_add(1, Ordering::SeqCst);
        }),
    )?;
    let observed = records.load(Ordering::SeqCst);
    assert_eq!(
        observed, 0,
        "a quiescent runtime emits no diagnostics records"
    );
    println!("log ok sink-attached records={observed}");

    runtime.request_shutdown("demo.complete")?;
    println!("shutdown ok reason=demo.complete");

    let app = runtime.app()?;

    // Parent-first destruction: the safe wrapper ties the app handle to the
    // runtime's lifetime to enforce child-before-parent order in ordinary
    // code, so the lifetime tie is erased here to demonstrate the ABI's
    // detach contract. avui_runtime_destroy detaches live app handles; the
    // handle itself stays valid for emit (structured abi.handle_detached
    // error) and for avui_app_destroy.
    let app: App<'static> = unsafe { std::mem::transmute(app) };
    drop(runtime);
    println!("runtime ok destroyed parent-first");

    let err = app
        .emit_event("demo.detach-probe")
        .expect_err("emit on a detached app handle must fail");
    assert_eq!(err.code_string, "abi.handle_detached");
    assert_eq!(err.status, Status::Error);
    assert_eq!(err.category, avui::ErrorCategory::Runtime);
    assert!(err.causes.is_empty());
    println!("app ok detached error={}", err.code_string);

    drop(app); // avui_app_destroy on the detached handle: clean exactly-once
    println!("diagnostics ok");
    Ok(())
}
