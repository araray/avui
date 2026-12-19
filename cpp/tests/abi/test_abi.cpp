// avui_c ABI conformance suite (AVUI-ABI-002…009, AVUI-CPP-007): ownership
// matrix, UTF-8/embedded-NUL discipline, size-gated structs, structured
// error object with cause-chain access and allocation-failure fallback,
// callback thread/unregister/destroy guarantees, version query, and total
// exception containment at the boundary.
#include <gtest/gtest.h>

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <new>
#include <string>
#include <thread>
#include <vector>

#include <avui/c/avui_c.h>

namespace {

// --- allocation-failure injection -----------------------------------------
// budget < 0: unlimited; budget == 0 on entry to operator new: throw.
std::atomic<long> g_alloc_budget{-1};

} // namespace

// MSVC allocates exception objects (and unwinding state) through
// operator new, so throwing from a budget-exhausted override re-enters it
// and recurses forever (GCC's __cxa path does not re-enter). Once the
// guard is set, every allocation during that exception's lifetime is
// admitted; the guard re-arms only when the budget is restored.
thread_local bool g_alloc_throw_in_flight = false;

void* operator new(std::size_t size)
{
    long budget = g_alloc_budget.load(std::memory_order_acquire);
    if (budget == 0) {
        if (!g_alloc_throw_in_flight) {
            g_alloc_throw_in_flight = true;
            throw std::bad_alloc();
        }
    } else {
        g_alloc_throw_in_flight = false;
    }
    if (budget > 0) {
        g_alloc_budget.fetch_sub(1, std::memory_order_acq_rel);
    }
    void* ptr = std::malloc(size == 0 ? 1 : size);
    if (ptr == nullptr) {
        throw std::bad_alloc();
    }
    return ptr;
}

// Every replaceable allocation form routes through std::malloc/std::free
// consistently. Overriding only the throwing single-object forms left
// nothrow/array allocations on the default operator new while the
// overridden deletes freed them with free() — an alloc-dealloc mismatch
// that ASan flags and that leaves the heap contract of the whole test
// binary undefined.
void* operator new(std::size_t size, const std::nothrow_t&) noexcept {
    long budget = g_alloc_budget.load(std::memory_order_acquire);
    if (budget == 0) {
        return nullptr;
    }
    if (budget > 0) {
        g_alloc_budget.fetch_sub(1, std::memory_order_acq_rel);
    }
    return std::malloc(size == 0 ? 1 : size);
}
void* operator new[](std::size_t size) { return operator new(size); }
void* operator new[](std::size_t size, const std::nothrow_t&) noexcept {
    return operator new(size, std::nothrow_t());
}
void operator delete(void* ptr) noexcept { std::free(ptr); }
void operator delete(void* ptr, std::size_t) noexcept { std::free(ptr); }
void operator delete[](void* ptr) noexcept { std::free(ptr); }
void operator delete[](void* ptr, std::size_t) noexcept { std::free(ptr); }
void operator delete(void* ptr, const std::nothrow_t&) noexcept {
    std::free(ptr);
}
void operator delete(void* ptr, std::size_t, const std::nothrow_t&) noexcept {
    std::free(ptr);
}
void operator delete[](void* ptr, const std::nothrow_t&) noexcept {
    std::free(ptr);
}
void operator delete[](void* ptr, std::size_t, const std::nothrow_t&) noexcept {
    std::free(ptr);
}

namespace {

constexpr std::uint32_t kErrorCoreSize =
    static_cast<std::uint32_t>(offsetof(avui_error_t, context_json_len)
                               + sizeof(size_t));

struct RuntimeFixture {
    avui_runtime_h rt = nullptr;
    RuntimeFixture() { EXPECT_EQ(avui_runtime_create(nullptr, &rt, nullptr),
                                 AVUI_STATUS_OK); }
    ~RuntimeFixture() { avui_runtime_destroy(rt); }
};

std::string as_string(const char* ptr, std::size_t len)
{
    return ptr == nullptr ? std::string() : std::string(ptr, len);
}

TEST(AbiVersion, PackedMajorMinor)
{
    EXPECT_EQ(avui_abi_version(), (1u << 16) | 0u);
    EXPECT_EQ(avui_abi_version(), AVUI_C_ABI_VERSION);
    EXPECT_EQ(AVUI_C_ABI_MAJOR, 1u);
}

TEST(NullSafety, DestroyAndAccessors)
{
    avui_runtime_destroy(nullptr);
    avui_app_destroy(nullptr);
    avui_session_release(nullptr);
    avui_session_destroy(nullptr);
    avui_error_clear(nullptr);
    avui_error_free_contents(nullptr);
    avui_free(nullptr);
    EXPECT_EQ(avui_error_cause_count(nullptr), 0u);
    // Destroy on a never-created handle is the NULL path above; create then
    // destroy exactly once.
    avui_runtime_h rt = nullptr;
    ASSERT_EQ(avui_runtime_create(nullptr, &rt, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);
}

TEST(Runtime, DefaultsAndAppIdCopy)
{
    RuntimeFixture fixture;
    char* id = nullptr;
    size_t id_len = 0;
    ASSERT_EQ(avui_runtime_app_id_copy(fixture.rt, &id, &id_len, nullptr),
              AVUI_STATUS_OK);
    ASSERT_NE(id, nullptr);
    EXPECT_EQ(as_string(id, id_len), "avui.embedded");
    EXPECT_EQ(id[id_len], '\0'); // terminator past the reported length
    avui_free(id);
}

TEST(Utf8, EmbeddedNulPreserved)
{
    const char id[] = {'a', 'b', '\0', 'c', 'd'};
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.app_id = id;
    opts.app_id_len = sizeof(id);
    avui_runtime_h rt = nullptr;
    ASSERT_EQ(avui_runtime_create(&opts, &rt, nullptr), AVUI_STATUS_OK);
    char* copy = nullptr;
    size_t copy_len = 0;
    ASSERT_EQ(avui_runtime_app_id_copy(rt, &copy, &copy_len, nullptr),
              AVUI_STATUS_OK);
    EXPECT_EQ(copy_len, sizeof(id));
    EXPECT_EQ(std::memcmp(copy, id, sizeof(id)), 0);
    avui_free(copy);
    avui_runtime_destroy(rt);
}

TEST(Utf8, InvalidRejectedWithStructuredError)
{
    const char bad[] = {'a', static_cast<char>(0xFF), 'b'};
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.app_id = bad;
    opts.app_id_len = sizeof(bad);
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(rt, nullptr);
    EXPECT_NE(err.code, 0);
    EXPECT_EQ(err.category, AVUI_ERROR_CATEGORY_RUNTIME);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.invalid_utf8");
    EXPECT_GT(err.message_len, 0u);
    EXPECT_EQ(err.fatal, 0);
    // Deterministic mapping: the same failure maps to the same numeric code.
    const std::int32_t first_code = err.code;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(err.code, first_code);
    // Truncated multibyte sequences are rejected too.
    const char truncated[] = {static_cast<char>(0xE2), static_cast<char>(0x82)};
    opts.app_id = truncated;
    opts.app_id_len = sizeof(truncated);
    EXPECT_EQ(avui_runtime_create(&opts, &rt, nullptr),
              AVUI_STATUS_INVALID_ARGUMENT);
}

TEST(Utf8, NullPointerWithLengthRejected)
{
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.app_id = nullptr;
    opts.app_id_len = 3;
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.null_pointer");
}

TEST(StructSize, BadSmallAndUnknownTail)
{
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;

    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.size = 1;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.struct_size");

    // Only the size field declared: every other field takes its default.
    opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.size = 4;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);
    rt = nullptr;

    // A larger declared size with an unwritten tail is a compatible
    // extension: the callee ignores everything past its own sizeof.
    std::vector<unsigned char> padded(4096, 0xCD);
    std::memcpy(padded.data(), &opts, sizeof(opts));
    auto* wide = reinterpret_cast<avui_runtime_options_t*>(padded.data());
    wide->size = static_cast<std::uint32_t>(padded.size());
    EXPECT_EQ(avui_runtime_create(wide, &rt, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);
    rt = nullptr;

    // A declaration cutting a field in half: the field is absent.
    opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.worker_threads = 7;
    opts.size = static_cast<std::uint32_t>(
        offsetof(avui_runtime_options_t, worker_threads) + 1);
    EXPECT_EQ(avui_runtime_create(&opts, &rt, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);
}

TEST(ErrorObject, SizeGatedProjection)
{
    // A caller compiled against the Schema 12.1 core only.
    avui_error_t err;
    std::memset(&err, 0xAA, sizeof(err));
    err.size = kErrorCoreSize;
    avui_session_h session = nullptr;
    EXPECT_EQ(avui_terminal_acquire(nullptr, nullptr, &session, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_NE(err.code, 0);
    EXPECT_EQ(err.category, AVUI_ERROR_CATEGORY_RUNTIME);
    EXPECT_GT(err.message_len, 0u);
    // Tail fields beyond the declared size are left untouched.
    EXPECT_EQ(err.fatal, static_cast<std::int32_t>(0xAAAAAAAA));
    EXPECT_EQ(err.code_string_len, static_cast<size_t>(0xAAAAAAAAAAAAAAAAull));
    // A size below the size field itself: nothing is written.
    std::memset(&err, 0xAA, sizeof(err));
    err.size = 1;
    EXPECT_EQ(avui_terminal_acquire(nullptr, nullptr, &session, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(err.category, static_cast<std::int32_t>(0xAAAAAAAA));
}

TEST(ErrorObject, CopyOwnsAndFrees)
{
    avui_session_h session = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    ASSERT_EQ(avui_terminal_acquire(nullptr, nullptr, &session, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    ASSERT_NE(err.code_string, nullptr);

    avui_error_t owned = AVUI_ERROR_INIT;
    ASSERT_EQ(avui_error_copy(&err, &owned), AVUI_STATUS_OK);
    EXPECT_EQ(owned.code, err.code);
    EXPECT_EQ(as_string(owned.code_string, owned.code_string_len),
              as_string(err.code_string, err.code_string_len));
    EXPECT_EQ(as_string(owned.message, owned.message_len),
              as_string(err.message, err.message_len));
    EXPECT_EQ(avui_error_cause_count(&owned), avui_error_cause_count(&err));

    // A later call invalidates the borrowed projection; the copy survives.
    avui_error_t other = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_terminal_acquire(nullptr, nullptr, &session, &other),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(as_string(owned.code_string, owned.code_string_len),
              "abi.null_handle");

    avui_error_free_contents(&owned);
    EXPECT_EQ(owned.code, 0);
    avui_error_free_contents(&owned); // idempotent

    // Cause-chain access is deterministic and bounds-checked.
    EXPECT_EQ(avui_error_cause_count(&err), 0u);
    avui_error_cause_t cause = AVUI_ERROR_CAUSE_INIT;
    EXPECT_EQ(avui_error_cause(&err, 0, &cause), AVUI_STATUS_INVALID_ARGUMENT);
}

TEST(Terminal, HeadlessAcquireAndAlreadyAcquired)
{
    RuntimeFixture fixture;
    avui_terminal_options_t opts = AVUI_TERMINAL_OPTIONS_INIT;
    opts.use_headless_backend = 1;
    opts.headless_width = 40;
    opts.headless_height = 10;
    avui_session_h session = nullptr;
    ASSERT_EQ(avui_terminal_acquire(fixture.rt, &opts, &session, nullptr),
              AVUI_STATUS_OK);
    ASSERT_NE(session, nullptr);

    avui_session_h second = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_terminal_acquire(fixture.rt, &opts, &second, &err),
              AVUI_STATUS_ERROR);
    EXPECT_EQ(second, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "terminal.already_acquired");
    EXPECT_EQ(err.fatal, 0);

    avui_session_release(session);
    avui_session_release(session); // idempotent
    avui_session_destroy(session);
}

TEST(Terminal, ResizeReportsAndReacquireAfterRelease)
{
    RuntimeFixture fixture;
    avui_terminal_options_t opts = AVUI_TERMINAL_OPTIONS_INIT;
    opts.use_headless_backend = 1;
    opts.headless_width = 40;
    opts.headless_height = 10;
    avui_session_h session = nullptr;
    ASSERT_EQ(avui_terminal_acquire(fixture.rt, &opts, &session, nullptr),
              AVUI_STATUS_OK);
    ASSERT_NE(session, nullptr);

    // Live double acquisition still fails structured.
    avui_session_h second = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_terminal_acquire(fixture.rt, &opts, &second, &err),
              AVUI_STATUS_ERROR);
    EXPECT_EQ(second, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "terminal.already_acquired");

    avui_session_release(session);

    // Rebirth: the released runtime acquires again cleanly.
    avui_session_h reborn = nullptr;
    EXPECT_EQ(avui_terminal_acquire(fixture.rt, &opts, &reborn, &err),
              AVUI_STATUS_OK);
    ASSERT_NE(reborn, nullptr);

    // Host-driven resize reports the effective size; out params nullable.
    EXPECT_EQ(avui_session_resize(reborn, 100, 30, nullptr, nullptr, &err),
              AVUI_STATUS_OK);
    std::uint32_t cols = 0;
    std::uint32_t rows = 0;
    EXPECT_EQ(avui_session_resize(reborn, 100, 30, &cols, &rows, &err),
              AVUI_STATUS_OK);
    EXPECT_EQ(cols, 100u);
    EXPECT_EQ(rows, 30u);

    // Zero dimensions are a structured invalid-argument.
    EXPECT_EQ(avui_session_resize(reborn, 0, 30, &cols, &rows, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.invalid_argument");

    // A released session fails structured.
    avui_session_release(reborn);
    EXPECT_EQ(avui_session_resize(reborn, 100, 30, &cols, &rows, &err),
              AVUI_STATUS_ERROR);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "terminal.not_acquired");

    avui_session_destroy(reborn);
    avui_session_destroy(session);
}

TEST(Terminal, UnavailableWithoutBackend)
{
    RuntimeFixture fixture; // no backend factory configured
    avui_session_h session = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_terminal_acquire(fixture.rt, nullptr, &session, &err),
              AVUI_STATUS_ERROR);
    EXPECT_EQ(session, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "terminal.unavailable");
}

TEST(Exceptions, InvalidOptionsBecomeStructuredErrors)
{
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.app_id = "";
    opts.app_id_len = 0; // explicit empty app_id violates E1 validation
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_runtime_create(&opts, &rt, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(rt, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.invalid_argument");
    EXPECT_GT(err.message_len, 0u);
}

// The budget-exhausted throw technique depends on GCC's non-reentrant
// exception allocation: under MSVC the exception machinery itself (and
// unwinding state) allocates through operator new, and throwing from the
// override deadlocks the debug heap even with the in-flight guard. The
// containment contract stays proven on GCC/Clang.
#ifndef _MSC_VER
TEST(Exceptions, AllocationFailureContained)
{
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    g_alloc_budget.store(0, std::memory_order_release);
    const avui_status status = avui_runtime_create(nullptr, &rt, &err);
    g_alloc_budget.store(-1, std::memory_order_release);
    EXPECT_EQ(status, AVUI_STATUS_ERROR);
    EXPECT_EQ(rt, nullptr);
    ASSERT_NE(err.code_string, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.allocation_failed");
    // The store stays functional afterwards.
    EXPECT_EQ(avui_runtime_create(nullptr, &rt, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);
}

#endif

#ifndef _MSC_VER
TEST(Exceptions, ErrorStoreAllocationFailureFallsBack)
{
    // Even the error-reporting path may not allocate: the projection still
    // carries a deterministic readable error (literals, no allocation).
    const char bad[] = {static_cast<char>(0xFF)};
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    opts.app_id = bad;
    opts.app_id_len = sizeof(bad);
    avui_runtime_h rt = nullptr;
    avui_error_t err = AVUI_ERROR_INIT;
    g_alloc_budget.store(0, std::memory_order_release);
    const avui_status status = avui_runtime_create(&opts, &rt, &err);
    g_alloc_budget.store(-1, std::memory_order_release);
    // The reporting path could not allocate, so the deterministic literal
    // fallback replaced the abi.invalid_utf8 report.
    EXPECT_EQ(status, AVUI_STATUS_ERROR);
    ASSERT_NE(err.code_string, nullptr);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.allocation_failed");
    EXPECT_NE(err.code, 0);
    ASSERT_NE(err.message, nullptr);
    EXPECT_GT(err.message_len, 0u);
}
#endif

// --- callbacks -------------------------------------------------------------

struct CallbackLog {
    std::atomic<int> calls{0};
    std::atomic<int> nul_events{0};
    std::thread::id last_thread;
    std::string last_event;
};

void AVUI_C_CALL counting_fn(void* user_data, const char* event,
                             size_t event_len)
{
    auto* log = static_cast<CallbackLog*>(user_data);
    log->calls.fetch_add(1, std::memory_order_acq_rel);
    log->last_thread = std::this_thread::get_id();
    log->last_event.assign(event, event_len);
    if (std::memchr(event, '\0', event_len) != nullptr) {
        log->nul_events.fetch_add(1, std::memory_order_acq_rel);
    }
}

TEST(Callbacks, UiThreadDeliveryThroughDrain)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    CallbackLog log;
    ASSERT_EQ(avui_on_event(app, "test.*", 6, counting_fn, &log, nullptr),
              AVUI_STATUS_OK);

    const char event[] = {'t', 'e', 's', 't', '.', 'o', '\0', 'n', 'e'};
    ASSERT_EQ(avui_app_emit_event(app, event, sizeof(event), nullptr),
              AVUI_STATUS_OK);
    EXPECT_EQ(log.calls.load(), 0); // queued, not yet delivered

    std::uint32_t drained = 0;
    ASSERT_EQ(avui_runtime_drain(fixture.rt, 64, &drained, nullptr),
              AVUI_STATUS_OK);
    EXPECT_GE(drained, 1u);
    EXPECT_EQ(log.calls.load(), 1);
    EXPECT_EQ(log.nul_events.load(), 1); // embedded NUL preserved end to end
    EXPECT_EQ(log.last_thread, std::this_thread::get_id());
    EXPECT_EQ(log.last_event.size(), sizeof(event));

    avui_app_destroy(app);
}

TEST(Callbacks, CallingThreadRunsSynchronously)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    CallbackLog log;
    avui_event_subscription_t sub = AVUI_EVENT_SUBSCRIPTION_INIT;
    sub.pattern = "*";
    sub.pattern_len = 1;
    sub.fn = counting_fn;
    sub.user_data = &log;
    sub.thread = AVUI_CALLBACK_THREAD_CALLING;
    std::uint64_t id = 0;
    ASSERT_EQ(avui_on_event_ex(app, &sub, &id, nullptr), AVUI_STATUS_OK);
    EXPECT_NE(id, 0u);

    ASSERT_EQ(avui_app_emit_event(app, "ping", 4, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(log.calls.load(), 1); // ran before emit returned

    // No-call-after-unregister, and unregister of unknown pairs is a no-op.
    EXPECT_EQ(avui_off_event(app, counting_fn, &log, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(avui_off_event(app, counting_fn, &log, nullptr), AVUI_STATUS_OK);
    ASSERT_EQ(avui_app_emit_event(app, "ping", 4, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(log.calls.load(), 1);
    avui_app_destroy(app);
}

TEST(Callbacks, QueuedDeliveryNeverOvertakesUnregister)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    CallbackLog log;
    ASSERT_EQ(avui_on_event(app, "*", 1, counting_fn, &log, nullptr),
              AVUI_STATUS_OK);
    ASSERT_EQ(avui_app_emit_event(app, "queued", 6, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(avui_off_event(app, counting_fn, &log, nullptr), AVUI_STATUS_OK);
    std::uint32_t drained = 0;
    EXPECT_EQ(avui_runtime_drain(fixture.rt, 64, &drained, nullptr),
              AVUI_STATUS_OK);
    EXPECT_EQ(log.calls.load(), 0); // unregistered before the drain
    avui_app_destroy(app);
}

struct SelfUnregister {
    avui_app_h app = nullptr;
    std::atomic<int> calls{0};
};

void AVUI_C_CALL self_unregister_fn(void* user_data, const char*, size_t)
{
    auto* self = static_cast<SelfUnregister*>(user_data);
    self->calls.fetch_add(1, std::memory_order_acq_rel);
    // Self-unregister from inside the invocation must not deadlock.
    EXPECT_EQ(avui_off_event(self->app, self_unregister_fn, self, nullptr),
              AVUI_STATUS_OK);
}

TEST(Callbacks, SelfUnregisterInsideCallback)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    SelfUnregister self;
    self.app = app;
    avui_event_subscription_t sub = AVUI_EVENT_SUBSCRIPTION_INIT;
    sub.pattern = "*";
    sub.pattern_len = 1;
    sub.fn = self_unregister_fn;
    sub.user_data = &self;
    sub.thread = AVUI_CALLBACK_THREAD_CALLING;
    ASSERT_EQ(avui_on_event_ex(app, &sub, nullptr, nullptr), AVUI_STATUS_OK);
    ASSERT_EQ(avui_app_emit_event(app, "x", 1, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(self.calls.load(), 1);
    ASSERT_EQ(avui_app_emit_event(app, "x", 1, nullptr), AVUI_STATUS_OK);
    EXPECT_EQ(self.calls.load(), 1);
    avui_app_destroy(app);
}

TEST(Callbacks, UnregisterRacesEmitters)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    CallbackLog log;
    avui_event_subscription_t sub = AVUI_EVENT_SUBSCRIPTION_INIT;
    sub.pattern = "*";
    sub.pattern_len = 1;
    sub.fn = counting_fn;
    sub.user_data = &log;
    sub.thread = AVUI_CALLBACK_THREAD_CALLING;
    ASSERT_EQ(avui_on_event_ex(app, &sub, nullptr, nullptr), AVUI_STATUS_OK);

    std::atomic<bool> stop{false};
    std::vector<std::thread> emitters;
    for (int i = 0; i < 4; ++i) {
        emitters.emplace_back([&] {
            while (!stop.load(std::memory_order_acquire)) {
                avui_app_emit_event(app, "race", 4, nullptr);
            }
        });
    }
    for (int i = 0; i < 50; ++i) {
        avui_app_emit_event(app, "race", 4, nullptr);
    }
    EXPECT_EQ(avui_off_event(app, counting_fn, &log, nullptr), AVUI_STATUS_OK);
    // After unregister returns, no matching invocation may begin anywhere.
    const int settled = log.calls.load(std::memory_order_acquire);
    stop.store(true, std::memory_order_release);
    for (auto& thread : emitters) {
        thread.join();
    }
    std::uint32_t drained = 0;
    avui_runtime_drain(fixture.rt, 1024, &drained, nullptr);
    EXPECT_EQ(log.calls.load(std::memory_order_acquire), settled);
    avui_app_destroy(app);
}

TEST(Callbacks, DestroyDrainsBeforeReturning)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    CallbackLog log;
    ASSERT_EQ(avui_on_event(app, "*", 1, counting_fn, &log, nullptr),
              AVUI_STATUS_OK);
    ASSERT_EQ(avui_app_emit_event(app, "queued", 6, nullptr), AVUI_STATUS_OK);
    avui_app_destroy(app); // unregisters and drains
    std::uint32_t drained = 0;
    avui_runtime_drain(fixture.rt, 64, &drained, nullptr);
    EXPECT_EQ(log.calls.load(), 0);
}

TEST(Callbacks, RuntimeDestroyDetachesAppHandles)
{
    avui_runtime_h rt = nullptr;
    ASSERT_EQ(avui_runtime_create(nullptr, &rt, nullptr), AVUI_STATUS_OK);
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(rt, &app, nullptr), AVUI_STATUS_OK);
    avui_runtime_destroy(rt);

    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_app_emit_event(app, "x", 1, &err), AVUI_STATUS_ERROR);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.handle_detached");
    avui_app_destroy(app); // still safe
}

TEST(Callbacks, InvalidSubscriptionRejected)
{
    RuntimeFixture fixture;
    avui_app_h app = nullptr;
    ASSERT_EQ(avui_runtime_app(fixture.rt, &app, nullptr), AVUI_STATUS_OK);
    avui_error_t err = AVUI_ERROR_INIT;
    EXPECT_EQ(avui_on_event(app, "*", 1, nullptr, nullptr, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    avui_event_subscription_t sub = AVUI_EVENT_SUBSCRIPTION_INIT;
    sub.pattern = "*";
    sub.pattern_len = 1;
    sub.fn = counting_fn;
    sub.thread = 99;
    EXPECT_EQ(avui_on_event_ex(app, &sub, nullptr, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    const char bad[] = {static_cast<char>(0xC0)};
    EXPECT_EQ(avui_on_event(app, bad, sizeof(bad), counting_fn, nullptr, &err),
              AVUI_STATUS_INVALID_ARGUMENT);
    EXPECT_EQ(as_string(err.code_string, err.code_string_len),
              "abi.invalid_utf8");
    avui_app_destroy(app);
}

TEST(Shutdown, RequestShutdownAccepted)
{
    RuntimeFixture fixture;
    EXPECT_EQ(avui_runtime_request_shutdown(fixture.rt, "done", 4, nullptr),
              AVUI_STATUS_OK);
    avui_error_t err = AVUI_ERROR_INIT;
    const char bad[] = {static_cast<char>(0x80)};
    EXPECT_EQ(avui_runtime_request_shutdown(fixture.rt, bad, sizeof(bad), &err),
              AVUI_STATUS_INVALID_ARGUMENT);
}

} // namespace
