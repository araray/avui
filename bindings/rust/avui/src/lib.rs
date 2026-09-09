//! Safe Rust wrapper over the avui_c stable C ABI (B05-R1, AVUI-ABI-011).
//!
//! Covers: RAII ownership of the opaque handles, lifetimes that enforce the
//! child-before-parent destruction order, `Send`/`Sync` impls that mirror the
//! C ABI's documented threading contracts, callback trampolines with panic
//! containment, structured Schema 12.1 errors, pointer+length UTF-8 string
//! rules (embedded NULs preserved, invalid UTF-8 rejected), and ABI
//! version/feature probing.
//!
//! ```no_run
//! use avui::{CallbackThread, Runtime, TerminalOptions};
//!
//! # fn main() -> Result<(), avui::Error> {
//! assert!(avui::is_compatible());
//! let runtime = Runtime::new()?;
//! let app = runtime.app()?;
//! let subscription = app.on_event("demo.*", |event| {
//!     println!("event: {}", String::from_utf8_lossy(event));
//! })?;
//! let mut session = runtime.acquire_terminal(&TerminalOptions::headless(100, 30))?;
//! app.emit_event("demo.start")?;
//! runtime.drain(16)?; // runs queued Ui-thread callbacks
//! app.off_event(subscription)?;
//! session.release();
//! # Ok(())
//! # }
//! ```

mod error;
mod runtime;
mod terminal;

pub use error::{Error, ErrorCategory, ErrorCause, Status};
pub use runtime::{App, CallbackThread, Runtime, RuntimeOptions, Subscription};
pub use terminal::{Session, TerminalOptions};

/// Raw FFI surface, re-exported for escape hatches and constant access
/// (e.g. `sys::AVUI_INPUT_MODE_KITTY_KEYBOARD`).
pub use avui_sys as sys;

/// ABI major this binding was compiled against.
pub const ABI_MAJOR: u32 = sys::AVUI_C_ABI_MAJOR;
/// ABI minor this binding was compiled against.
pub const ABI_MINOR: u32 = sys::AVUI_C_ABI_MINOR;

/// Packed ABI version of the loaded library: `major << 16 | minor`. Never
/// fails; callable before any other entry point.
pub fn abi_version() -> u32 {
    unsafe { sys::avui_abi_version() }
}

/// `(major, minor)` of the loaded library.
pub fn abi_major_minor() -> (u32, u32) {
    let packed = abi_version();
    (packed >> 16, packed & 0xFFFF)
}

/// Compatibility rule of the versioned ABI: same major, and the loaded
/// minor is at least the one this binding was compiled against (within a
/// major every change is additive).
// The minor floor is a no-op while ABI_MINOR == 0; it becomes meaningful
// when the binding is regenerated against a newer minor.
#[allow(clippy::absurd_extreme_comparisons)]
pub fn is_compatible() -> bool {
    let (major, minor) = abi_major_minor();
    major == ABI_MAJOR && minor >= ABI_MINOR
}

/// Feature probe: whether the loaded library provides every entry point and
/// struct tail of ABI minor `required_minor` (same major assumed).
pub fn supports_minor(required_minor: u32) -> bool {
    let (major, minor) = abi_major_minor();
    major == ABI_MAJOR && minor >= required_minor
}
