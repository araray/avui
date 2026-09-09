//! Minimal headless embedding: create a runtime, subscribe to an event,
//! acquire the deterministic headless terminal backend, emit and drain, then
//! tear down in child-before-parent order.
//!
//! Run with: cargo run -p avui --example headless

use avui::{CallbackThread, Runtime, RuntimeOptions, TerminalOptions};

fn main() -> Result<(), avui::Error> {
    let (major, minor) = avui::abi_major_minor();
    println!("avui_c ABI {major}.{minor} (compiled against {}.{})",
             avui::ABI_MAJOR, avui::ABI_MINOR);
    assert!(avui::is_compatible(), "loaded avui_c ABI is incompatible");

    let runtime = Runtime::with_options(
        RuntimeOptions::new()
            .app_id("avui.rust.headless")
            .log_sink(|level, message| {
                eprintln!("[avui log {level}] {}", String::from_utf8_lossy(message));
            }),
    )?;
    println!("app id: {}", String::from_utf8_lossy(&runtime.app_id()?));

    let app = runtime.app()?;
    let subscription = app.on_event_on(CallbackThread::Ui, "demo.*", |event| {
        println!("event: {}", String::from_utf8_lossy(event));
    })?;

    let mut session = runtime.acquire_terminal(&TerminalOptions::headless(100, 30))?;
    println!("headless terminal acquired (100x30)");

    app.emit_event("demo.start")?; // queued for the UI thread
    let drained = runtime.drain(16)?; // this thread stands in as the UI thread
    println!("drained {drained} queued message(s)");

    app.off_event(subscription)?;
    runtime.request_shutdown("example finished")?;
    session.release();

    // Drop order (session, app, runtime) is enforced by the borrow checker.
    Ok(())
}
