// Internal helpers of the avui_c facade (AVUI-ABI-004/006/007/008). Not
// installed; nothing here is part of the stable surface — the canonical
// definition lives in cpp/include/avui/c/ and the generated manifest.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

#include <avui/c/error.h>

namespace avui::c_abi {

// Thread-local structured-error store behind the Schema 12.1 projection.
// `lit_*` are the no-allocation fallback used when the store itself runs
// out of memory while reporting an error.
struct ErrorStore {
    std::int32_t code = 0;
    std::int32_t category = 0;
    std::int32_t retryable = 0;
    std::int32_t fatal = 0;
    std::string code_string;
    std::string message;
    std::string context_json; // empty when absent
    const char* lit_code = nullptr;
    const char* lit_message = nullptr;
    std::vector<std::pair<std::string, std::string>> causes;
};

// The calling thread's last-error store. Every fallible facade entry point
// replaces it at most once; accessor entry points never touch it.
ErrorStore& thread_error_store() noexcept;

// Stable string-mapped numeric code (AVUI-ABI-007): 32-bit FNV-1a of the
// dotted code text. 0 is reserved for "no error"; a hash of 0 remaps to -1.
std::int32_t code_from_string(const char* data, std::size_t len) noexcept;
std::int32_t code_from_string(const std::string& text) noexcept;

// Strict UTF-8 validation (AVUI-ABI-004): rejects overlong forms,
// surrogates, and values above U+10FFFF. Embedded NUL bytes are valid.
bool utf8_valid(const char* data, std::size_t len) noexcept;

// Size-gated field access (AVUI-ABI-006): a field is present exactly when
// the caller's declared size covers it completely.
inline bool field_present(std::uint32_t declared_size, std::size_t offset,
                          std::size_t width) noexcept
{
    return declared_size >= 4 && offset + width <= declared_size;
}

// Reset the thread store to "no error" (never allocates, never throws).
void store_no_error() noexcept;

// Replace the thread store. Allocation failure while storing falls back to
// the pre-allocated literal "abi.allocation_failed" error, so an error is
// always reportable (AVUI-ABI-008).
avui_status store_error(std::int32_t category, std::int32_t retryable,
                        std::int32_t fatal, std::string code,
                        std::string message, std::string context_json,
                        std::vector<std::pair<std::string, std::string>> causes,
                        avui_status status) noexcept;

// No-allocation allocation-failure report: installs the literal fallback
// directly. Use from handlers that cannot afford to construct strings.
avui_status store_allocation_failed() noexcept;

// Project the thread store into the caller's struct, filling only the
// fields the declared size covers. The projection borrows store memory.
void fill_projection(avui_error_t* err) noexcept;

// Boundary-contract rejection helpers (fill the store and project it).
avui_status reject_null_pointer(avui_error_t* err, const char* field);
avui_status reject_struct_size(avui_error_t* err, const char* struct_name);
avui_status reject_invalid_utf8(avui_error_t* err, const char* field);

} // namespace avui::c_abi
