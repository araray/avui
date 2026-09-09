//! Structured errors projected from the Schema 12.1 `avui_error_t`.

use std::fmt;

use avui_sys as ffi;

/// Raw status of a fallible avui_c entry point. Only the non-`Ok` variants
/// ever surface inside [`Error`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Status {
    Ok,
    /// Domain/runtime failure.
    Error,
    /// Boundary contract violation (bad struct size, invalid UTF-8, ...).
    InvalidArgument,
    /// Unrecoverable; afterwards only destroy/release calls are meaningful
    /// for the involved handles.
    Fatal,
    /// A status this binding does not know (newer ABI minor).
    Unknown(i32),
}

impl Status {
    pub(crate) fn from_raw(raw: ffi::avui_status) -> Status {
        match raw {
            ffi::AVUI_STATUS_OK => Status::Ok,
            ffi::AVUI_STATUS_ERROR => Status::Error,
            ffi::AVUI_STATUS_INVALID_ARGUMENT => Status::InvalidArgument,
            ffi::AVUI_STATUS_FATAL => Status::Fatal,
            other => Status::Unknown(other),
        }
    }
}

/// Closed category set of Schema 12.1 (ordinals match `avui::ErrorCategory`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorCategory {
    Runtime,
    Config,
    Protocol,
    Io,
    Capability,
    /// A category this binding does not know (newer ABI minor).
    Unknown(i32),
}

impl ErrorCategory {
    fn from_raw(raw: i32) -> ErrorCategory {
        match raw {
            ffi::AVUI_ERROR_CATEGORY_RUNTIME => ErrorCategory::Runtime,
            ffi::AVUI_ERROR_CATEGORY_CONFIG => ErrorCategory::Config,
            ffi::AVUI_ERROR_CATEGORY_PROTOCOL => ErrorCategory::Protocol,
            ffi::AVUI_ERROR_CATEGORY_IO => ErrorCategory::Io,
            ffi::AVUI_ERROR_CATEGORY_CAPABILITY => ErrorCategory::Capability,
            other => ErrorCategory::Unknown(other),
        }
    }
}

/// One entry of the sanitized cause chain (outermost cause first).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ErrorCause {
    pub type_name: String,
    pub message: String,
}

/// Owned projection of a Schema 12.1 error. Strings are copied out of the
/// callee-owned storage before the next avui_c call, so an `Error` is plain
/// owned data: `Send + Sync`, `'static`, no lifetime ties.
#[derive(Debug, Clone)]
pub struct Error {
    pub status: Status,
    /// Stable string-mapped numeric code (FNV-1a of `code_string`).
    pub code: i32,
    /// Authoritative dotted code text, e.g. `terminal.already_acquired`.
    pub code_string: String,
    pub category: ErrorCategory,
    /// True when the failure is retryable after correction.
    pub retryable: bool,
    /// True when the failure is fatal-classified (see the C header).
    pub fatal: bool,
    pub message: String,
    /// Optional JSON object with structured context.
    pub context_json: Option<String>,
    pub causes: Vec<ErrorCause>,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code_string, self.message)
    }
}

impl std::error::Error for Error {}

/// Borrow a callee-owned pointer+length string as owned `String`.
///
/// # Safety
/// `ptr`/`len` must reference callee-owned storage valid for the duration of
/// this call (the C ABI guarantees this until the next fallible call on the
/// same thread).
unsafe fn copy_str(ptr: *const core::ffi::c_char, len: usize) -> String {
    if ptr.is_null() || len == 0 {
        return String::new();
    }
    let bytes = std::slice::from_raw_parts(ptr as *const u8, len);
    String::from_utf8_lossy(bytes).into_owned()
}

/// Convert a filled `avui_error_t` projection into an owned [`Error`].
///
/// Honors the size gate (AVUI-ABI-006): additive-tail fields are read only
/// when the callee's declared size covers them.
///
/// # Safety
/// `err` must be a projection filled by an avui_c call on the current thread
/// whose borrowed strings have not been invalidated yet.
pub(crate) unsafe fn error_from_projection(status: Status, err: &ffi::avui_error_t) -> Error {
    let declared = err.size as usize;
    let tail_covered = |offset: usize, width: usize| {
        declared >= 4 && offset + width <= declared
    };

    let message = copy_str(err.message, err.message_len);
    let context_json = if err.context_json.is_null() {
        None
    } else {
        Some(copy_str(err.context_json, err.context_json_len))
    };

    let (fatal, code_string) = if tail_covered(
        std::mem::offset_of!(ffi::avui_error_t, code_string_len),
        std::mem::size_of::<usize>(),
    ) {
        (err.fatal != 0, copy_str(err.code_string, err.code_string_len))
    } else {
        (false, String::new())
    };

    // Cause-chain accessors never disturb the last-error state; on a borrowed
    // projection they read the calling thread's error store, which is still
    // the error being projected here.
    let mut causes = Vec::new();
    let count = ffi::avui_error_cause_count(err);
    for index in 0..count {
        let mut raw = ffi::avui_error_cause_t::default();
        if ffi::avui_error_cause(err, index, &mut raw) == ffi::AVUI_STATUS_OK {
            causes.push(ErrorCause {
                type_name: copy_str(raw.r#type, raw.type_len),
                message: copy_str(raw.message, raw.message_len),
            });
        }
    }

    Error {
        status,
        code: err.code,
        code_string,
        category: ErrorCategory::from_raw(err.category),
        retryable: err.retryable != 0,
        fatal,
        message,
        context_json,
        causes,
    }
}

/// Run a fallible avui_c call, converting a non-OK status into [`Error`].
///
/// # Safety
/// `call` is invoked once with a pointer to a zeroed `AVUI_ERROR_INIT`
/// projection and must be an avui_c fallible entry point.
pub(crate) unsafe fn checked<F>(call: F) -> Result<(), Error>
where
    F: FnOnce(*mut ffi::avui_error_t) -> ffi::avui_status,
{
    let mut err = ffi::avui_error_t::default();
    let status = call(&mut err);
    if status == ffi::AVUI_STATUS_OK {
        Ok(())
    } else {
        Err(error_from_projection(Status::from_raw(status), &err))
    }
}
