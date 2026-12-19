//! Event bus: three subscription shapes (exact name, `prefix.*`, `*`), two
//! invoking-thread declarations, synchronous CALLING delivery, drain-driven UI
//! delivery, and unregister semantics.
//!
//! Run with: cargo run -p avui --example 02_event_bus --quiet

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use avui::{CallbackThread, Runtime};

struct BusCounts {
    exact: AtomicUsize,
    prefix: AtomicUsize,
    wildcard: AtomicUsize,
    ui_thread: AtomicUsize,
    calling_thread: AtomicUsize,
}

impl BusCounts {
    fn new() -> Self {
        BusCounts {
            exact: AtomicUsize::new(0),
            prefix: AtomicUsize::new(0),
            wildcard: AtomicUsize::new(0),
            ui_thread: AtomicUsize::new(0),
            calling_thread: AtomicUsize::new(0),
        }
    }
}

fn main() -> Result<(), avui::Error> {
    println!("avui event bus");

    let counts = Arc::new(BusCounts::new());
    let runtime = Runtime::new()?;
    let app = runtime.app()?;

    let seen = Arc::clone(&counts);
    let exact = app.on_event("app.lifecycle.started", move |event| {
        assert_eq!(event, b"app.lifecycle.started", "exact pattern mismatch");
        seen.exact.fetch_add(1, Ordering::SeqCst);
        seen.ui_thread.fetch_add(1, Ordering::SeqCst);
    })?;
    println!("subscribe ok exact=app.lifecycle.started");

    let seen = Arc::clone(&counts);
    app.on_event("app.worker.*", move |event| {
        assert_eq!(event, b"app.worker.progress", "prefix pattern mismatch");
        seen.prefix.fetch_add(1, Ordering::SeqCst);
        seen.ui_thread.fetch_add(1, Ordering::SeqCst);
    })?;
    println!("subscribe ok prefix=app.worker.*");

    let seen = Arc::clone(&counts);
    app.on_event_on(CallbackThread::Calling, "*", move |_event| {
        seen.wildcard.fetch_add(1, Ordering::SeqCst);
        seen.calling_thread.fetch_add(1, Ordering::SeqCst);
    })?;
    println!("subscribe ok wildcard=*");

    app.emit_event("app.lifecycle.started")?;
    println!("emit ok app.lifecycle.started");
    let first = runtime.drain(4096)?;
    assert!(first >= 1, "emit must queue a UI delivery");
    println!("drain ok");

    app.emit_event("app.worker.progress")?;
    println!("emit ok app.worker.progress");
    let second = runtime.drain(4096)?;
    assert!(second >= 1, "emit must queue a UI delivery");
    println!("drain ok");

    app.off_event(exact)?;
    println!("off ok exact-unregistered");
    let exact_at_off = counts.exact.load(Ordering::SeqCst);

    app.emit_event("app.lifecycle.started")?;
    println!("emit ok app.lifecycle.started");
    let third = runtime.drain(4096)?;
    assert!(third >= 1, "emit must queue a UI delivery");
    println!("drain ok");

    let exact = counts.exact.load(Ordering::SeqCst);
    let prefix = counts.prefix.load(Ordering::SeqCst);
    let wildcard = counts.wildcard.load(Ordering::SeqCst);
    let after_off = exact - exact_at_off;
    assert_eq!(exact, 1, "exact subscription fires on the first emit only");
    assert_eq!(prefix, 1, "prefix subscription fires on the second emit only");
    assert_eq!(wildcard, 3, "wildcard subscription fires on every emit");
    assert_eq!(after_off, 0, "nothing may fire for exact after unregister");
    println!("counts ok exact={exact} prefix={prefix} wildcard={wildcard} after-off={after_off}");

    let ui = counts.ui_thread.load(Ordering::SeqCst);
    let calling = counts.calling_thread.load(Ordering::SeqCst);
    assert_eq!(calling, 3, "CALLING-thread subscriber runs per emit");
    assert_eq!(ui, 2, "UI-thread subscribers run inside drain");
    println!("threads ok calling={calling} ui={ui}");

    println!("event bus ok");
    Ok(())
}
