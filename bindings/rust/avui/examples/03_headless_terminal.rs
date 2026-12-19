//! Headless terminal: acquisition with explicit input-mode flags, the
//! single-session-per-runtime contract, idempotent release,
//! re-acquisition after release (fresh application lifecycle),
//! host-driven resize with the effective size reported back, and
//! exactly-once destroy.
//!
//! Run with: cargo run -p avui --example 03_headless_terminal --quiet

use avui::{Runtime, Status, TerminalOptions};

fn main() -> Result<(), avui::Error> {
    println!("avui headless terminal");

    let runtime = Runtime::new()?;

    let mut options = TerminalOptions::headless(120, 30);
    options.input_mode_flags = avui::sys::AVUI_INPUT_MODE_BRACKETED_PASTE
        | avui::sys::AVUI_INPUT_MODE_FOCUS_EVENTS
        | avui::sys::AVUI_INPUT_MODE_MOUSE_SGR1006;
    assert_eq!(options.input_mode_flags, 7, "requested flag bits must be 7");
    assert!(options.use_headless_backend);
    assert_eq!((options.headless_width, options.headless_height), (120, 30));

    let mut session = runtime.acquire_terminal(&options)?;
    println!(
        "session ok acquired {}x{} headless",
        options.headless_width, options.headless_height
    );
    println!("flags ok requested={}", options.input_mode_flags);

    match runtime.acquire_terminal(&options) {
        Err(err) => {
            assert_eq!(err.code_string, "terminal.already_acquired");
            assert_eq!(err.status, Status::Error);
            assert_eq!(err.category, avui::ErrorCategory::Runtime);
            assert!(err.retryable, "duplicate acquisition is retryable");
            assert!(!err.fatal);
            println!("double-acquire ok error={}", err.code_string);
        }
        Ok(live) => {
            drop(live);
            panic!("second acquisition on a busy runtime unexpectedly succeeded");
        }
    }

    session.release();
    println!("release ok");

    session.release(); // idempotent: the handle stays valid for destroy
    println!("release ok idempotent");

    // Re-acquisition after release starts a fresh application lifecycle
    // (the released lifecycle stays terminated).
    let mut session = runtime.acquire_terminal(&options)?;
    println!("re-acquire ok after release");

    let (cols, rows) = session.resize(100, 30)?;
    assert_eq!((cols, rows), (100, 30));
    println!("resize ok {}x{} reported", cols, rows);

    match session.resize(0, 30) {
        Err(err) => {
            assert_eq!(err.status, Status::InvalidArgument);
            assert_eq!(err.code_string, "abi.invalid_argument");
            println!("resize zero rejected invalid-argument");
        }
        Ok((cols, rows)) => {
            let _ = (cols, rows);
            panic!("zero-dimension resize unexpectedly succeeded");
        }
    }

    session.release();
    println!("release ok re-acquired");

    match session.resize(100, 30) {
        Err(err) => {
            assert_eq!(err.status, Status::Error);
            assert_eq!(err.code_string, "terminal.not_acquired");
            println!("resize released rejected {}", err.code_string);
        }
        Ok((cols, rows)) => {
            let _ = (cols, rows);
            panic!("resize on a released session unexpectedly succeeded");
        }
    }

    drop(session); // release-if-needed + destroy, exactly once
    println!("destroy ok session re-acquired");

    println!("headless terminal ok");
    Ok(())
}
