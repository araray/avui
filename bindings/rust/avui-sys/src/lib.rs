//! Raw FFI bindings to the avui_c stable C ABI (AVUI-ABI-001…009).
//!
//! Every declaration in [`abi`] is generated from the canonical symbol
//! manifest `cpp/abi/avui_c_abi.json` by `generate.py`; do not hand-edit.
//! Constants and struct fields keep their C names so the headers
//! (`cpp/include/avui/c/*.h`) remain the documentation of record.
//!
//! All functions are unsafe to call: the caller must uphold the ownership,
//! lifetime, string (pointer+length UTF-8, embedded NULs preserved), and
//! size-gated struct contracts documented in the C headers. For a safe API
//! use the `avui` crate instead.

#![allow(non_camel_case_types)]
#![allow(non_upper_case_globals)]

mod abi;

pub use abi::*;

impl Default for avui_error_t {
    /// `AVUI_ERROR_INIT`: `size` pre-set to the full struct as compiled.
    fn default() -> Self {
        Self {
            size: core::mem::size_of::<Self>() as u32,
            code: 0,
            category: 0,
            retryable: 0,
            message: core::ptr::null(),
            message_len: 0,
            context_json: core::ptr::null(),
            context_json_len: 0,
            fatal: 0,
            code_string: core::ptr::null(),
            code_string_len: 0,
            internal_store: core::ptr::null_mut(),
        }
    }
}

impl Default for avui_error_cause_t {
    /// `AVUI_ERROR_CAUSE_INIT`.
    fn default() -> Self {
        Self {
            size: core::mem::size_of::<Self>() as u32,
            r#type: core::ptr::null(),
            type_len: 0,
            message: core::ptr::null(),
            message_len: 0,
        }
    }
}

impl Default for avui_runtime_options_t {
    /// `AVUI_RUNTIME_OPTIONS_INIT` (all defaults: inert, side-effect-free).
    fn default() -> Self {
        Self {
            size: core::mem::size_of::<Self>() as u32,
            app_id: core::ptr::null(),
            app_id_len: 0,
            worker_threads: 0,
            worker_queue_capacity: 0,
            max_backend_events_per_cycle: 0,
            max_idle_wait_ms: -1,
            log_sink: None,
            log_user_data: core::ptr::null_mut(),
        }
    }
}

impl Default for avui_terminal_options_t {
    /// `AVUI_TERMINAL_OPTIONS_INIT` (E1 input-mode defaults apply).
    fn default() -> Self {
        Self {
            size: core::mem::size_of::<Self>() as u32,
            input_mode_flags: 0,
            max_backend_events_per_cycle: 0,
            max_idle_wait_ms: -1,
            use_headless_backend: 0,
            headless_width: 0,
            headless_height: 0,
        }
    }
}

impl Default for avui_event_subscription_t {
    /// `AVUI_EVENT_SUBSCRIPTION_INIT` (thread: `AVUI_CALLBACK_THREAD_UI`).
    fn default() -> Self {
        Self {
            size: core::mem::size_of::<Self>() as u32,
            pattern: core::ptr::null(),
            pattern_len: 0,
            r#fn: None,
            user_data: core::ptr::null_mut(),
            thread: AVUI_CALLBACK_THREAD_UI,
        }
    }
}
