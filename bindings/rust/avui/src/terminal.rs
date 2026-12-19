//! Terminal session handles (AVUI-REL-011/012).

use std::marker::PhantomData;
use std::ptr::NonNull;

use avui_sys as ffi;

use crate::error::{checked, Error};
use crate::runtime::Runtime;

/// Size-versioned per-acquisition terminal options. `Default` matches
/// `AVUI_TERMINAL_OPTIONS_INIT`: E1 input-mode defaults, bounds inherited
/// from the runtime, real backend.
#[derive(Debug, Clone)]
pub struct TerminalOptions {
    /// `AVUI_INPUT_MODE_*` bits; 0 leaves the E1 defaults in place.
    pub input_mode_flags: u32,
    /// 0 inherits the runtime bound.
    pub max_backend_events_per_cycle: u32,
    /// Negative inherits the runtime bound.
    pub max_idle_wait_ms: i64,
    /// Select the deterministic in-memory headless backend (golden tests and
    /// embedding without a TTY) instead of the runtime backend factory.
    pub use_headless_backend: bool,
    /// 0 selects 80.
    pub headless_width: u32,
    /// 0 selects 24.
    pub headless_height: u32,
}

impl Default for TerminalOptions {
    fn default() -> Self {
        TerminalOptions {
            input_mode_flags: 0,
            max_backend_events_per_cycle: 0,
            max_idle_wait_ms: -1,
            use_headless_backend: false,
            headless_width: 0,
            headless_height: 0,
        }
    }
}

impl TerminalOptions {
    /// Options selecting the headless backend at `width`×`height`.
    pub fn headless(width: u32, height: u32) -> Self {
        TerminalOptions {
            use_headless_backend: true,
            headless_width: width,
            headless_height: height,
            ..TerminalOptions::default()
        }
    }

    pub(crate) fn to_raw(&self) -> ffi::avui_terminal_options_t {
        ffi::avui_terminal_options_t {
            input_mode_flags: self.input_mode_flags,
            max_backend_events_per_cycle: self.max_backend_events_per_cycle,
            max_idle_wait_ms: self.max_idle_wait_ms,
            use_headless_backend: self.use_headless_backend as u32,
            headless_width: self.headless_width,
            headless_height: self.headless_height,
            ..ffi::avui_terminal_options_t::default()
        }
    }
}

/// Owned terminal session. Acquisition bound the calling thread as the UI
/// writer, so `Session` is deliberately neither `Send` nor `Sync`: moving it
/// across threads would falsify the writer identity the C ABI recorded.
///
/// `release` is idempotent and restores the prior terminal state before
/// returning; `Drop` releases (if needed) and destroys the handle. The
/// borrow of [`Runtime`] enforces child-before-parent destruction order.
pub struct Session<'rt> {
    pub(crate) handle: NonNull<ffi::avui_session_s>,
    pub(crate) _runtime: PhantomData<&'rt Runtime>,
}

impl Session<'_> {
    /// Release the terminal, restoring the prior terminal state before
    /// returning. Idempotent: the handle stays valid until drop.
    pub fn release(&mut self) {
        unsafe { ffi::avui_session_release(self.handle.as_ptr()) };
    }

    /// Host-driven resize through the session's backend; the runtime settles
    /// the matching view.resized notification before returning. Returns the
    /// effective post-resize `(cols, rows)`. Zero dimensions fail with
    /// [`Status::InvalidArgument`](crate::Status::InvalidArgument); a
    /// released session fails with the structured "terminal.not_acquired"
    /// error.
    pub fn resize(&mut self, cols: u32, rows: u32) -> Result<(u32, u32), Error> {
        let mut out_cols = 0u32;
        let mut out_rows = 0u32;
        let handle = self.handle.as_ptr();
        unsafe {
            checked(|err| {
                ffi::avui_session_resize(handle, cols, rows, &mut out_cols,
                                         &mut out_rows, err)
            })?;
        }
        Ok((out_cols, out_rows))
    }
}

impl Drop for Session<'_> {
    fn drop(&mut self) {
        unsafe { ffi::avui_session_destroy(self.handle.as_ptr()) };
    }
}
