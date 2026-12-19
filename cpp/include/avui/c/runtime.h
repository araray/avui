/* Runtime, application, and terminal-session surface of the avui_c facade
 * (AVUI-ABI-001…009; spec file 11 §12.3.1), wrapping the stable native
 * embedding API of spec file 11 §12.2 (avui::Runtime / avui::TerminalSession).
 *
 * Ownership contract (RAT §7, AVUI-ABI-002/003): every handle is an opaque
 * pointer to an incomplete type. The caller owns every handle returned from
 * a create/acquire entry point and destroys it exactly once with the paired
 * destroy function; destroy functions are NULL-safe. Destruction order is
 * child-before-parent: sessions, then app handles, then the runtime. A
 * runtime destroyed with live app handles detaches them (later calls on a
 * detached handle fail with the structured "abi.handle_detached" error);
 * a live session is released best-effort.
 *
 * String contract (AVUI-ABI-004): every string crossing the ABI is a
 * pointer+length UTF-8 buffer. Embedded NUL bytes are preserved. Invalid
 * UTF-8 is rejected with AVUI_STATUS_INVALID_ARGUMENT and the structured
 * "abi.invalid_utf8" error — never truncated or silently sanitized. A NULL
 * pointer with a nonzero length is "abi.null_pointer"; NULL with length 0
 * is the empty string. Input buffers are borrowed for the duration of the
 * call; output buffers are callee-owned until the next call on the same
 * thread unless returned through an explicit _copy entry point.
 *
 * Struct contract (AVUI-ABI-006): every input/output struct begins with an
 * explicit `size` field. The callee reads only fields the caller's declared
 * size covers (absent fields take their documented defaults) and ignores
 * any declared tail beyond its own sizeof, so old callers link against new
 * libraries and vice versa. A declared size smaller than the size field
 * itself is "abi.struct_size".
 */
#ifndef AVUI_C_RUNTIME_H
#define AVUI_C_RUNTIME_H

#include <stddef.h>
#include <stdint.h>

#include <avui/c/error.h>
#include <avui/c/export.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Opaque handles (incomplete types; no C++ layout crosses the boundary). */
typedef struct avui_runtime_s* avui_runtime_h;
typedef struct avui_session_s* avui_session_h;
typedef struct avui_app_s* avui_app_h;

/* Host diagnostics sink (avui::RuntimeOptions::log_sink). Invoked on
 * runtime-internal threads (never concurrently with itself for one runtime);
 * must not block on UI state. `level` is the avui::observability::LogLevel
 * ordinal (0=debug … 3=error). `message` is borrowed for the call. */
typedef void(AVUI_C_CALL* avui_log_fn)(void* user_data, int32_t level,
                                       const char* message,
                                       size_t message_len);

/* Size-versioned runtime options. Every field may be absent (declared size
 * too small) or zero/NULL, selecting the documented default; the defaults
 * are inert and side-effect-free (AVUI-CPP-017). */
typedef struct avui_runtime_options {
    uint32_t size; /* in: sizeof(avui_runtime_options_t) as known by caller */
    const char* app_id;   /* borrowed UTF-8; NULL -> "avui.embedded" */
    size_t app_id_len;
    uint32_t worker_threads;         /* 0 -> bounded default pool */
    uint32_t worker_queue_capacity;  /* 0 -> bounded default capacity */
    uint32_t max_backend_events_per_cycle; /* 0 -> default */
    int64_t max_idle_wait_ms;        /* negative -> default */
    avui_log_fn log_sink;            /* NULL -> diagnostics dropped */
    void* log_user_data;             /* caller-owned; passed to log_sink */
} avui_runtime_options_t;

#define AVUI_RUNTIME_OPTIONS_INIT \
    {                             \
        (uint32_t)sizeof(avui_runtime_options_t), NULL, 0, 0, 0, 0, -1, NULL, NULL \
    }

/* Input-mode bits negotiated at terminal acquisition (avui::backend::
 * InputModes). When the field is absent the E1 defaults apply (all four
 * requested; unsupported modes drop out at discovery). */
enum {
    AVUI_INPUT_MODE_BRACKETED_PASTE = 1u << 0,
    AVUI_INPUT_MODE_FOCUS_EVENTS = 1u << 1,
    AVUI_INPUT_MODE_MOUSE_SGR1006 = 1u << 2,
    AVUI_INPUT_MODE_KITTY_KEYBOARD = 1u << 3
};

/* Size-versioned per-acquisition terminal options. */
typedef struct avui_terminal_options {
    uint32_t size; /* in: sizeof(avui_terminal_options_t) as known by caller */
    uint32_t input_mode_flags; /* AVUI_INPUT_MODE_* bits; absent -> defaults */
    uint32_t max_backend_events_per_cycle; /* 0 -> inherit the runtime bound */
    int64_t max_idle_wait_ms; /* negative -> inherit the runtime bound */
    /* 1 selects the deterministic in-memory headless backend (golden tests
     * and embedding without a TTY) instead of the runtime backend factory. */
    uint32_t use_headless_backend;
    uint32_t headless_width;  /* 0 -> 80 */
    uint32_t headless_height; /* 0 -> 24 */
} avui_terminal_options_t;

#define AVUI_TERMINAL_OPTIONS_INIT \
    {                              \
        (uint32_t)sizeof(avui_terminal_options_t), 0, 0, -1, 0, 0, 0 \
    }

/* Declared invoking thread of a callback registration (AVUI-ABI-005). */
typedef enum avui_callback_thread {
    /* Default: the runtime/UI thread — the thread running the run loop, or
     * the thread inside avui_runtime_drain when no terminal session drives
     * the queue. Preserves the single-writer invariant. */
    AVUI_CALLBACK_THREAD_UI = 0,
    /* The thread calling avui_app_emit_event: the callback runs
     * synchronously before the emit call returns. */
    AVUI_CALLBACK_THREAD_CALLING = 1
} avui_callback_thread;

/* Event callback trampoline. `user_data` is caller-owned. `event_utf8` is
 * the length-bearing UTF-8 event name (embedded NULs preserved), borrowed
 * for the duration of the invocation. */
typedef void(AVUI_C_CALL* avui_event_fn)(void* user_data,
                                         const char* event_utf8,
                                         size_t event_len);

/* Size-versioned event subscription. */
typedef struct avui_event_subscription {
    uint32_t size; /* in: sizeof(avui_event_subscription_t) */
    const char* pattern; /* borrowed UTF-8; see avui_on_event */
    size_t pattern_len;
    avui_event_fn fn;
    void* user_data;
    int32_t thread; /* avui_callback_thread; absent -> AVUI_CALLBACK_THREAD_UI */
} avui_event_subscription_t;

#define AVUI_EVENT_SUBSCRIPTION_INIT \
    {                                \
        (uint32_t)sizeof(avui_event_subscription_t), NULL, 0, NULL, NULL, 0 \
    }

/* --- runtime lifecycle --- */

/* Create a runtime. Side-effect-free (AVUI-CPP-017): no terminal, thread,
 * signal, locale, stdio, network, or filesystem interaction. `opts` may be
 * NULL (all defaults). On success *out owns the new handle. */
AVUI_C_API avui_status AVUI_C_CALL
avui_runtime_create(const avui_runtime_options_t* opts, avui_runtime_h* out,
                    avui_error_t* err);

/* Destroy a runtime. NULL-safe; exactly-once per owned handle. Detaches any
 * live app handles and best-effort releases a live session. */
AVUI_C_API void AVUI_C_CALL avui_runtime_destroy(avui_runtime_h rt);

/* Owned copy of the runtime's application id. *out_ptr is avui_alloc'd with
 * an extra NUL terminator (not counted in *out_len; embedded NULs from the
 * id itself are preserved); release with avui_free. */
AVUI_C_API avui_status AVUI_C_CALL
avui_runtime_app_id_copy(avui_runtime_h rt, char** out_ptr, size_t* out_len,
                         avui_error_t* err);

/* Thread-safe shutdown request entering queue lane 0 (the emergency lane);
 * never makes the calling thread a terminal writer. */
AVUI_C_API avui_status AVUI_C_CALL
avui_runtime_request_shutdown(avui_runtime_h rt, const char* reason,
                              size_t reason_len, avui_error_t* err);

/* Host-driven queue drain for runtimes without an active run loop: drains
 * up to `max_messages` queued messages on the calling thread (which then
 * stands in as the UI thread for AVUI_CALLBACK_THREAD_UI callbacks) and
 * reports the drained count in *out_drained (may be NULL). Must not run
 * concurrently with a run loop or another drain. */
AVUI_C_API avui_status AVUI_C_CALL
avui_runtime_drain(avui_runtime_h rt, uint32_t max_messages,
                   uint32_t* out_drained, avui_error_t* err);

/* --- application handle --- */

/* Borrow the runtime's canonical application as an owned app handle. The
 * handle owns its subscription registry only; destroying it never destroys
 * the application. Destroy before (or via detach at) runtime destruction. */
AVUI_C_API avui_status AVUI_C_CALL
avui_runtime_app(avui_runtime_h rt, avui_app_h* out, avui_error_t* err);

/* Destroy an app handle: unregisters every subscription and drains any
 * in-flight invocation before returning, so no callback runs after this
 * call. NULL-safe; exactly-once per owned handle. */
AVUI_C_API void AVUI_C_CALL avui_app_destroy(avui_app_h app);

/* --- event subscriptions (AVUI-ABI-005) --- */

/* Subscribe to events on the runtime/UI thread. `pattern` is an exact event
 * name, a prefix pattern ending in ".*", or "*" for all events. The
 * callback is invoked only on the UI thread (see avui_callback_thread) and
 * never after a matching avui_off_event / avui_app_destroy has returned. */
AVUI_C_API avui_status AVUI_C_CALL
avui_on_event(avui_app_h app, const char* pattern, size_t pattern_len,
              avui_event_fn fn, void* user_data, avui_error_t* err);

/* Subscribe with an explicit invoking-thread declaration. On success
 * *out_id (may be NULL) receives the subscription id. */
AVUI_C_API avui_status AVUI_C_CALL
avui_on_event_ex(avui_app_h app, const avui_event_subscription_t* subscription,
                 uint64_t* out_id, avui_error_t* err);

/* Unregister every subscription of `app` matching (fn, user_data). After
 * this call returns, no matching callback is in flight or will ever run
 * again. Unknown pairs are a quiet no-op returning AVUI_STATUS_OK. */
AVUI_C_API avui_status AVUI_C_CALL
avui_off_event(avui_app_h app, avui_event_fn fn, void* user_data,
               avui_error_t* err);

/* Emit a host-originated event (UTF-8, embedded NULs preserved). CALLING-
 * thread subscribers run synchronously before return; UI-thread subscribers
 * are queued and run when the runtime queue drains. */
AVUI_C_API avui_status AVUI_C_CALL
avui_app_emit_event(avui_app_h app, const char* event_utf8, size_t event_len,
                    avui_error_t* err);

/* --- terminal session --- */

/* Acquire the terminal through the runtime's backend (or the headless
 * backend when requested) and bind the calling thread as the UI writer.
 * A second acquisition on a busy runtime fails with the structured
 * "terminal.already_acquired" error; no backend source fails with
 * "terminal.unavailable". On success *out owns the session handle. */
AVUI_C_API avui_status AVUI_C_CALL
avui_terminal_acquire(avui_runtime_h rt, const avui_terminal_options_t* opts,
                      avui_session_h* out, avui_error_t* err);

/* Host-driven resize through the session's backend. The backend adopts the
 * requested cell dimensions and the runtime settles the matching
 * view.resized notification before returning; the out params (either may
 * be NULL) receive the effective post-resize size. Zero columns or rows
 * fail with AVUI_STATUS_INVALID_ARGUMENT; a released session fails with
 * the structured "terminal.not_acquired" error; a backend without
 * host-driven resize fails with "terminal.resize_unsupported". */
AVUI_C_API avui_status AVUI_C_CALL
avui_session_resize(avui_session_h s, uint32_t cols, uint32_t rows,
                    uint32_t* out_cols, uint32_t* out_rows,
                    avui_error_t* err);

/* Release the terminal, restoring the prior terminal state before
 * returning (AVUI-REL-011/012). Idempotent and NULL-safe: the handle stays
 * valid for avui_session_destroy. */
AVUI_C_API void AVUI_C_CALL avui_session_release(avui_session_h s);

/* Release (if needed) and destroy a session handle. NULL-safe;
 * exactly-once per owned handle. */
AVUI_C_API void AVUI_C_CALL avui_session_destroy(avui_session_h s);

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* AVUI_C_RUNTIME_H */
