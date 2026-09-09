/* Structured error object of the avui_c facade — Schema 12.1 (AVUI-ABI-007,
 * AVUI-ABI-008; spec file 11 §12.3.1), projecting the avui.error/v1 root
 * (spec file 14 §15.1.2).
 *
 * Status discipline: every fallible entry point returns an avui_status and,
 * on any non-OK value, also fills the caller-provided avui_error_t (when one
 * is given). A bare status integer is never the only error channel.
 *
 * Lifetime discipline: the strings in a filled avui_error_t are owned by the
 * callee and remain valid until the next fallible avui_c call on the same
 * thread, or until the copied-from storage is freed. avui_error_copy()
 * transfers ownership to the caller; owned buffers are released with
 * avui_error_free_contents(). The accessor entry points (avui_error_*,
 * avui_alloc/avui_free, avui_abi_version) never disturb the calling thread's
 * last-error state.
 *
 * Fatal classification: AVUI_STATUS_FATAL reports an unrecoverable failure
 * (an avui::Error whose scope is the application, or a non-avui exception
 * contained at the boundary); after it, only destroy/release entry points
 * remain meaningful for the involved handles. Allocation failure is reported
 * as AVUI_STATUS_ERROR with the deterministic code string
 * "abi.allocation_failed" even when the error store itself cannot allocate.
 */
#ifndef AVUI_C_ERROR_H
#define AVUI_C_ERROR_H

#include <stddef.h>
#include <stdint.h>

#include <avui/c/export.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum avui_status {
    AVUI_STATUS_OK = 0,
    /* Domain/runtime failure; the avui_error_t projection is filled. */
    AVUI_STATUS_ERROR = 1,
    /* Boundary contract violation (NULL out pointer, bad struct size,
     * invalid UTF-8); the avui_error_t projection is filled. */
    AVUI_STATUS_INVALID_ARGUMENT = 2,
    /* Unrecoverable failure; see the fatal classification note above. */
    AVUI_STATUS_FATAL = 3
} avui_status;

/* Closed category set of Schema 12.1 (ordinals match avui::ErrorCategory). */
typedef enum avui_error_category {
    AVUI_ERROR_CATEGORY_RUNTIME = 0,
    AVUI_ERROR_CATEGORY_CONFIG = 1,
    AVUI_ERROR_CATEGORY_PROTOCOL = 2,
    AVUI_ERROR_CATEGORY_IO = 3,
    AVUI_ERROR_CATEGORY_CAPABILITY = 4
} avui_error_category;

/* The Schema 12.1 error projection. Callers set `size` to the sizeof the
 * struct as they compiled it; the callee fills fields only up to the
 * declared size, so trailing fields are additive (AVUI-ABI-006). Fields the
 * declared size does not cover are left untouched.
 *
 * `code` is the stable string-mapped numeric code: the 32-bit FNV-1a hash
 * of `code_string` cast to int32_t (0 is reserved for "no error"; a hash of
 * 0 is remapped to -1). `code_string` is the authoritative dotted text.
 */
typedef struct avui_error {
    uint32_t size;         /* in: sizeof(avui_error_t) as known by the caller */
    int32_t code;          /* stable string-mapped code; 0 when no error */
    int32_t category;      /* avui_error_category */
    int32_t retryable;     /* 0 = final, 1 = retryable after correction */
    const char* message;   /* UTF-8, length in message_len, callee-owned */
    size_t message_len;
    const char* context_json; /* optional JSON object, callee-owned, may be NULL */
    size_t context_json_len;
    /* --- additive tail (filled only when `size` covers the field) --- */
    int32_t fatal;              /* 1 when the failure is fatal-classified */
    const char* code_string;    /* stable dotted code text, callee-owned */
    size_t code_string_len;
    void* internal_store;       /* callee bookkeeping; do not read or write */
} avui_error_t;

/* Zero-initializer: avui_error_t err = AVUI_ERROR_INIT; */
#define AVUI_ERROR_INIT \
    {                   \
        (uint32_t)sizeof(avui_error_t), 0, 0, 0, NULL, 0, NULL, 0, 0, NULL, 0, NULL \
    }

/* One entry of the sanitized cause chain (deterministic index order: the
 * outermost cause first, matching the avui.error/v1 causeChain order). */
typedef struct avui_error_cause {
    uint32_t size; /* in: sizeof(avui_error_cause_t) */
    const char* type;
    size_t type_len;
    const char* message;
    size_t message_len;
} avui_error_cause_t;

#define AVUI_ERROR_CAUSE_INIT \
    {                         \
        (uint32_t)sizeof(avui_error_cause_t), NULL, 0, NULL, 0 \
    }

/* The AVUI allocator pair. Every buffer whose ownership transfers to the
 * caller (avui_error_copy, avui_runtime_app_id_copy, ...) is allocated with
 * avui_alloc and must be released with avui_free, so hosts on a different
 * CRT stay correct. avui_alloc(0) returns NULL; failure returns NULL. */
AVUI_C_API void* AVUI_C_CALL avui_alloc(size_t size);
AVUI_C_API void AVUI_C_CALL avui_free(void* ptr); /* NULL-safe */

/* Reset an error projection to "no error". NULL-safe. Does not free an
 * owned copy — call avui_error_free_contents() first for those. */
AVUI_C_API void AVUI_C_CALL avui_error_clear(avui_error_t* err);

/* Deep-copy an error projection into caller-owned storage (AVUI-alloc'd
 * buffers; release with avui_error_free_contents). `src` may be NULL, which
 * copies the calling thread's last error; an absent last error copies as
 * "no error". `dst->size` must cover the full current struct. */
AVUI_C_API avui_status AVUI_C_CALL avui_error_copy(const avui_error_t* src,
                                                   avui_error_t* dst);

/* Release the owned buffers of a projection filled by avui_error_copy and
 * reset it to "no error". NULL-safe; a no-op on borrowed projections. */
AVUI_C_API void AVUI_C_CALL avui_error_free_contents(avui_error_t* err);

/* Deterministic cause-chain access. `err` may be NULL, which reads the
 * calling thread's last error; a projection from avui_error_copy reads its
 * owned chain. Returns 0 when there is no error or no chain. */
AVUI_C_API uint32_t AVUI_C_CALL avui_error_cause_count(const avui_error_t* err);

/* Copy cause `index` into `out`; the strings are borrowed and share the
 * lifetime rules of the error they were read from. Fails with
 * AVUI_STATUS_INVALID_ARGUMENT when `index` is out of range. */
AVUI_C_API avui_status AVUI_C_CALL avui_error_cause(const avui_error_t* err,
                                                    uint32_t index,
                                                    avui_error_cause_t* out);

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* AVUI_C_ERROR_H */
