//! Contracts: the avui_alloc/avui_free pairing, embedded-NUL app ids, invalid
//! UTF-8 rejection, and the structured-error copy/clear lifecycle. The copy and
//! clear checks use the raw `avui::sys` surface because the high-level
//! `avui::Error` is already an owned projection with no clear operation.
//!
//! Run with: cargo run -p avui --example 04_contracts --quiet

use avui::{ErrorCategory, Runtime, RuntimeOptions, Status};
use avui::sys as sys;

/// FNV-1a of the dotted code text, matching the facade's stable code mapping
/// (0 reserved, a hash of 0 remapped to -1/0xFFFFFFFF).
fn fnv1a32(bytes: &[u8]) -> u32 {
    let mut hash = 0x811C_9DC5u32;
    for &byte in bytes {
        hash ^= u32::from(byte);
        hash = hash.wrapping_mul(0x0100_0193u32);
    }
    if hash == 0 {
        0xFFFF_FFFFu32
    } else {
        hash
    }
}

/// Copy a borrowed pointer+length string out of an error projection before the
/// next avui_c call can invalidate it.
unsafe fn projection_bytes(ptr: *const core::ffi::c_char, len: usize) -> Vec<u8> {
    if ptr.is_null() {
        Vec::new()
    } else {
        std::slice::from_raw_parts(ptr as *const u8, len).to_vec()
    }
}

fn main() -> Result<(), avui::Error> {
    println!("avui contracts");

    // (a) allocator pairing: a 64-byte block must be writable and freeable,
    // alloc(0) returns NULL, and free(NULL) is safe.
    let block = unsafe { sys::avui_alloc(64) };
    assert!(!block.is_null(), "avui_alloc(64) must return a block");
    unsafe {
        std::ptr::write_bytes(block as *mut u8, 0xA5, 64);
        for i in 0..64 {
            assert_eq!((block as *const u8).add(i).read(), 0xA5);
        }
        sys::avui_free(block);
        assert!(sys::avui_alloc(0).is_null(), "avui_alloc(0) returns NULL");
        sys::avui_free(std::ptr::null_mut());
    }
    println!("alloc ok pairing 64");

    // (b) embedded NUL preserved through the app-id roundtrip.
    let embedded: Vec<u8> = b"avui-examples\x00contracts-probe".to_vec();
    assert_eq!(embedded.len(), 29);
    let runtime = Runtime::with_options(RuntimeOptions::new().app_id_bytes(embedded.clone()))?;
    let roundtrip = runtime.app_id()?;
    assert_eq!(roundtrip, embedded, "embedded NUL must survive the roundtrip");
    assert_eq!(roundtrip.len(), 29);
    println!("utf8 ok embedded-nul roundtrip len={}", roundtrip.len());
    drop(runtime);

    // (c) invalid UTF-8 is rejected at create time, never truncated.
    let invalid: Vec<u8> = b"avui-examples\xffcontracts-probe".to_vec();
    let err = match Runtime::with_options(RuntimeOptions::new().app_id_bytes(invalid.clone())) {
        Ok(runtime) => {
            drop(runtime);
            panic!("runtime creation with invalid UTF-8 must fail");
        }
        Err(err) => err,
    };
    assert_eq!(err.code_string, "abi.invalid_utf8");
    assert_eq!(err.status, Status::InvalidArgument);
    assert_eq!(err.category, ErrorCategory::Runtime);
    assert!(!err.retryable);
    assert!(!err.fatal);
    assert!(err.causes.is_empty(), "boundary rejection carries no causes");
    assert_eq!(err.code, fnv1a32(b"abi.invalid_utf8") as i32);
    println!("utf8 ok invalid rejected error={}", err.code_string);

    // (d) raw-FFI error lifecycle: fill a borrowed projection with the same
    // failure, deep-copy it, compare, then release the owned copy.
    let mut raw_options = sys::avui_runtime_options_t::default();
    raw_options.app_id = invalid.as_ptr() as *const core::ffi::c_char;
    raw_options.app_id_len = invalid.len();
    let mut borrowed = sys::avui_error_t::default();
    let mut out: sys::avui_runtime_h = std::ptr::null_mut();
    let status = unsafe { sys::avui_runtime_create(&raw_options, &mut out, &mut borrowed) };
    assert_eq!(status, sys::AVUI_STATUS_INVALID_ARGUMENT);
    assert!(out.is_null(), "failed create must not yield a handle");

    let mut owned = sys::avui_error_t::default();
    assert_eq!(
        unsafe { sys::avui_error_copy(&borrowed, &mut owned) },
        sys::AVUI_STATUS_OK
    );
    assert!(!owned.internal_store.is_null(), "copy must attach an owned store");
    assert_eq!(owned.code, borrowed.code);
    assert_eq!(owned.category, borrowed.category);
    assert_eq!(owned.retryable, borrowed.retryable);
    assert_eq!(owned.fatal, borrowed.fatal);
    let (borrowed_code, owned_code) = unsafe {
        (
            projection_bytes(borrowed.code_string, borrowed.code_string_len),
            projection_bytes(owned.code_string, owned.code_string_len),
        )
    };
    assert_eq!(owned_code, borrowed_code);
    assert_eq!(owned_code, b"abi.invalid_utf8".to_vec());
    let (borrowed_message, owned_message) = unsafe {
        (
            projection_bytes(borrowed.message, borrowed.message_len),
            projection_bytes(owned.message, owned.message_len),
        )
    };
    assert_eq!(owned_message, borrowed_message);
    assert_eq!(
        unsafe { sys::avui_error_cause_count(&owned) },
        unsafe { sys::avui_error_cause_count(&borrowed) }
    );
    println!("error ok copy roundtrip");

    unsafe { sys::avui_error_free_contents(&mut owned) };
    assert_eq!(owned.code, 0, "freed projection must read as no error");
    assert!(owned.internal_store.is_null());
    assert!(owned.message.is_null() && owned.message_len == 0);
    assert!(owned.code_string.is_null() && owned.code_string_len == 0);
    assert_eq!(unsafe { sys::avui_error_cause_count(&owned) }, 0);
    println!("error ok cleared");

    println!("contracts ok");
    Ok(())
}
