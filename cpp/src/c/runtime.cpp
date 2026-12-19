// Runtime, application, and terminal-session implementation of the avui_c
// facade (AVUI-ABI-002/003/005/006/008/009; spec file 11 §12.3.1), wrapping
// the E1 embedding API (avui::Runtime / avui::TerminalSession).
//
// Every exported function is contained by invoke(): no C++ exception crosses
// the boundary — avui::Error projects onto the structured error object,
// std::bad_alloc becomes the deterministic "abi.allocation_failed" error,
// and anything else is fatal-classified.
//
// Callback discipline (AVUI-ABI-005): subscriptions live in a registry per
// app handle; dispatch marks in-flight invocations under the registry mutex,
// and unregister/destroy erase first and then wait out foreign in-flight
// invocations, so no callback runs after unregister or destroy returns.
#include <avui/c/runtime.h>
#include <avui/c/version.h>

#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <new>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/backend/capabilities.hpp>
#include <avui/backend/headless.hpp>
#include <avui/core/error.hpp>
#include <avui/observability/logs.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/terminal_session.hpp>

#include "detail.hpp"

namespace {

using avui::c_abi::ErrorStore;
using avui::c_abi::field_present;
using avui::c_abi::fill_projection;
using avui::c_abi::reject_invalid_utf8;
using avui::c_abi::reject_null_pointer;
using avui::c_abi::reject_struct_size;
using avui::c_abi::store_error;
using avui::c_abi::store_no_error;
using avui::c_abi::utf8_valid;

constexpr std::size_t kMaxBoundaryMessageBytes = 512;

struct Subscription {
    std::uint64_t id = 0;
    std::string pattern;
    avui_event_fn fn = nullptr;
    void* user_data = nullptr;
    std::int32_t thread = AVUI_CALLBACK_THREAD_UI;
    // In-flight invocations by thread; unregister/destroy waits out every
    // invoker except the calling thread (self-unregister never deadlocks).
    std::map<std::thread::id, std::uint32_t> invokers;
};

struct AppState {
    avui_runtime_s* runtime = nullptr; // nullptr once detached
    std::mutex mutex;
    std::condition_variable cv;
    std::map<std::uint64_t, std::shared_ptr<Subscription>> subs;
    std::uint64_t next_id = 1;
    bool destroying = false;
};

} // namespace

struct avui_app_s {
    std::shared_ptr<AppState> state;
};

struct avui_runtime_s {
    explicit avui_runtime_s(avui::RuntimeOptions options)
        : runtime(std::move(options))
    {
    }
    avui::Runtime runtime;
    std::mutex apps_mutex;
    std::set<std::weak_ptr<AppState>, std::owner_less<std::weak_ptr<AppState>>>
        apps;
};

struct avui_session_s {
    avui_runtime_s* runtime = nullptr; // borrowed; runtime outlives sessions
    avui::TerminalSession session;
};

namespace {

std::string bound_message(const char* text)
{
    std::string message = text != nullptr ? text : "";
    if (message.size() > kMaxBoundaryMessageBytes) {
        message.resize(kMaxBoundaryMessageBytes);
    }
    return message;
}

avui_status store_avui_error(const avui::Error& error) noexcept
{
    const avui::Error::AbiErrorObject projection = error.to_abi_error_object();
    std::vector<std::pair<std::string, std::string>> causes;
    try {
        causes.reserve(error.causes().size());
        for (const avui::ErrorCause& cause : error.causes()) {
            causes.emplace_back(cause.type, cause.message);
        }
    } catch (...) {
        causes.clear(); // the projection must stay reportable
    }
    const std::int32_t fatal = error.is_fatal() ? 1 : 0;
    return store_error(projection.category, projection.retryable, fatal,
                       projection.code, projection.message,
                       projection.context_json, std::move(causes),
                       fatal != 0 ? AVUI_STATUS_FATAL : AVUI_STATUS_ERROR);
}

// Total exception containment (AVUI-ABI-008). The body runs with the thread
// store cleared; any escape is translated into the structured error object.
template <typename Fn>
avui_status invoke(avui_error_t* err, Fn&& body) noexcept
{
    store_no_error();
    avui_status status = AVUI_STATUS_OK;
    try {
        status = body();
    } catch (const avui::Error& error) {
        try {
            status = store_avui_error(error);
        } catch (...) {
            status = avui::c_abi::store_allocation_failed();
        }
    } catch (const std::invalid_argument& error) {
        try {
            status =
                store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0,
                            "abi.invalid_argument", bound_message(error.what()),
                            "", {}, AVUI_STATUS_INVALID_ARGUMENT);
        } catch (...) {
            status = avui::c_abi::store_allocation_failed();
        }
    } catch (const std::bad_alloc&) {
        status = avui::c_abi::store_allocation_failed();
    } catch (const std::exception& error) {
        try {
            status = store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 1,
                                 "abi.internal_error",
                                 bound_message(error.what()), "", {},
                                 AVUI_STATUS_FATAL);
        } catch (...) {
            status = avui::c_abi::store_allocation_failed();
        }
    } catch (...) {
        try {
            status = store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 1,
                                 "abi.internal_unknown",
                                 "unknown non-C++ exception escaped to the ABI "
                                 "boundary",
                                 "", {}, AVUI_STATUS_FATAL);
        } catch (...) {
            status = avui::c_abi::store_allocation_failed();
        }
    }
    if (status == AVUI_STATUS_OK) {
        avui_error_clear(err);
    } else {
        fill_projection(err);
    }
    return status;
}

avui_status reject_null_handle(avui_error_t* /*err*/, const char* handle)
{
    return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0, "abi.null_handle",
                       std::string("null handle: ").append(handle), "", {},
                       AVUI_STATUS_INVALID_ARGUMENT);
}

// Validate and copy an input string (AVUI-ABI-004). NULL+0 is the empty
// string; embedded NUL bytes are preserved.
avui_status read_utf8(const char* ptr, std::size_t len, const char* field,
                      std::string& out, avui_error_t* err)
{
    if (ptr == nullptr) {
        if (len == 0) {
            out.clear();
            return AVUI_STATUS_OK;
        }
        return reject_null_pointer(err, field);
    }
    if (!utf8_valid(ptr, len)) {
        return reject_invalid_utf8(err, field);
    }
    out.assign(ptr, len); // may throw; contained by invoke()
    return AVUI_STATUS_OK;
}

bool pattern_matches(const std::string& pattern, const char* event,
                     std::size_t event_len)
{
    if (pattern == "*") {
        return true;
    }
    const std::size_t dot_star = pattern.size() >= 2
        ? pattern.compare(pattern.size() - 2, 2, ".*")
        : 1;
    if (dot_star == 0) {
        const std::size_t prefix = pattern.size() - 1; // keep the dot
        return event_len >= prefix
            && std::memcmp(event, pattern.data(), prefix) == 0;
    }
    return pattern.size() == event_len
        && std::memcmp(pattern.data(), event, event_len) == 0;
}

void dispatch_locked_filter(const std::shared_ptr<AppState>& state,
                            const char* event, std::size_t event_len,
                            std::int32_t thread_selector)
{
    std::vector<std::shared_ptr<Subscription>> targets;
    const std::thread::id self = std::this_thread::get_id();
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->destroying) {
            return;
        }
        for (const auto& [id, sub] : state->subs) {
            (void)id;
            if (sub->thread == thread_selector
                && pattern_matches(sub->pattern, event, event_len)) {
                sub->invokers[self] += 1;
                targets.push_back(sub);
            }
        }
    }
    for (const auto& sub : targets) {
        try {
            // user_data is caller-owned; the event buffer is borrowed for
            // the duration of the invocation.
            sub->fn(sub->user_data, event, event_len);
        } catch (...) {
            // Conforming C callbacks cannot throw; contain defensively so a
            // foreign exception never crosses the boundary (AVUI-ABI-008).
        }
    }
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        for (const auto& sub : targets) {
            auto it = sub->invokers.find(self);
            if (it != sub->invokers.end() && --(it->second) == 0) {
                sub->invokers.erase(it);
            }
        }
    }
    state->cv.notify_all();
}

// Erase matching subscriptions and wait out their foreign in-flight
// invocations; after return, no erased callback is running or will run.
void erase_and_drain(const std::shared_ptr<AppState>& state,
                     std::vector<std::shared_ptr<Subscription>>& removed)
{
    std::unique_lock<std::mutex> lock(state->mutex);
    const std::thread::id self = std::this_thread::get_id();
    for (const auto& sub : removed) {
        state->cv.wait(lock, [&] {
            for (const auto& [thread, count] : sub->invokers) {
                (void)count;
                if (thread != self) {
                    return false;
                }
            }
            return true;
        });
    }
}

bool runtime_options_from(const avui_runtime_options_t* opts,
                          avui::RuntimeOptions& options, avui_error_t* err,
                          avui_status& status)
{
    if (opts == nullptr) {
        return true;
    }
    if (opts->size < 4) {
        status = reject_struct_size(err, "avui_runtime_options_t");
        return false;
    }
    const std::uint32_t size = opts->size;
    if (field_present(size, offsetof(avui_runtime_options_t, app_id),
                      sizeof(opts->app_id))) {
        std::size_t len = 0;
        if (field_present(size, offsetof(avui_runtime_options_t, app_id_len),
                          sizeof(opts->app_id_len))) {
            len = opts->app_id_len;
        }
        if (opts->app_id == nullptr) {
            if (len != 0) {
                status = reject_null_pointer(err, "app_id");
                return false;
            }
            // NULL + 0 selects the documented default app_id.
        } else {
            status =
                read_utf8(opts->app_id, len, "app_id", options.app_id, err);
            if (status != AVUI_STATUS_OK) {
                return false;
            }
        }
    }
    if (field_present(size, offsetof(avui_runtime_options_t, worker_threads),
                      sizeof(opts->worker_threads))) {
        options.worker_threads = opts->worker_threads;
    }
    if (field_present(size,
                      offsetof(avui_runtime_options_t, worker_queue_capacity),
                      sizeof(opts->worker_queue_capacity))
        && opts->worker_queue_capacity != 0) {
        options.worker_queue_capacity = opts->worker_queue_capacity;
    }
    if (field_present(
            size, offsetof(avui_runtime_options_t, max_backend_events_per_cycle),
            sizeof(opts->max_backend_events_per_cycle))
        && opts->max_backend_events_per_cycle != 0) {
        options.session.max_backend_events_per_cycle =
            opts->max_backend_events_per_cycle;
    }
    if (field_present(size, offsetof(avui_runtime_options_t, max_idle_wait_ms),
                      sizeof(opts->max_idle_wait_ms))
        && opts->max_idle_wait_ms >= 0) {
        options.session.max_idle_wait_ms = opts->max_idle_wait_ms;
    }
    if (field_present(size, offsetof(avui_runtime_options_t, log_sink),
                      sizeof(opts->log_sink))
        && opts->log_sink != nullptr) {
        void* user_data =
            field_present(size, offsetof(avui_runtime_options_t, log_user_data),
                          sizeof(opts->log_user_data))
            ? opts->log_user_data
            : nullptr;
        const avui_log_fn sink = opts->log_sink;
        options.log_sink = [sink, user_data](
                               const avui::observability::LogRecord& record) {
            sink(user_data, static_cast<std::int32_t>(record.level),
                 record.message.data(), record.message.size());
        };
    }
    return true;
}

bool terminal_options_from(const avui_terminal_options_t* opts,
                           avui::TerminalOptions& options, avui_error_t* err,
                           avui_status& status)
{
    if (opts == nullptr) {
        return true;
    }
    if (opts->size < 4) {
        status = reject_struct_size(err, "avui_terminal_options_t");
        return false;
    }
    const std::uint32_t size = opts->size;
    if (field_present(size, offsetof(avui_terminal_options_t, input_mode_flags),
                      sizeof(opts->input_mode_flags))) {
        const std::uint32_t flags = opts->input_mode_flags;
        options.input_modes.bracketed_paste =
            (flags & AVUI_INPUT_MODE_BRACKETED_PASTE) != 0;
        options.input_modes.focus_events =
            (flags & AVUI_INPUT_MODE_FOCUS_EVENTS) != 0;
        options.input_modes.mouse = (flags & AVUI_INPUT_MODE_MOUSE_SGR1006) != 0
            ? avui::backend::MouseMode::Sgr1006
            : avui::backend::MouseMode::None;
        options.input_modes.keyboard_enhancement =
            (flags & AVUI_INPUT_MODE_KITTY_KEYBOARD) != 0;
    }
    if (field_present(
            size,
            offsetof(avui_terminal_options_t, max_backend_events_per_cycle),
            sizeof(opts->max_backend_events_per_cycle))
        && opts->max_backend_events_per_cycle != 0) {
        options.max_backend_events_per_cycle =
            opts->max_backend_events_per_cycle;
    }
    if (field_present(size, offsetof(avui_terminal_options_t, max_idle_wait_ms),
                      sizeof(opts->max_idle_wait_ms))
        && opts->max_idle_wait_ms >= 0) {
        options.max_idle_wait_ms = opts->max_idle_wait_ms;
    }
    if (field_present(size,
                      offsetof(avui_terminal_options_t, use_headless_backend),
                      sizeof(opts->use_headless_backend))
        && opts->use_headless_backend != 0) {
        std::uint32_t width = 80;
        std::uint32_t height = 24;
        if (field_present(size,
                          offsetof(avui_terminal_options_t, headless_width),
                          sizeof(opts->headless_width))
            && opts->headless_width != 0) {
            width = opts->headless_width;
        }
        if (field_present(size,
                          offsetof(avui_terminal_options_t, headless_height),
                          sizeof(opts->headless_height))
            && opts->headless_height != 0) {
            height = opts->headless_height;
        }
        options.backend_factory = [width, height]() {
            avui::backend::HeadlessBackend::Config config;
            config.size = avui::Size(static_cast<std::int32_t>(width),
                                     static_cast<std::int32_t>(height));
            return std::make_unique<avui::backend::HeadlessBackend>(config);
        };
    }
    return true;
}

} // namespace

extern "C" {

uint32_t AVUI_C_CALL avui_abi_version(void)
{
    return (AVUI_C_ABI_MAJOR << 16) | AVUI_C_ABI_MINOR;
}

avui_status AVUI_C_CALL avui_runtime_create(const avui_runtime_options_t* opts,
                                            avui_runtime_h* out,
                                            avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (out == nullptr) {
            return reject_null_pointer(err, "out");
        }
        *out = nullptr;
        avui::RuntimeOptions options;
        avui_status status = AVUI_STATUS_OK;
        if (!runtime_options_from(opts, options, err, status)) {
            return status;
        }
        std::unique_ptr<avui_runtime_s> runtime(
            new avui_runtime_s(std::move(options)));
        *out = runtime.release();
        return AVUI_STATUS_OK;
    });
}

void AVUI_C_CALL avui_runtime_destroy(avui_runtime_h rt)
{
    if (rt == nullptr) {
        return;
    }
    try {
        // Detach live app handles before the C++ runtime goes away; their
        // later calls fail with "abi.handle_detached" instead of dangling.
        std::lock_guard<std::mutex> lock(rt->apps_mutex);
        for (const auto& weak : rt->apps) {
            if (std::shared_ptr<AppState> state = weak.lock()) {
                std::lock_guard<std::mutex> state_lock(state->mutex);
                state->runtime = nullptr;
            }
        }
        rt->apps.clear();
    } catch (...) {
        // Destroy entry points never propagate (AVUI-ABI-008); the runtime
        // is torn down best-effort.
    }
    delete rt; // ~Runtime contains worker/queue teardown
}

avui_status AVUI_C_CALL avui_runtime_app_id_copy(avui_runtime_h rt,
                                                 char** out_ptr,
                                                 size_t* out_len,
                                                 avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (rt == nullptr) {
            return reject_null_handle(err, "avui_runtime_h");
        }
        if (out_ptr == nullptr || out_len == nullptr) {
            return reject_null_pointer(err, "out_ptr/out_len");
        }
        const std::string& id = rt->runtime.options().app_id;
        char* copy = static_cast<char*>(avui_alloc(id.size() + 1));
        if (copy == nullptr) {
            return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0,
                               "abi.allocation_failed",
                               "allocation failure copying the application id",
                               "", {}, AVUI_STATUS_ERROR);
        }
        std::memcpy(copy, id.data(), id.size());
        copy[id.size()] = '\0';
        *out_ptr = copy;
        *out_len = id.size();
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_runtime_request_shutdown(avui_runtime_h rt,
                                                      const char* reason,
                                                      size_t reason_len,
                                                      avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (rt == nullptr) {
            return reject_null_handle(err, "avui_runtime_h");
        }
        std::string text;
        const avui_status status =
            read_utf8(reason, reason_len, "reason", text, err);
        if (status != AVUI_STATUS_OK) {
            return status;
        }
        rt->runtime.request_shutdown(std::move(text));
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_runtime_drain(avui_runtime_h rt,
                                           uint32_t max_messages,
                                           uint32_t* out_drained,
                                           avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (rt == nullptr) {
            return reject_null_handle(err, "avui_runtime_h");
        }
        const std::size_t drained =
            rt->runtime.application().drain(max_messages);
        if (out_drained != nullptr) {
            *out_drained = static_cast<uint32_t>(drained);
        }
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_runtime_app(avui_runtime_h rt, avui_app_h* out,
                                         avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (rt == nullptr) {
            return reject_null_handle(err, "avui_runtime_h");
        }
        if (out == nullptr) {
            return reject_null_pointer(err, "out");
        }
        *out = nullptr;
        auto state = std::make_shared<AppState>();
        state->runtime = rt;
        std::unique_ptr<avui_app_s> app(new avui_app_s{state});
        {
            std::lock_guard<std::mutex> lock(rt->apps_mutex);
            rt->apps.insert(state);
        }
        *out = app.release();
        return AVUI_STATUS_OK;
    });
}

void AVUI_C_CALL avui_app_destroy(avui_app_h app)
{
    if (app == nullptr) {
        return;
    }
    try {
        std::shared_ptr<AppState> state = std::move(app->state);
        delete app;
        if (!state) {
            return;
        }
        avui_runtime_s* runtime = nullptr;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            state->destroying = true;
            runtime = state->runtime;
            state->runtime = nullptr;
        }
        if (runtime != nullptr) {
            std::lock_guard<std::mutex> lock(runtime->apps_mutex);
            runtime->apps.erase(state);
        }
        // Unregister everything and drain in-flight invocations: no callback
        // runs after avui_app_destroy returns (AVUI-ABI-005).
        std::vector<std::shared_ptr<Subscription>> removed;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            for (const auto& [id, sub] : state->subs) {
                (void)id;
                removed.push_back(sub);
            }
            state->subs.clear();
        }
        erase_and_drain(state, removed);
    } catch (...) {
        // Destroy entry points never propagate (AVUI-ABI-008).
    }
}

avui_status AVUI_C_CALL avui_on_event(avui_app_h app, const char* pattern,
                                      size_t pattern_len, avui_event_fn fn,
                                      void* user_data, avui_error_t* err)
{
    avui_event_subscription_t subscription = AVUI_EVENT_SUBSCRIPTION_INIT;
    subscription.pattern = pattern;
    subscription.pattern_len = pattern_len;
    subscription.fn = fn;
    subscription.user_data = user_data;
    subscription.thread = AVUI_CALLBACK_THREAD_UI;
    return avui_on_event_ex(app, &subscription, nullptr, err);
}

avui_status AVUI_C_CALL avui_on_event_ex(
    avui_app_h app, const avui_event_subscription_t* subscription,
    uint64_t* out_id, avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (app == nullptr || !app->state) {
            return reject_null_handle(err, "avui_app_h");
        }
        if (subscription == nullptr) {
            return reject_null_pointer(err, "subscription");
        }
        if (subscription->size < 4) {
            return reject_struct_size(err, "avui_event_subscription_t");
        }
        const std::uint32_t size = subscription->size;
        avui_event_fn fn = nullptr;
        void* user_data = nullptr;
        std::int32_t thread = AVUI_CALLBACK_THREAD_UI;
        std::string pattern;
        if (field_present(size, offsetof(avui_event_subscription_t, fn),
                          sizeof(subscription->fn))) {
            fn = subscription->fn;
        }
        if (fn == nullptr) {
            return reject_null_pointer(err, "subscription.fn");
        }
        if (field_present(size, offsetof(avui_event_subscription_t, user_data),
                          sizeof(subscription->user_data))) {
            user_data = subscription->user_data;
        }
        if (field_present(size, offsetof(avui_event_subscription_t, thread),
                          sizeof(subscription->thread))) {
            thread = subscription->thread;
        }
        if (thread != AVUI_CALLBACK_THREAD_UI
            && thread != AVUI_CALLBACK_THREAD_CALLING) {
            return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0,
                               "abi.invalid_argument",
                               "subscription.thread is not a declared "
                               "avui_callback_thread value",
                               "", {}, AVUI_STATUS_INVALID_ARGUMENT);
        }
        const char* pattern_ptr = nullptr;
        std::size_t pattern_len = 0;
        if (field_present(size, offsetof(avui_event_subscription_t, pattern),
                          sizeof(subscription->pattern))) {
            pattern_ptr = subscription->pattern;
        }
        if (field_present(size,
                          offsetof(avui_event_subscription_t, pattern_len),
                          sizeof(subscription->pattern_len))) {
            pattern_len = subscription->pattern_len;
        }
        if (pattern_ptr == nullptr && pattern_len == 0) {
            return reject_null_pointer(err, "subscription.pattern");
        }
        const avui_status status =
            read_utf8(pattern_ptr, pattern_len, "subscription.pattern", pattern,
                      err);
        if (status != AVUI_STATUS_OK) {
            return status;
        }
        auto state = app->state;
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->destroying || state->runtime == nullptr) {
            return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0,
                               "abi.handle_detached",
                               "the app handle is detached from its runtime",
                               "", {}, AVUI_STATUS_ERROR);
        }
        auto sub = std::make_shared<Subscription>();
        sub->id = state->next_id++;
        sub->pattern = std::move(pattern);
        sub->fn = fn;
        sub->user_data = user_data;
        sub->thread = thread;
        state->subs.emplace(sub->id, sub);
        if (out_id != nullptr) {
            *out_id = sub->id;
        }
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_off_event(avui_app_h app, avui_event_fn fn,
                                       void* user_data, avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (app == nullptr || !app->state) {
            return reject_null_handle(err, "avui_app_h");
        }
        auto state = app->state;
        std::vector<std::shared_ptr<Subscription>> removed;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (state->destroying) {
                return AVUI_STATUS_OK; // already unregistered by destroy
            }
            for (auto it = state->subs.begin(); it != state->subs.end();) {
                if (it->second->fn == fn && it->second->user_data == user_data) {
                    removed.push_back(it->second);
                    it = state->subs.erase(it);
                } else {
                    ++it;
                }
            }
        }
        erase_and_drain(state, removed);
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_app_emit_event(avui_app_h app,
                                            const char* event_utf8,
                                            size_t event_len,
                                            avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (app == nullptr || !app->state) {
            return reject_null_handle(err, "avui_app_h");
        }
        std::string event;
        const avui_status status =
            read_utf8(event_utf8, event_len, "event_utf8", event, err);
        if (status != AVUI_STATUS_OK) {
            return status;
        }
        auto state = app->state;
        avui_runtime_s* runtime = nullptr;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (state->destroying || state->runtime == nullptr) {
                return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 0, 0,
                                   "abi.handle_detached",
                                   "the app handle is detached from its "
                                   "runtime",
                                   "", {}, AVUI_STATUS_ERROR);
            }
            runtime = state->runtime;
        }
        // UI-thread subscribers are queued (lane: provider) and run when the
        // runtime queue drains; CALLING-thread subscribers run synchronously
        // below. The posted delivery re-checks the registry at dispatch time,
        // so an unregister that returns first is never overtaken.
        std::weak_ptr<AppState> weak = state;
        // No coalesce key: every emitted event is its own delivery.
        const avui::PostResult posted = runtime->runtime.post_to_ui(
            [weak, event] {
                if (std::shared_ptr<AppState> locked = weak.lock()) {
                    dispatch_locked_filter(locked, event.data(), event.size(),
                                           AVUI_CALLBACK_THREAD_UI);
                }
            },
            avui::Lane::Provider);
        if (posted == avui::PostResult::Rejected) {
            return store_error(AVUI_ERROR_CATEGORY_RUNTIME, 1, 0,
                               "runtime.post_rejected",
                               "the runtime queue rejected the posted event "
                               "delivery (backpressure or shutdown)",
                               "", {}, AVUI_STATUS_ERROR);
        }
        dispatch_locked_filter(state, event.data(), event.size(),
                               AVUI_CALLBACK_THREAD_CALLING);
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_terminal_acquire(
    avui_runtime_h rt, const avui_terminal_options_t* opts, avui_session_h* out,
    avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (rt == nullptr) {
            return reject_null_handle(err, "avui_runtime_h");
        }
        if (out == nullptr) {
            return reject_null_pointer(err, "out");
        }
        *out = nullptr;
        avui::TerminalOptions options;
        avui_status status = AVUI_STATUS_OK;
        if (!terminal_options_from(opts, options, err, status)) {
            return status;
        }
        std::unique_ptr<avui_session_s> session(new avui_session_s());
        session->runtime = rt;
        session->session.acquire(rt->runtime, std::move(options));
        *out = session.release();
        return AVUI_STATUS_OK;
    });
}

avui_status AVUI_C_CALL avui_session_resize(
    avui_session_h s, uint32_t cols, uint32_t rows, uint32_t* out_cols,
    uint32_t* out_rows, avui_error_t* err)
{
    return invoke(err, [&]() -> avui_status {
        if (s == nullptr) {
            return reject_null_handle(err, "avui_session_h");
        }
        if (cols == 0 || rows == 0) {
            throw std::invalid_argument(
                "avui_session_resize: columns and rows must be non-zero");
        }
        const avui::Size actual =
            s->session.resize(avui::Size(static_cast<std::int32_t>(cols),
                                         static_cast<std::int32_t>(rows)));
        if (out_cols != nullptr) {
            *out_cols = static_cast<uint32_t>(actual.width);
        }
        if (out_rows != nullptr) {
            *out_rows = static_cast<uint32_t>(actual.height);
        }
        return AVUI_STATUS_OK;
    });
}

void AVUI_C_CALL avui_session_release(avui_session_h s)
{
    if (s == nullptr) {
        return;
    }
    try {
        s->session.release(); // idempotent, noexcept
    } catch (...) {
        // Release entry points never propagate (AVUI-ABI-008).
    }
}

void AVUI_C_CALL avui_session_destroy(avui_session_h s)
{
    if (s == nullptr) {
        return;
    }
    try {
        s->session.release();
    } catch (...) {
        // Destroy entry points never propagate (AVUI-ABI-008).
    }
    delete s;
}

} // extern "C"
