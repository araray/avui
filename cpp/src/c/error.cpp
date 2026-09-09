// Structured error object and allocator of the avui_c facade (AVUI-ABI-004,
// AVUI-ABI-007, AVUI-ABI-008; spec file 11 §12.3.1, Schema 12.1).
//
// The thread-local store is the single owner of every borrowed error
// projection; avui_error_copy deep-copies into a caller-owned OwnedStore
// released by avui_error_free_contents. Nothing here throws across the
// boundary: allocation failure while reporting falls back to pre-allocated
// literal storage so the deterministic "abi.allocation_failed" error is
// always available.
#include <avui/c/error.h>

#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <new>
#include <string>
#include <utility>

#include "detail.hpp"

namespace avui::c_abi {

namespace {

constexpr std::int32_t kFnv1a32Offset = static_cast<std::int32_t>(0x811C9DC5u);
constexpr std::uint32_t kFnv1a32Prime = 0x01000193u;
constexpr std::uint32_t kOwnedStoreMagic = 0xA051E001u;

// Caller-owned deep copy produced by avui_error_copy; referenced through
// avui_error_t::internal_store and released by avui_error_free_contents.
struct OwnedStore {
    std::uint32_t magic = kOwnedStoreMagic;
    ErrorStore store;
};

void set_literal_fallback(ErrorStore& store) noexcept
{
    // No allocation may happen here: this path runs when the store itself
    // could not allocate.
    store.code_string.clear();
    store.message.clear();
    store.context_json.clear();
    store.causes.clear();
    store.lit_code = "abi.allocation_failed";
    store.lit_message = "allocation failure while reporting an error";
    store.code = code_from_string(store.lit_code, std::strlen(store.lit_code));
    store.category = AVUI_ERROR_CATEGORY_RUNTIME;
    store.retryable = 0;
    store.fatal = 0;
}

std::size_t lit_length(const char* text) noexcept
{
    return text != nullptr ? std::strlen(text) : 0;
}

} // namespace

ErrorStore& thread_error_store() noexcept
{
    // function-local thread_local: constructed on first use per thread.
    static thread_local ErrorStore store;
    return store;
}

std::int32_t code_from_string(const char* data, std::size_t len) noexcept
{
    std::uint32_t hash = static_cast<std::uint32_t>(kFnv1a32Offset);
    for (std::size_t i = 0; i < len; ++i) {
        hash ^= static_cast<unsigned char>(data[i]);
        hash *= kFnv1a32Prime;
    }
    if (hash == 0) {
        hash = 0xFFFFFFFFu; // 0 is reserved for "no error"
    }
    return static_cast<std::int32_t>(hash);
}

std::int32_t code_from_string(const std::string& text) noexcept
{
    return code_from_string(text.data(), text.size());
}

bool utf8_valid(const char* data, std::size_t len) noexcept
{
    std::size_t i = 0;
    while (i < len) {
        const auto lead = static_cast<unsigned char>(data[i]);
        if (lead <= 0x7F) { // includes the embedded NUL byte
            ++i;
            continue;
        }
        std::uint32_t value = 0;
        std::size_t continuation = 0;
        std::uint32_t minimum = 0;
        if (lead >= 0xC2 && lead <= 0xDF) {
            value = lead & 0x1Fu;
            continuation = 1;
            minimum = 0x80;
        } else if (lead >= 0xE0 && lead <= 0xEF) {
            value = lead & 0x0Fu;
            continuation = 2;
            minimum = 0x800;
        } else if (lead >= 0xF0 && lead <= 0xF4) {
            value = lead & 0x07u;
            continuation = 3;
            minimum = 0x10000;
        } else {
            return false; // 0x80-0xC1, 0xF5-0xFF
        }
        if (i + continuation >= len) {
            return false;
        }
        for (std::size_t k = 1; k <= continuation; ++k) {
            const auto trail = static_cast<unsigned char>(data[i + k]);
            if (trail < 0x80 || trail > 0xBF) {
                return false;
            }
            value = (value << 6) | (trail & 0x3Fu);
        }
        if (value < minimum || value > 0x10FFFF
            || (value >= 0xD800 && value <= 0xDFFF)) {
            return false;
        }
        i += continuation + 1;
    }
    return true;
}

void store_no_error() noexcept
{
    ErrorStore& store = thread_error_store();
    store.code = 0;
    store.category = 0;
    store.retryable = 0;
    store.fatal = 0;
    store.code_string.clear();
    store.message.clear();
    store.context_json.clear();
    store.lit_code = nullptr;
    store.lit_message = nullptr;
    store.causes.clear();
}

avui_status store_error(std::int32_t category, std::int32_t retryable,
                        std::int32_t fatal, std::string code,
                        std::string message, std::string context_json,
                        std::vector<std::pair<std::string, std::string>> causes,
                        avui_status status) noexcept
{
    ErrorStore& store = thread_error_store();
    store.lit_code = nullptr;
    store.lit_message = nullptr;
    try {
        store.category = category;
        store.retryable = retryable;
        store.fatal = fatal;
        store.code_string = std::move(code);
        store.message = std::move(message);
        store.context_json = std::move(context_json);
        store.causes = std::move(causes);
        store.code = code_from_string(store.code_string);
    } catch (...) {
        set_literal_fallback(store);
    }
    return status;
}

avui_status store_allocation_failed() noexcept
{
    set_literal_fallback(thread_error_store());
    return AVUI_STATUS_ERROR;
}

void fill_projection(avui_error_t* err) noexcept
{
    if (err == nullptr || err->size < 4) {
        return;
    }
    const ErrorStore& store = thread_error_store();
    const std::uint32_t size = err->size;
    const char* code_text = store.lit_code != nullptr ? store.lit_code
                                                      : store.code_string.data();
    const std::size_t code_len = store.lit_code != nullptr
        ? lit_length(store.lit_code)
        : store.code_string.size();
    const char* message_text = store.lit_message != nullptr
        ? store.lit_message
        : store.message.data();
    const std::size_t message_len = store.lit_message != nullptr
        ? lit_length(store.lit_message)
        : store.message.size();

    if (field_present(size, offsetof(avui_error_t, code), sizeof(err->code))) {
        err->code = store.code;
    }
    if (field_present(size, offsetof(avui_error_t, category),
                      sizeof(err->category))) {
        err->category = store.category;
    }
    if (field_present(size, offsetof(avui_error_t, retryable),
                      sizeof(err->retryable))) {
        err->retryable = store.retryable;
    }
    if (field_present(size, offsetof(avui_error_t, message),
                      sizeof(err->message))) {
        err->message = message_len != 0 ? message_text : nullptr;
    }
    if (field_present(size, offsetof(avui_error_t, message_len),
                      sizeof(err->message_len))) {
        err->message_len = message_len;
    }
    if (field_present(size, offsetof(avui_error_t, context_json),
                      sizeof(err->context_json))) {
        err->context_json =
            store.context_json.empty() ? nullptr : store.context_json.data();
    }
    if (field_present(size, offsetof(avui_error_t, context_json_len),
                      sizeof(err->context_json_len))) {
        err->context_json_len = store.context_json.size();
    }
    if (field_present(size, offsetof(avui_error_t, fatal),
                      sizeof(err->fatal))) {
        err->fatal = store.fatal;
    }
    if (field_present(size, offsetof(avui_error_t, code_string),
                      sizeof(err->code_string))) {
        err->code_string = code_len != 0 ? code_text : nullptr;
    }
    if (field_present(size, offsetof(avui_error_t, code_string_len),
                      sizeof(err->code_string_len))) {
        err->code_string_len = code_len;
    }
    if (field_present(size, offsetof(avui_error_t, internal_store),
                      sizeof(err->internal_store))) {
        err->internal_store = nullptr; // borrowed projection
    }
}

avui_status reject_null_pointer(avui_error_t* err, const char* field)
{
    const avui_status status =
        store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0, "abi.null_pointer",
                    std::string("null data pointer with nonzero length: ")
                        .append(field != nullptr ? field : "?"),
                    "", {}, AVUI_STATUS_INVALID_ARGUMENT);
    fill_projection(err);
    return status;
}

avui_status reject_struct_size(avui_error_t* err,
                               const char* struct_name)
{
    const avui_status status =
        store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0, "abi.struct_size",
                    std::string("declared struct size is too small: ")
                        .append(struct_name != nullptr ? struct_name : "?"),
                    "", {}, AVUI_STATUS_INVALID_ARGUMENT);
    fill_projection(err);
    return status;
}

avui_status reject_invalid_utf8(avui_error_t* err, const char* field)
{
    const avui_status status =
        store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0, "abi.invalid_utf8",
                    std::string("invalid UTF-8 in field: ")
                        .append(field != nullptr ? field : "?"),
                    "", {}, AVUI_STATUS_INVALID_ARGUMENT);
    fill_projection(err);
    return status;
}

} // namespace avui::c_abi

extern "C" {

void* AVUI_C_CALL avui_alloc(size_t size)
{
    if (size == 0) {
        return nullptr;
    }
    return std::malloc(size); // never throws
}

void AVUI_C_CALL avui_free(void* ptr)
{
    std::free(ptr); // free(nullptr) is defined
}

void AVUI_C_CALL avui_error_clear(avui_error_t* err)
{
    if (err == nullptr || err->size < 4) {
        return;
    }
    // Zero every field the declared size covers except `size` itself.
    const std::uint32_t size = err->size;
    char* base = reinterpret_cast<char*>(err);
    const std::size_t covered =
        size < sizeof(avui_error_t) ? size : sizeof(avui_error_t);
    if (covered > sizeof(err->size)) {
        std::memset(base + sizeof(err->size), 0, covered - sizeof(err->size));
    }
}

avui_status AVUI_C_CALL avui_error_copy(const avui_error_t* src,
                                        avui_error_t* dst)
{
    using namespace avui::c_abi;
    if (dst == nullptr || dst->size < sizeof(avui_error_t)) {
        // The destination cannot record an owned store; nothing else can be
        // reported through it either.
        return AVUI_STATUS_INVALID_ARGUMENT;
    }
    try {
    const ErrorStore* source = &thread_error_store();
    if (src != nullptr && src->size >= sizeof(avui_error_t)
        && src->internal_store != nullptr) {
        const auto* owned = static_cast<const OwnedStore*>(src->internal_store);
        if (owned->magic == kOwnedStoreMagic) {
            source = &owned->store;
        }
    }
    OwnedStore* owned = new (std::nothrow) OwnedStore();
    if (owned == nullptr) {
        store_allocation_failed();
        avui_error_clear(dst);
        fill_projection(dst);
        return AVUI_STATUS_ERROR;
    }
    try {
        owned->store.code = source->code;
        owned->store.category = source->category;
        owned->store.retryable = source->retryable;
        owned->store.fatal = source->fatal;
        owned->store.code_string = source->lit_code != nullptr
            ? source->lit_code
            : source->code_string;
        owned->store.message =
            source->lit_message != nullptr ? source->lit_message
                                           : source->message;
        owned->store.context_json = source->context_json;
        owned->store.causes = source->causes;
    } catch (...) {
        delete owned;
        store_allocation_failed();
        avui_error_clear(dst);
        fill_projection(dst);
        return AVUI_STATUS_ERROR;
    }
    // Fill dst from the owned store directly (borrowed pointers into it).
    dst->code = owned->store.code;
    dst->category = owned->store.category;
    dst->retryable = owned->store.retryable;
    dst->message = owned->store.message.empty() ? nullptr
                                                : owned->store.message.data();
    dst->message_len = owned->store.message.size();
    dst->context_json = owned->store.context_json.empty()
        ? nullptr
        : owned->store.context_json.data();
    dst->context_json_len = owned->store.context_json.size();
    dst->fatal = owned->store.fatal;
    dst->code_string = owned->store.code_string.empty()
        ? nullptr
        : owned->store.code_string.data();
    dst->code_string_len = owned->store.code_string.size();
    dst->internal_store = owned;
    return AVUI_STATUS_OK;
    } catch (...) {
        store_allocation_failed();
        avui_error_clear(dst);
        fill_projection(dst);
        return AVUI_STATUS_ERROR;
    }
}

void AVUI_C_CALL avui_error_free_contents(avui_error_t* err)
{
    if (err == nullptr || err->size < sizeof(avui_error_t)) {
        return;
    }
    auto* owned = static_cast<avui::c_abi::OwnedStore*>(err->internal_store);
    if (owned != nullptr) {
        if (owned->magic == avui::c_abi::kOwnedStoreMagic) {
            owned->magic = 0;
            delete owned;
        }
        err->internal_store = nullptr;
    }
    avui_error_clear(err);
}

uint32_t AVUI_C_CALL avui_error_cause_count(const avui_error_t* err)
{
    using namespace avui::c_abi;
    const ErrorStore* source = &thread_error_store();
    if (err != nullptr && err->size >= sizeof(avui_error_t)
        && err->internal_store != nullptr) {
        const auto* owned = static_cast<const OwnedStore*>(err->internal_store);
        if (owned->magic == kOwnedStoreMagic) {
            source = &owned->store;
        }
    }
    return static_cast<uint32_t>(source->causes.size());
}

avui_status AVUI_C_CALL avui_error_cause(const avui_error_t* err,
                                         uint32_t index,
                                         avui_error_cause_t* out)
{
    using namespace avui::c_abi;
    if (out == nullptr || out->size < 4) {
        return AVUI_STATUS_INVALID_ARGUMENT;
    }
    const ErrorStore* source = &thread_error_store();
    if (err != nullptr && err->size >= sizeof(avui_error_t)
        && err->internal_store != nullptr) {
        const auto* owned = static_cast<const OwnedStore*>(err->internal_store);
        if (owned->magic == kOwnedStoreMagic) {
            source = &owned->store;
        }
    }
    if (index >= source->causes.size()) {
        avui_error_cause_t cleared = AVUI_ERROR_CAUSE_INIT;
        if (out->size >= sizeof(avui_error_cause_t)) {
            *out = cleared;
        } else {
            out->type = nullptr;
            out->type_len = 0;
        }
        return AVUI_STATUS_INVALID_ARGUMENT;
    }
    const auto& cause = source->causes[index];
    if (field_present(out->size, offsetof(avui_error_cause_t, type),
                      sizeof(out->type))) {
        out->type = cause.first.empty() ? nullptr : cause.first.data();
    }
    if (field_present(out->size, offsetof(avui_error_cause_t, type_len),
                      sizeof(out->type_len))) {
        out->type_len = cause.first.size();
    }
    if (field_present(out->size, offsetof(avui_error_cause_t, message),
                      sizeof(out->message))) {
        out->message = cause.second.empty() ? nullptr : cause.second.data();
    }
    if (field_present(out->size, offsetof(avui_error_cause_t, message_len),
                      sizeof(out->message_len))) {
        out->message_len = cause.second.size();
    }
    return AVUI_STATUS_OK;
}

} // extern "C"
