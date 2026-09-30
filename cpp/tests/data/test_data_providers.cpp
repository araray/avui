// Core provider type tests — Table 7.7 (AVUI-DAT-010/011): each
// implemented type's semantics under VirtualClock, the test provider's
// scripted scenarios and fault injection, file read/tail with temp files,
// channel pub/sub, combined merge, and exact real registry entries.
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>

#include "../portable_env.hpp"
#include <string>
#include <utility>
#include <vector>

#include <avui/data/providers.hpp>
#include <avui/data/registry.hpp>
#include <avui/runtime/application.hpp>

namespace avui::data::test {
namespace {

using namespace std::chrono_literals;

struct ProvidersFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"prov", clock};
    // Observer/sink storage must outlive the manager: shutdown emits the
    // final stop transitions synchronously.
    std::vector<Event> state_events;
    std::vector<std::unique_ptr<std::vector<Sample>>> sinks_;
    events::ChannelHub channels;
    ProviderManager manager{app};

    ProvidersFixture() {
        manager.set_state_observer(
            [this](const Event& e) { state_events.push_back(e); });
    }

    void pump() { app.drain(4096); }
    void advance_to(std::int64_t now_ms) {
        clock.set_ms(now_ms);
        pump();
    }
    bool wait_until(const std::function<bool()>& predicate,
                    std::chrono::milliseconds timeout =
                        std::chrono::milliseconds(2000)) {
        const auto deadline = std::chrono::steady_clock::now() + timeout;
        do {
            pump();
            if (predicate()) {
                return true;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        } while (std::chrono::steady_clock::now() < deadline);
        pump();
        return predicate();
    }

    // Track a provider's samples.
    std::vector<Sample>* watch(std::string_view id) {
        auto* sink = new std::vector<Sample>();
        sinks_.emplace_back(sink);
        manager.subscribe(id, [sink](const Sample& s) { sink->push_back(s); });
        return sink;
    }

    ProviderConfig base_config(std::string id) {
        ProviderConfig config;
        config.id = std::move(id);
        config.jitter = 0.0;
        return config;
    }
};

// --- static ---

TEST_F(ProvidersFixture, StaticIsOneShot) {
    // Table 7.7: pull, once — the first successful poll completes it.
    manager.add(std::make_unique<StaticProvider>(base_config("st"),
                                                 nlohmann::json("fixed")));
    auto* got = watch("st");
    manager.start("st");
    pump();
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value, "fixed");
    advance_to(100000); // nothing further, ever
    EXPECT_EQ(got->size(), 1u);
    EXPECT_EQ(manager.lookup("st")->counters().polls, 1u);
}

// --- callable ---

TEST_F(ProvidersFixture, CallablePollsOnTheScheduler) {
    int calls = 0;
    ProviderConfig config = base_config("cb");
    config.interval_ms = 1000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [&calls] { return PollResult::good(++calls); }));
    auto* got = watch("cb");
    manager.start("cb");
    ASSERT_TRUE(wait_until([&] { return got->size() == 1; }));
    advance_to(1000);
    ASSERT_TRUE(wait_until([&] { return got->size() == 2; }));
    advance_to(2000);
    ASSERT_TRUE(wait_until([&] { return got->size() == 3; }));
    ASSERT_EQ(got->size(), 3u); // t = 0, 1000, 2000 (from completion)
    EXPECT_EQ(got->at(0).value, 1);
    EXPECT_EQ(got->at(2).value, 3);
}

TEST_F(ProvidersFixture, CallableThrowingIsContained) {
    // AVUI-DAT-005: a throwing callable is classified, never crashes.
    ProviderConfig config = base_config("throws");
    config.retry.max = 2;
    config.retry.base_ms = 100;
    config.retry.cap_ms = 100;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), []() -> PollResult { throw std::runtime_error("kaput"); }));
    auto* got = watch("throws");
    manager.start("throws");
    ASSERT_TRUE(wait_until([&] {
        return manager.lookup("throws")->state() == ProviderState::DEGRADED;
    }));
    EXPECT_EQ(manager.lookup("throws")->state(), ProviderState::DEGRADED);
    advance_to(100); // retry budget exhausted
    ASSERT_TRUE(wait_until([&] {
        return manager.lookup("throws")->state() == ProviderState::FAILED;
    }));
    EXPECT_EQ(manager.lookup("throws")->state(), ProviderState::FAILED);
    ASSERT_GE(got->size(), 1u);
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_NE(got->at(0).metadata.at("error").get<std::string>().find("kaput"),
              std::string::npos);
}

TEST_F(ProvidersFixture, CallableRejectsEmptyFunction) {
    // No serialized or empty callables, ever (AVUI-DAT-010).
    EXPECT_THROW(CallableProvider(base_config("empty"), CallableProvider::Fn{}),
                 ProviderError);
}

TEST_F(ProvidersFixture, CallableRunsOffWriterAndAwaitsFutureResults) {
    const std::thread::id writer = std::this_thread::get_id();
    std::atomic<bool> invoked{false};
    std::thread::id callback_thread;
    std::promise<PollResult> result_promise;

    CallableProvider::AsyncFn callback = [&] {
        callback_thread = std::this_thread::get_id();
        invoked = true;
        return result_promise.get_future();
    };
    auto* provider = new CallableProvider(base_config("async"), callback);
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("async");
    manager.start("async");

    ASSERT_TRUE(wait_until([&] { return invoked.load(); }));
    EXPECT_NE(callback_thread, writer);
    EXPECT_TRUE(got->empty());
    EXPECT_EQ(provider->callable_counters().active, 1u);

    result_promise.set_value(PollResult::good({{"ready", true}}));
    ASSERT_TRUE(wait_until([&] { return got->size() == 1; }));
    EXPECT_TRUE(got->front().value.at("ready"));
    EXPECT_EQ(provider->callable_counters().completed, 1u);
    EXPECT_EQ(provider->callable_counters().active, 0u);
}

TEST_F(ProvidersFixture, CallableScopeStopCooperativelyCancelsAndDiscards) {
    std::atomic<bool> entered{false};
    std::atomic<bool> observed_cancel{false};
    CallableProvider::ScopedFn callback =
        [&](CallableProvider::Cancellation cancel) {
            entered = true;
            while (!cancel->load()) {
                std::this_thread::sleep_for(1ms);
            }
            observed_cancel = true;
            return PollResult::good("too late");
        };
    auto* provider = new CallableProvider(base_config("cancelled"), callback);
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("cancelled");
    manager.start("cancelled");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    manager.stop("cancelled");
    ASSERT_TRUE(wait_until([&] { return observed_cancel.load(); }));
    ASSERT_TRUE(wait_until([&] {
        return provider->callable_counters().late_discarded == 1;
    }));
    EXPECT_TRUE(got->empty());
    EXPECT_EQ(provider->state(), ProviderState::STOPPED);
}

TEST_F(ProvidersFixture, CallableQueueOverlapRunsOneCollapsedSuccessor) {
    std::atomic<int> calls{0};
    std::atomic<bool> release_first{false};
    ProviderConfig config = base_config("queued");
    config.interval_ms = 10;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Queue;
    auto* provider = new CallableProvider(
        std::move(config), [&] {
            const int call = ++calls;
            if (call == 1) {
                while (!release_first.load()) {
                    std::this_thread::sleep_for(1ms);
                }
            }
            return PollResult::good(call);
        });
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("queued");
    manager.start("queued");
    ASSERT_TRUE(wait_until([&] { return calls.load() == 1; }));

    advance_to(10);
    advance_to(20);
    EXPECT_EQ(provider->callable_counters().queued, 1u);
    EXPECT_EQ(provider->callable_counters().collapsed, 1u);

    release_first = true;
    ASSERT_TRUE(wait_until([&] {
        return calls.load() == 2 && got->size() == 2;
    }));
    EXPECT_EQ(got->at(0).value, 1);
    EXPECT_EQ(got->at(1).value, 2);
}

TEST_F(ProvidersFixture, CallableKillOverlapCancelsOldRunAndPublishesNewRun) {
    std::atomic<int> calls{0};
    std::atomic<bool> first_entered{false};
    ProviderConfig config = base_config("kill");
    config.overlap = OverlapPolicy::Kill;
    auto* provider = new CallableProvider(
        std::move(config), CallableProvider::ScopedFn(
            [&](CallableProvider::Cancellation cancel) {
                const int call = ++calls;
                if (call == 1) {
                    first_entered = true;
                    while (!cancel->load()) {
                        std::this_thread::sleep_for(1ms);
                    }
                    return PollResult::good("cancelled-old");
                }
                return PollResult::good("replacement");
            }));
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("kill");
    manager.start("kill");
    ASSERT_TRUE(wait_until([&] { return first_entered.load(); }));

    EXPECT_EQ(provider->request_refresh().status,
              ProviderRefreshStatus::Accepted);
    ASSERT_TRUE(wait_until([&] { return got->size() == 1; }));
    EXPECT_EQ(got->front().value, "replacement");
    EXPECT_EQ(provider->callable_counters().killed_overlap, 1u);
    EXPECT_GE(provider->callable_counters().late_discarded, 1u);
}

TEST_F(ProvidersFixture, CallableParallelOverlapRequiresAndHonorsCap) {
    ProviderConfig invalid = base_config("parallel-invalid");
    invalid.overlap = OverlapPolicy::Parallel;
    EXPECT_THROW(CallableProvider(std::move(invalid),
                                  [] { return PollResult::good(1); }),
                 ProviderError);

    ProviderConfig config = base_config("parallel");
    config.overlap = OverlapPolicy::Parallel;
    std::atomic<int> calls{0};
    std::atomic<bool> release{false};
    auto* provider = new CallableProvider(
        std::move(config),
        [&] {
            ++calls;
            while (!release.load()) {
                std::this_thread::sleep_for(1ms);
            }
            return PollResult::good(calls.load());
        },
        2);
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("parallel");
    manager.start("parallel");
    ASSERT_TRUE(wait_until([&] { return calls.load() == 1; }));
    EXPECT_EQ(provider->request_refresh().status,
              ProviderRefreshStatus::Accepted);
    ASSERT_TRUE(wait_until([&] { return calls.load() == 2; }));
    EXPECT_EQ(provider->request_refresh().status,
              ProviderRefreshStatus::Skipped);
    EXPECT_EQ(provider->callable_counters().skipped, 1u);

    release = true;
    ASSERT_TRUE(wait_until([&] {
        return provider->callable_counters().completed == 2;
    }));
    EXPECT_FALSE(got->empty()); // latest-value fan-out may coalesce completions
}

TEST_F(ProvidersFixture, CallableExecutorSaturationIsTypedAndCounted) {
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    std::atomic<bool> entered{false};
    std::atomic<bool> release{false};
    ASSERT_TRUE(executor->try_submit([&] {
        entered = true;
        while (!release.load()) {
            std::this_thread::sleep_for(1ms);
        }
    }));
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));
    ASSERT_TRUE(executor->try_submit([] {})); // fill the one queued slot

    auto* provider = new CallableProvider(
        base_config("saturated"), [] { return PollResult::good(1); },
        std::nullopt, executor);
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("saturated");
    manager.start("saturated");
    ASSERT_TRUE(wait_until([&] {
        return provider->callable_counters().executor_rejected == 1;
    }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_EQ(provider->state(), ProviderState::DEGRADED);

    release = true;
    executor->shutdown();
}

TEST_F(ProvidersFixture, CallableTimeoutCancelsRunAndEntersRetryLifecycle) {
    std::atomic<bool> entered{false};
    std::atomic<bool> observed_cancel{false};
    ProviderConfig config = base_config("timeout");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    auto* provider = new CallableProvider(
        std::move(config), CallableProvider::ScopedFn(
            [&](CallableProvider::Cancellation cancel) {
                entered = true;
                while (!cancel->load()) {
                    std::this_thread::sleep_for(1ms);
                }
                observed_cancel = true;
                return PollResult::good("too late");
            }));
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("timeout");
    manager.start("timeout");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_TRUE(got->front().metadata.at("timeout"));
    EXPECT_EQ(provider->state(), ProviderState::DEGRADED);
    EXPECT_EQ(provider->callable_counters().timed_out, 1u);
    EXPECT_EQ(provider->callable_counters().late_discarded, 1u);
    EXPECT_EQ(provider->callable_counters().active, 0u);
    ASSERT_TRUE(wait_until([&] { return observed_cancel.load(); }));
    EXPECT_EQ(got->size(), 1u);
}

TEST_F(ProvidersFixture, CallableLaneRejectionRecoversAtRunDeadline) {
    std::atomic<bool> entered{false};
    std::atomic<bool> release{false};
    ProviderConfig config = base_config("lane-full");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    auto* provider = new CallableProvider(std::move(config), [&] {
        entered = true;
        while (!release.load()) {
            std::this_thread::sleep_for(1ms);
        }
        return PollResult::good("undeliverable");
    });
    manager.add(std::unique_ptr<CallableProvider>(provider));
    auto* got = watch("lane-full");
    manager.start("lane-full");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        ASSERT_EQ(app.queue().post(Message{[] {}, Lane::Provider, "", false, 0}),
                  PostResult::Accepted);
    }
    release = true;
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (provider->callable_counters().queue_rejected == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    ASSERT_EQ(provider->callable_counters().queue_rejected, 1u);
    EXPECT_EQ(provider->callable_counters().active, 1u);

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_TRUE(got->front().metadata.at("timeout"));
    EXPECT_EQ(provider->callable_counters().active, 0u);
    EXPECT_EQ(provider->callable_counters().timed_out, 1u);
}

// --- timer ---

TEST_F(ProvidersFixture, TimerTicksOnVirtualClock) {
    ProviderConfig config = base_config("t");
    config.interval_ms = 100;
    manager.add(std::make_unique<TimerProvider>(std::move(config)));
    auto* got = watch("t");
    manager.start("t");
    pump();
    EXPECT_TRUE(got->empty()); // first tick at t=100, not at start
    advance_to(100);
    advance_to(200);
    advance_to(300); // stepped: missed ticks coalesce (AVUI-RUN-038)
    ASSERT_EQ(got->size(), 3u); // t = 100, 200, 300
    EXPECT_EQ(got->at(0).value.at("tick"), 0);
    EXPECT_EQ(got->at(1).value.at("tick"), 1);
    EXPECT_EQ(got->at(2).value.at("tick"), 2);
    EXPECT_EQ(got->at(0).value.at("timestamp_ms"), 100);
    EXPECT_EQ(got->at(2).value.at("timestamp_ms"), 300);
}

TEST(ProviderTimerScope, CancellationSuppressesTicksAndTeardownRemovesTimer) {
    VirtualClock clock;
    Queue queue;
    Scheduler scheduler(clock, queue);
    Scope scope(ScopeKind::Provider, "timer-provider");
    ProviderConfig config;
    config.id = "scoped-timer";
    config.interval_ms = 100;
    TimerProvider provider(std::move(config));
    int delivered = 0;
    ProviderContext context;
    context.scheduler = &scheduler;
    context.queue = &queue;
    context.scope = &scope;
    context.on_deliver = [&delivered](Provider&, PollResult) { ++delivered; };
    provider.start(std::move(context));
    ASSERT_EQ(scheduler.pending_count(), 1u);

    scope.cancel();
    clock.advance_ms(100);
    EXPECT_EQ(scheduler.run_due(), 1u);
    EXPECT_EQ(queue.drain(), 1u);
    EXPECT_EQ(delivered, 0);
    EXPECT_EQ(scheduler.pending_count(), 1u);

    scope.teardown();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    EXPECT_EQ(provider.state(), ProviderState::STOPPED);
}

TEST_F(ProvidersFixture, TimerRequiresInterval) {
    EXPECT_THROW(TimerProvider(base_config("t")), ProviderError);
}

// --- file ---

class TempFile {
  public:
    explicit TempFile(const std::string& content) {
        static std::uint64_t counter = 0;
        path_ = (std::filesystem::temp_directory_path() /
                 ("avui-m3b-" + std::to_string(avui_test::current_process_id()) + "-" +
                  std::to_string(++counter)))
                    .string();
        write(content);
    }
    ~TempFile() { std::error_code ec; std::filesystem::remove(path_, ec); }

    const std::string& path() const { return path_; }
    void write(const std::string& content) {
        std::ofstream out(path_, std::ios::binary | std::ios::trunc);
        out << content;
    }
    void append(const std::string& content) {
        std::ofstream out(path_, std::ios::binary | std::ios::app);
        out << content;
    }

  private:
    std::string path_;
};

class FileSecretProvider final : public secrets::SecretProvider {
  public:
    explicit FileSecretProvider(std::string value) : value_(std::move(value)) {}

    secrets::SecretResult resolve(std::string_view provider,
                                  std::string_view path) override {
        ++calls;
        last_resolve_thread = std::this_thread::get_id();
        if (provider != "vault" || path != "path") {
            return secrets::SecretResult::failure(
                secrets::SecretError::NotFound);
        }
        return secrets::SecretResult::success(value_);
    }
    std::vector<std::string> configured_providers() const override {
        return {"vault"};
    }
    secrets::SecretProbeResult probe(std::string_view) override {
        return secrets::SecretProbeResult::reachable_result();
    }
    void set_value(std::string value) { value_ = std::move(value); }

    int calls = 0;
    std::thread::id last_resolve_thread;

  private:
    std::string value_;
};

class BlockingFileSecretProvider final : public secrets::SecretProvider {
  public:
    explicit BlockingFileSecretProvider(std::string path)
        : path_(std::move(path)) {}

    secrets::SecretResult resolve(std::string_view provider,
                                  std::string_view path) override {
        std::unique_lock<std::mutex> lock(mutex_);
        ++entered_;
        cv_.notify_all();
        cv_.wait(lock, [&] { return released_; });
        if (provider != "vault" || path != "path") {
            return secrets::SecretResult::failure(
                secrets::SecretError::NotFound);
        }
        return secrets::SecretResult::success(path_);
    }
    std::vector<std::string> configured_providers() const override {
        return {"vault"};
    }
    secrets::SecretProbeResult probe(std::string_view) override {
        return secrets::SecretProbeResult::reachable_result();
    }
    bool wait_until_entered(int count = 1) {
        std::unique_lock<std::mutex> lock(mutex_);
        return cv_.wait_for(lock, 2s, [&] { return entered_ >= count; });
    }
    void release() {
        std::lock_guard<std::mutex> lock(mutex_);
        released_ = true;
        cv_.notify_all();
    }

  private:
    std::string path_;
    std::mutex mutex_;
    std::condition_variable cv_;
    int entered_ = 0;
    bool released_ = false;
};

TEST_F(ProvidersFixture, FileParserDeclarationBoundsFailClosed) {
    TempFile file("data\n");
    FileSpec zero_budget;
    zero_budget.path = file.path();
    zero_budget.max_parse_bytes = 0;
    EXPECT_THROW(FileProvider(base_config("zero-parser-budget"), zero_budget),
                 ProviderError);

    FileSpec oversized_tab;
    oversized_tab.path = file.path();
    oversized_tab.tab_width = 256;
    EXPECT_THROW(FileProvider(base_config("oversized-parser-tab"),
                              oversized_tab),
                 ProviderError);
}

TEST_F(ProvidersFixture, FileReadOneShot) {
    TempFile file("line1\nline2\n");
    manager.add(std::make_unique<FileProvider>(
        base_config("f"), file.path(), FileProvider::Mode::Read));
    auto* got = watch("f");
    manager.start("f");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value,
              nlohmann::json::array(
                  {{{"line", "line1"}}, {{"line", "line2"}}}));
    EXPECT_EQ(got->at(0).metadata.at("bytes"), 12);
    EXPECT_EQ(got->at(0).metadata.at("path"), file.path());
}

TEST_F(ProvidersFixture, FilePathSecretResolvesOnlyForTheReadAndIsRedacted) {
    TempFile file("resolved path is visible here: placeholder");
    file.write("resolved path is visible here: " + file.path());
    auto secrets = std::make_shared<FileSecretProvider>(file.path());
    const std::string reference = "${secret:vault/path}";
    auto* provider = new FileProvider(
        base_config("secret-file"), reference, FileProvider::Mode::Read,
        FileProvider::kDefaultMaxBytes, secrets);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("secret-file");
    manager.start("secret-file");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(provider->path(), reference);
    EXPECT_EQ(secrets->calls, 1);
    EXPECT_EQ(got->front().metadata.at("path"), reference);
    const std::string value = got->front().value.at(0).at("line");
    EXPECT_EQ(value.find(file.path()), std::string::npos);
    EXPECT_NE(value.find("***REDACTED***"), std::string::npos);
}

TEST_F(ProvidersFixture, FileSecretLookupRunsOffTheUiWriter) {
    TempFile file("worker-owned read\n");
    auto secrets = std::make_shared<FileSecretProvider>(file.path());
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    FileSpec spec;
    spec.path = "${secret:vault/path}";
    auto* provider = new FileProvider(
        base_config("off-writer-file"), std::move(spec),
        RecordBuffer::kDefaultCapacity, EvictionPolicy::DropOldest, secrets,
        executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("off-writer-file");
    const std::thread::id writer_thread = std::this_thread::get_id();
    manager.start("off-writer-file");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_NE(secrets->last_resolve_thread, writer_thread);
    EXPECT_EQ(provider->file_counters().sweeps, 1u);
    EXPECT_EQ(provider->file_counters().records, 1u);
}

TEST_F(ProvidersFixture, FileDeadlineRecoversFromNonCooperativeSecretLookup) {
    TempFile file("late file read\n");
    auto secrets =
        std::make_shared<BlockingFileSecretProvider>(file.path());
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    ProviderConfig config = base_config("file-deadline");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    FileSpec spec;
    spec.path = "${secret:vault/path}";
    auto* provider = new FileProvider(
        std::move(config), std::move(spec), RecordBuffer::kDefaultCapacity,
        EvictionPolicy::DropOldest, secrets, executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("file-deadline");
    manager.start("file-deadline");
    pump();
    ASSERT_TRUE(secrets->wait_until_entered());

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->file_counters().timed_out, 1u);
    EXPECT_EQ(provider->file_counters().late_discarded, 1u);
    EXPECT_EQ(provider->file_counters().active, 0u);

    secrets->release();
    ASSERT_TRUE(wait_until([&] {
        return executor->counters().completed == 1 &&
               executor->pending() == 0;
    }));
    EXPECT_EQ(got->size(), 1u);
}

TEST_F(ProvidersFixture, FileLaneRejectionRecoversAtRunDeadline) {
    TempFile file("undeliverable file read\n");
    auto secrets =
        std::make_shared<BlockingFileSecretProvider>(file.path());
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    ProviderConfig config = base_config("file-lane-full");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    FileSpec spec;
    spec.path = "${secret:vault/path}";
    auto* provider = new FileProvider(
        std::move(config), std::move(spec), RecordBuffer::kDefaultCapacity,
        EvictionPolicy::DropOldest, secrets, executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("file-lane-full");
    manager.start("file-lane-full");
    pump();
    ASSERT_TRUE(secrets->wait_until_entered());

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        ASSERT_EQ(app.queue().post(Message{[] {}, Lane::Provider, "", false, 0}),
                  PostResult::Accepted);
    }
    secrets->release();
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (provider->file_counters().queue_rejected == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    ASSERT_EQ(provider->file_counters().queue_rejected, 1u);
    EXPECT_EQ(provider->file_counters().active, 1u);

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->file_counters().active, 0u);
    EXPECT_EQ(provider->file_counters().timed_out, 1u);
}

TEST_F(ProvidersFixture, FileQueueOverlapIsDepthOneAndCounted) {
    TempFile file("queued read\n");
    auto secrets =
        std::make_shared<BlockingFileSecretProvider>(file.path());
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    ProviderConfig config = base_config("queued-file");
    config.interval_ms = 10;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Queue;
    FileSpec spec;
    spec.path = "${secret:vault/path}";
    auto* provider = new FileProvider(
        std::move(config), std::move(spec), RecordBuffer::kDefaultCapacity,
        EvictionPolicy::DropOldest, secrets, executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("queued-file");
    manager.start("queued-file");
    pump();
    const bool entered = secrets->wait_until_entered();
    if (!entered) {
        secrets->release();
    }
    ASSERT_TRUE(entered);

    advance_to(10);
    advance_to(20);
    EXPECT_EQ(provider->file_counters().queued, 1u);
    EXPECT_EQ(provider->file_counters().collapsed, 1u);
    EXPECT_EQ(provider->file_counters().active, 1u);

    secrets->release();
    ASSERT_TRUE(wait_until(
        [&] { return provider->file_counters().sweeps >= 2; }));
    ASSERT_EQ(got->size(), 2u);
    EXPECT_EQ(provider->file_counters().active, 0u);
}

TEST_F(ProvidersFixture, FileKillOverlapCancelsTheSupersededRead) {
    TempFile file("newest read wins\n");
    auto secrets =
        std::make_shared<BlockingFileSecretProvider>(file.path());
    auto executor = std::make_shared<ThreadExecutor>(2, 4);
    ProviderConfig config = base_config("killed-file");
    config.interval_ms = 10;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Kill;
    FileSpec spec;
    spec.path = "${secret:vault/path}";
    auto* provider = new FileProvider(
        std::move(config), std::move(spec), RecordBuffer::kDefaultCapacity,
        EvictionPolicy::DropOldest, secrets, executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("killed-file");
    manager.start("killed-file");
    pump();
    const bool first_entered = secrets->wait_until_entered();
    if (!first_entered) {
        secrets->release();
    }
    ASSERT_TRUE(first_entered);

    advance_to(10);
    const bool second_entered = secrets->wait_until_entered(2);
    if (!second_entered) {
        secrets->release();
    }
    ASSERT_TRUE(second_entered);
    EXPECT_EQ(provider->file_counters().killed_overlap, 1u);
    EXPECT_EQ(provider->file_counters().active, 2u);

    secrets->release();
    ASSERT_TRUE(wait_until([&] {
        const FileProviderCounters counters = provider->file_counters();
        return counters.sweeps == 1 && counters.active == 0;
    }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value,
              nlohmann::json::array({{{"line", "newest read wins"}}}));
    EXPECT_EQ(provider->counters().polls, 2u);
}

TEST_F(ProvidersFixture, FileExecutorSaturationIsTypedAndCounted) {
    TempFile file("not admitted\n");
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    std::mutex mutex;
    std::condition_variable cv;
    bool occupied = false;
    bool release = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock<std::mutex> lock(mutex);
        occupied = true;
        cv.notify_all();
        cv.wait(lock, [&] { return release; });
    }));
    {
        std::unique_lock<std::mutex> lock(mutex);
        const bool started = cv.wait_for(lock, 2s, [&] { return occupied; });
        if (!started) {
            release = true;
            cv.notify_all();
        }
        ASSERT_TRUE(started);
    }
    const bool filled = executor->try_submit([] {});
    if (!filled) {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
        cv.notify_all();
    }
    ASSERT_TRUE(filled);

    FileSpec spec;
    spec.path = file.path();
    auto* provider = new FileProvider(
        base_config("saturated-file"), std::move(spec),
        RecordBuffer::kDefaultCapacity, EvictionPolicy::DropOldest, nullptr,
        executor);
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("saturated-file");
    manager.start("saturated-file");
    pump();
    {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
        cv.notify_all();
    }

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_NE(got->front().metadata.at("error").get<std::string>().find(
                  "queue full"),
              std::string::npos);
    EXPECT_EQ(provider->file_counters().executor_rejected, 1u);
}

TEST_F(ProvidersFixture, FileSecretFailureNeverTouchesTheFilesystem) {
    const std::string reference = "${secret:vault/path}";
    manager.add(std::make_unique<FileProvider>(
        base_config("missing-file-secret"), reference,
        FileProvider::Mode::Read));
    auto* got = watch("missing-file-secret");
    manager.start("missing-file-secret");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().metadata.at("secret_error"),
              "provider-unavailable");
    EXPECT_EQ(got->front().metadata.at("path"), reference);
    EXPECT_EQ(got->front().metadata.at("error"),
              "secret reference resolution failed: provider-unavailable");
}

TEST_F(ProvidersFixture, SecretBackedTailKeepsIdentityAcrossTransientFailure) {
    TempFile first("a\n");
    TempFile second("second\n");
    auto secrets = std::make_shared<FileSecretProvider>(first.path());
    FileProvider provider(base_config("secret-tail"),
                          "${secret:vault/path}", FileProvider::Mode::Tail,
                          FileProvider::kDefaultMaxBytes, secrets);

    PollResult initial = provider.poll();
    ASSERT_TRUE(initial.ok);
    EXPECT_EQ(initial.value,
              nlohmann::json::array({{{"line", "a"}}}));

    secrets->set_value(first.path() + ".missing");
    EXPECT_FALSE(provider.poll().ok);

    secrets->set_value(second.path());
    PollResult recovered = provider.poll();
    ASSERT_TRUE(recovered.ok);
    EXPECT_EQ(recovered.value,
              nlohmann::json::array({{{"line", "second"}}}));
    EXPECT_EQ(recovered.metadata.at("offset_before"), 0);
    EXPECT_TRUE(recovered.metadata.at("rotated"));
}

TEST_F(ProvidersFixture, FileReadSizeBoundIsATruncationError) {
    // Table 7.7 whole-file reads with size limits; DS:DATA-011: exceeding
    // the bound is a truncation error, never unbounded memory.
    TempFile file("12345678901234567890");
    manager.add(std::make_unique<FileProvider>(base_config("big"),
                                               file.path(),
                                               FileProvider::Mode::Read,
                                               /*max_bytes=*/8));
    auto* got = watch("big");
    manager.start("big");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_TRUE(got->at(0).metadata.at("truncated").get<bool>());
    EXPECT_EQ(manager.lookup("big")->state(), ProviderState::DEGRADED);
}

TEST_F(ProvidersFixture, FileReadSelfHealsWhenTheFileAppears) {
    // AVUI-DAT-008 via the file provider: ENOENT exhausts the retry budget,
    // the slow probe keeps running, and creating the file recovers.
    const std::string path =
        (std::filesystem::temp_directory_path() /
         ("avui-m3b-missing-" + std::to_string(avui_test::current_process_id())))
            .string();
    std::error_code ec;
    std::filesystem::remove(path, ec);

    ProviderConfig config = base_config("drop");
    config.retry.max = 1;
    config.retry.base_ms = 100;
    config.retry.cap_ms = 5000;
    manager.add(std::make_unique<FileProvider>(std::move(config), path,
                                               FileProvider::Mode::Read));
    auto* got = watch("drop");
    manager.start("drop");
    pump();
    ASSERT_TRUE(wait_until([&] {
        return manager.lookup("drop")->state() == ProviderState::FAILED;
    }));
    ASSERT_EQ(manager.lookup("drop")->state(), ProviderState::FAILED);

    { // the drop folder delivers late
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        out << "arrived";
    }
    advance_to(5000); // probe at retry.cap
    ASSERT_TRUE(wait_until([&] {
        return manager.lookup("drop")->state() == ProviderState::READY;
    }));
    EXPECT_EQ(manager.lookup("drop")->state(), ProviderState::READY);
    ASSERT_EQ(got->size(), 2u); // the error sample + the recovery sample
    EXPECT_EQ(got->at(1).value,
              nlohmann::json::array({{{"line", "arrived"}}}));
    EXPECT_EQ(got->at(1).quality, SampleQuality::Good);
    std::filesystem::remove(path, ec);
}

TEST_F(ProvidersFixture, FileTailAppendsAndDetectsRotation) {
    TempFile file("a\n");
    ProviderConfig config = base_config("tail");
    config.interval_ms = 500;
    manager.add(std::make_unique<FileProvider>(std::move(config), file.path(),
                                               FileProvider::Mode::Tail));
    auto* provider =
        dynamic_cast<FileProvider*>(manager.lookup("tail"));
    ASSERT_NE(provider, nullptr);
    auto* got = watch("tail");
    manager.start("tail");
    pump();
    EXPECT_TRUE(got->empty());

    advance_to(500); // first sweep picks up the initial content
    ASSERT_TRUE(wait_until([&] { return got->size() == 1; }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value,
              nlohmann::json::array({{{"line", "a"}}}));
    EXPECT_EQ(got->at(0).metadata.at("offset_before"), 0);

    file.append("b\n");
    advance_to(1000);
    ASSERT_TRUE(wait_until([&] { return got->size() == 2; }));
    ASSERT_EQ(got->size(), 2u);
    EXPECT_EQ(got->at(1).value,
              nlohmann::json::array({{{"line", "b"}}}));
    EXPECT_EQ(got->at(1).metadata.at("offset_before"), 2);

    advance_to(1500); // quiet sweep: no new bytes, no envelope
    ASSERT_TRUE(wait_until(
        [&] { return provider->file_counters().sweeps >= 3; }));
    EXPECT_EQ(got->size(), 2u);

    file.write("x\n"); // truncate/replace: size shrink → rotation
    advance_to(2000);
    ASSERT_TRUE(wait_until([&] { return got->size() == 3; }));
    ASSERT_EQ(got->size(), 3u);
    EXPECT_EQ(got->at(2).value,
              nlohmann::json::array({{{"line", "x"}}}));
    EXPECT_TRUE(got->at(2).metadata.at("rotated").get<bool>());
    // Append stream: sequences strictly monotonic, nothing coalesced.
    EXPECT_EQ(got->at(0).sequence, 1u);
    EXPECT_EQ(got->at(2).sequence, 3u);
}

TEST_F(ProvidersFixture, FileReadSanitizesAndParsesDeclaredJsonl) {
    TempFile file(
        "{\"id\":1}\n\x1b]52;c;SGFja2Vk\x07{\"id\":2}\n");
    FileSpec spec;
    spec.path = file.path();
    spec.parser.kind = "jsonl";
    manager.add(std::make_unique<FileProvider>(base_config("parsed-file"),
                                               std::move(spec)));
    auto* got = watch("parsed-file");
    manager.start("parsed-file");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));

    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value,
              nlohmann::json::array({{{"id", 1}}, {{"id", 2}}}));
    EXPECT_EQ(got->front().metadata.at("records"), 2);
}

TEST_F(ProvidersFixture, FileReadPreservesTsvDelimiters) {
    TempFile file("name\tvalue\ncpu\t42\n");
    FileSpec spec;
    spec.path = file.path();
    spec.parser = ParserSpec{"tsv", {{"header", true}}, std::nullopt};
    FileProvider provider(base_config("file-tsv"), std::move(spec));

    const PollResult result = provider.poll();
    ASSERT_TRUE(result.ok) << result.error;
    EXPECT_EQ(result.value,
              nlohmann::json::array(
                  {{{"name", "cpu"}, {"value", "42"}}}));
}

TEST_F(ProvidersFixture, FileReadHonorsUtf8ErrorPolicies) {
    std::string bytes = "a";
    bytes.push_back(static_cast<char>(0xFF));
    bytes += "b\n";
    TempFile file(bytes);

    const auto poll_with = [&](std::string errors) {
        FileSpec spec;
        spec.path = file.path();
        spec.errors = std::move(errors);
        FileProvider provider(base_config("decode"), std::move(spec));
        return provider.poll();
    };
    const PollResult strict = poll_with("strict");
    EXPECT_FALSE(strict.ok);
    EXPECT_NE(strict.error.find("invalid UTF-8"), std::string::npos);
    const PollResult replace = poll_with("replace");
    ASSERT_TRUE(replace.ok);
    EXPECT_EQ(replace.value.at(0).at("line"), "a\xEF\xBF\xBD" "b");
    const PollResult ignore = poll_with("ignore");
    ASSERT_TRUE(ignore.ok);
    EXPECT_EQ(ignore.value.at(0).at("line"), "ab");
}

TEST_F(ProvidersFixture, FileTailPreservesSplitUtf8AndBoundsItsBuffer) {
    std::string prefix = "price=";
    prefix.push_back(static_cast<char>(0xE2));
    prefix.push_back(static_cast<char>(0x82));
    TempFile split(prefix);
    FileSpec split_spec;
    split_spec.path = split.path();
    split_spec.mode = FileMode::Tail;
    split_spec.parser.kind = "lines";
    FileProvider split_provider(base_config("split"), std::move(split_spec));
    const PollResult partial = split_provider.poll();
    EXPECT_TRUE(partial.ok);
    EXPECT_TRUE(partial.no_sample);
    std::string suffix;
    suffix.push_back(static_cast<char>(0xAC));
    suffix.push_back('\n');
    split.append(suffix);
    const PollResult completed = split_provider.poll();
    ASSERT_TRUE(completed.ok);
    EXPECT_EQ(completed.value.at(0).at("line"), "price=€");

    TempFile flood("0\n1\n2\n3\n4\n");
    FileSpec flood_spec;
    flood_spec.path = flood.path();
    flood_spec.mode = FileMode::Tail;
    flood_spec.parser.kind = "lines";
    FileProvider bounded(base_config("bounded"), std::move(flood_spec), 2,
                         EvictionPolicy::DropOldest);
    const PollResult retained = bounded.poll();
    ASSERT_TRUE(retained.ok);
    EXPECT_EQ(retained.value,
              nlohmann::json::array(
                  {{{"line", "3"}}, {{"line", "4"}}}));
    EXPECT_EQ(bounded.buffer().capacity(), 2u);
    EXPECT_EQ(bounded.buffer().dropped(), 3u);
    EXPECT_EQ(bounded.buffer().ingested(), 5u);
    EXPECT_EQ(bounded.config().coalesce, CoalesceMode::AppendConcat);
}

TEST_F(ProvidersFixture, FileParserBudgetSpansOnlyUnfinishedTailWork) {
    TempFile document("{\n");
    FileSpec document_spec;
    document_spec.path = document.path();
    document_spec.mode = FileMode::Tail;
    document_spec.max_bytes = 4;
    document_spec.max_parse_bytes = 5;
    document_spec.parser.kind = "json";
    FileProvider bounded_document(base_config("bounded-document"),
                                  std::move(document_spec));

    const PollResult partial = bounded_document.poll();
    EXPECT_TRUE(partial.ok);
    EXPECT_TRUE(partial.no_sample);
    document.append("\"a\"\n");
    const PollResult overflow = bounded_document.poll();
    EXPECT_FALSE(overflow.ok);
    EXPECT_EQ(overflow.malformed, 1u);
    EXPECT_NE(overflow.error.find("parser input exceeded 5 bytes"),
              std::string::npos);

    TempFile lines("a\n");
    FileSpec line_spec;
    line_spec.path = lines.path();
    line_spec.mode = FileMode::Tail;
    line_spec.max_bytes = 4;
    line_spec.max_parse_bytes = 3;
    line_spec.parser.kind = "lines";
    FileProvider checkpointed(base_config("checkpointed-lines"),
                              std::move(line_spec));
    ASSERT_TRUE(checkpointed.poll().ok);
    lines.append("b\n");
    const PollResult next = checkpointed.poll();
    ASSERT_TRUE(next.ok) << next.error;
    ASSERT_EQ(next.value.size(), 1u);
    EXPECT_EQ(next.value.at(0).at("line"), "b");
}

TEST_F(ProvidersFixture, FileTailSanitizesControlStringsAcrossSweeps) {
    TempFile file("before\x1b]52;c;hidden\n");
    FileSpec spec;
    spec.path = file.path();
    spec.mode = FileMode::Tail;
    spec.parser.kind = "lines";
    FileProvider provider(base_config("split-control-tail"), std::move(spec));

    const PollResult partial = provider.poll();
    EXPECT_TRUE(partial.ok);
    EXPECT_TRUE(partial.no_sample);

    file.append("clipboard\x1b\\after\n");
    const PollResult completed = provider.poll();
    ASSERT_TRUE(completed.ok) << completed.error;
    ASSERT_EQ(completed.value.size(), 1u);
    EXPECT_EQ(completed.value.at(0).at("line"), "beforeafter");
}

TEST_F(ProvidersFixture, FileTailPreservesTsvDelimitersAcrossSweeps) {
    TempFile file("name\tvalue\n");
    FileSpec spec;
    spec.path = file.path();
    spec.mode = FileMode::Tail;
    spec.parser = ParserSpec{"tsv", {{"header", true}}, std::nullopt};
    FileProvider provider(base_config("tail-tsv"), std::move(spec));

    const PollResult header = provider.poll();
    EXPECT_TRUE(header.ok);
    EXPECT_TRUE(header.no_sample);

    file.append("cpu\t42\n");
    const PollResult row = provider.poll();
    ASSERT_TRUE(row.ok) << row.error;
    EXPECT_EQ(row.value,
              nlohmann::json::array(
                  {{{"name", "cpu"}, {"value", "42"}}}));
}

// --- channel ---

TEST_F(ProvidersFixture, ChannelNormalizesChannelRecords) {
    // Table 7.7: the core channel provider applies ordinary push-provider
    // mechanics to an in-process channel subscription (AVUI-DAT-010).
    manager.add(std::make_unique<ChannelProvider>(base_config("feed"), channels,
                                                  "user.metrics"));
    auto* got = watch("feed");
    manager.start("feed");
    pump();
    ASSERT_EQ(manager.lookup("feed")->state(), ProviderState::READY);

    EventEmitter emitter{[this] { return app.next_sequence(); }, clock,
                         "test:channel", EventEmitterOrigin::Application};
    channels.publish(emitter.emit("user.metrics", {{"cpu", 12}}), nullptr);
    channels.publish(emitter.emit("user.other"), nullptr); // filtered out
    pump();

    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value.at("type"), "user.metrics");
    EXPECT_EQ(got->at(0).value.at("payload"), nlohmann::json({{"cpu", 12}}));
    EXPECT_EQ(got->at(0).quality, SampleQuality::Good);
}

TEST_F(ProvidersFixture, ChannelEvictedOffWriterFlushRecoversOnDeadline) {
    auto* provider = new ChannelProvider(base_config("feed"), channels,
                                         "user.metrics");
    manager.add(std::unique_ptr<ChannelProvider>(provider));
    auto* got = watch("feed");
    manager.start("feed");
    pump();

    EventEmitter emitter{[this] { return app.next_sequence(); }, clock,
                         "test:channel", EventEmitterOrigin::Application};
    const Event event = emitter.emit("user.metrics", {{"cpu", 42}});
    std::thread publisher([&] { channels.publish(event, nullptr); });
    publisher.join();
    EXPECT_TRUE(got->empty());
    EXPECT_EQ(provider->buffer().size(), 1u);

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key =
            "evict-channel-flush:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(app.queue().post(std::move(filler)), PostResult::Rejected);
    }

    clock.advance_ms(kChannelFlushRecoveryMs);
    pump();

    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value.at("payload").at("cpu"), 42);
    EXPECT_EQ(provider->buffer().size(), 0u);
    const ChannelProviderCounters counters = provider->channel_counters();
    EXPECT_EQ(counters.received, 1u);
    EXPECT_EQ(counters.queue_rejected, 0u);
    EXPECT_EQ(counters.flush_recovered, 1u);
}

TEST_F(ProvidersFixture, ChannelBurstIsBoundedAndAccountsSourceLoss) {
    auto* provider = new ChannelProvider(base_config("feed"), channels,
                                         "user.tick");
    manager.add(std::unique_ptr<ChannelProvider>(provider));
    auto* got = watch("feed");
    manager.start("feed");
    pump();

    EventEmitter emitter{[this] { return app.next_sequence(); }, clock,
                         "test:channel", EventEmitterOrigin::Application};
    for (std::size_t index = 0; index < kChannelBufferCapacity + 3; ++index) {
        channels.publish(emitter.emit("user.tick", {{"index", index}}),
                         nullptr);
    }
    EXPECT_EQ(provider->buffer().size(), kChannelBufferCapacity);
    EXPECT_EQ(provider->channel_counters().source_dropped, 3u);

    app.drain(10000);
    ASSERT_EQ(got->size(), kChannelBufferCapacity);
    EXPECT_EQ(got->front().value.at("payload").at("index"), 3);
    EXPECT_EQ(got->back().value.at("payload").at("index"),
              kChannelBufferCapacity + 2);
    EXPECT_EQ(provider->counters().dropped, 3u);
}

TEST_F(ProvidersFixture, ChannelSelectorErrorsFailStart) {
    // Keyboard-category patterns are refused (D01:EVT-022): the provider
    // surfaces that as an initialization error (STARTING → FAILED).
    manager.add(std::make_unique<ChannelProvider>(base_config("kbd"), channels,
                                                  "input.key.pressed"));
    manager.start("kbd");
    pump();
    EXPECT_EQ(manager.lookup("kbd")->state(), ProviderState::FAILED);
    ASSERT_FALSE(state_events.empty());
    EXPECT_EQ(state_events.back().payload.at("to"), "failed");
    EXPECT_EQ(state_events.back().payload.at("reason"), "init-error");
}

// --- combined ---

TEST_F(ProvidersFixture, CombinedLatestAllWaitsForEveryMember) {
    manager.add(std::make_unique<StaticProvider>(base_config("a"), 1));
    manager.add(std::make_unique<StaticProvider>(base_config("b"), 2));
    manager.add(std::make_unique<CombinedProvider>(
        base_config("both"), manager, std::vector<std::string>{"a", "b"},
        CombinedProvider::SyncPolicy::LatestAll));
    auto* got = watch("both");
    manager.start("a");
    manager.start("b");
    manager.start("both");
    pump();

    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value,
              nlohmann::json({{"a", 1}, {"b", 2}}));
}

TEST_F(ProvidersFixture, CombinedLatestAnyEmitsOnFirstMember) {
    ProviderConfig slow = base_config("slow");
    slow.interval_ms = 10000;
    slow.run_on_start = false;
    slow.initial_delay_ms = 10000;
    manager.add(std::make_unique<StaticProvider>(base_config("fast"), 1));
    manager.add(std::make_unique<CallableProvider>(
        std::move(slow), [] { return PollResult::good(2); }));
    manager.add(std::make_unique<CombinedProvider>(
        base_config("any"), manager,
        std::vector<std::string>{"fast", "slow"},
        CombinedProvider::SyncPolicy::LatestAny));
    auto* got = watch("any");
    manager.start("fast");
    manager.start("slow");
    manager.start("any");
    pump();

    ASSERT_GE(got->size(), 1u);
    EXPECT_EQ(got->at(0).value.at("fast"), 1);
    EXPECT_TRUE(got->at(0).value.at("slow").is_null());
    advance_to(10000); // the slow member catches up
    ASSERT_TRUE(wait_until(
        [&] { return !got->back().value.at("slow").is_null(); }));
    EXPECT_EQ(got->back().value.at("slow"), 2);
}

TEST_F(ProvidersFixture, CombinedRequiresTwoMembers) {
    EXPECT_THROW(
        CombinedProvider(base_config("one"), manager,
                         std::vector<std::string>{"a"},
                         CombinedProvider::SyncPolicy::LatestAll),
        ProviderError);
}

// --- test (the conformance instrument, AVUI-DAT-011) ---

TEST_F(ProvidersFixture, TestProviderExecutesScriptedStepsOnVirtualClock) {
    std::vector<TestStep> steps = {
        TestStep{100, TestStep::Kind::EmitValue, 42, "", 1, 0, 0},
        TestStep{200, TestStep::Kind::EmitError, nullptr, "boom", 3, 0, 0},
        TestStep{300, TestStep::Kind::EmitValue, 43, "", 1, 0, 0},
    };
    manager.add(std::make_unique<TestProvider>(base_config("tp"),
                                               std::move(steps)));
    auto* got = watch("tp");
    manager.start("tp");
    pump();
    EXPECT_TRUE(got->empty()); // nothing before t=100
    EXPECT_EQ(manager.lookup("tp")->state(), ProviderState::READY);

    advance_to(100);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value, 42);
    EXPECT_EQ(got->at(0).timestamp_ms, 100);

    advance_to(300); // scripted error degrades through the normal path
    ASSERT_EQ(got->size(), 2u);
    EXPECT_EQ(got->at(1).quality, SampleQuality::Error);
    EXPECT_EQ(got->at(1).metadata.at("exit_code"), 3);
    EXPECT_EQ(manager.lookup("tp")->state(), ProviderState::DEGRADED);

    advance_to(600); // scripted recovery
    ASSERT_EQ(got->size(), 3u);
    EXPECT_EQ(got->at(2).value, 43);
    EXPECT_EQ(manager.lookup("tp")->state(), ProviderState::READY);
}

TEST_F(ProvidersFixture, TestProviderFaultInjectionKinds) {
    // AVUI-DAT-011 minimum fault set, driven through the production path.
    std::vector<TestStep> steps;
    const auto step = [](std::int64_t delay, TestStep::Kind kind) {
        TestStep s;
        s.delay_ms = delay;
        s.kind = kind;
        return s;
    };
    steps.push_back(step(0, TestStep::Kind::SpawnFailure));
    steps.push_back(step(0, TestStep::Kind::Timeout));
    steps.push_back(step(0, TestStep::Kind::MidStreamKill));
    steps.push_back(step(0, TestStep::Kind::Overflow));
    steps.push_back(step(0, TestStep::Kind::EmitDegraded));
    steps.push_back(step(0, TestStep::Kind::SequenceGap)); // +1 gap (count 0)
    steps.push_back(step(0, TestStep::Kind::EmitValue));   // after the gap
    ProviderConfig config = base_config("faults");
    config.default_merge = "append"; // record stream: never coalesce
    manager.add(
        std::make_unique<TestProvider>(std::move(config), std::move(steps)));
    auto* got = watch("faults");
    manager.start("faults");
    pump();

    // spawn error, timeout error, partial + kill error, overflow, degraded, good
    ASSERT_EQ(got->size(), 7u);
    EXPECT_TRUE(got->at(0).metadata.at("spawn_failed").get<bool>());
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_TRUE(got->at(1).metadata.at("timeout").get<bool>());
    EXPECT_EQ(got->at(1).quality, SampleQuality::Error);
    EXPECT_TRUE(got->at(2).metadata.at("partial").get<bool>());
    EXPECT_EQ(got->at(2).quality, SampleQuality::Good);
    EXPECT_TRUE(got->at(3).metadata.at("killed").get<bool>());
    EXPECT_EQ(got->at(3).quality, SampleQuality::Error);
    EXPECT_TRUE(got->at(4).metadata.at("truncated").get<bool>());
    EXPECT_EQ(got->at(5).quality, SampleQuality::Degraded);
    EXPECT_EQ(got->at(5).metadata.at("malformed"), 1);
    EXPECT_EQ(got->at(6).quality, SampleQuality::Good);
    // The injected sequence gap shows up downstream (§7.5.3).
    EXPECT_EQ(got->at(5).sequence, 6u);
    EXPECT_EQ(got->at(6).sequence, 8u); // 6 + 1 gap + 1
    // Malformed counts are first-class metrics (DS:DATA-021 analogue).
    EXPECT_EQ(manager.lookup("faults")->counters().malformed, 1u);
}

TEST_F(ProvidersFixture, TestProviderFloodStaysBoundedAndCounted) {
    // Sustained overload injection: lane-2 latest-value coalescing absorbs
    // the flood into one delivery, and the queue counts it (Table 4.7).
    TestStep flood;
    flood.kind = TestStep::Kind::Flood;
    flood.count = 50;
    flood.value = "x";
    manager.add(std::make_unique<TestProvider>(base_config("flood"),
                                               std::vector<TestStep>{flood}));
    auto* got = watch("flood");
    manager.start("flood");
    pump();
    EXPECT_EQ(got->size(), 1u); // coalesced to latest
    EXPECT_GE(app.queue().counters(Lane::Provider).coalesced, 49u);
}

TEST_F(ProvidersFixture, TestProviderRepeatLoopsTheScript) {
    TestStep tick;
    tick.kind = TestStep::Kind::EmitValue;
    tick.value = "loop";
    manager.add(std::make_unique<TestProvider>(
        base_config("rep"), std::vector<TestStep>{tick}, /*repeat=*/true));
    auto* got = watch("rep");
    manager.start("rep");
    pump();
    const std::size_t after_first = got->size();
    ASSERT_GE(after_first, 1u);
    pump(); // same deadline: the rescheduled step fires on the next cycle
    EXPECT_GT(got->size(), after_first);
}

// --- registry (Table 7.7, AVUI-DAT-010) ---

TEST(ProviderRegistry, CoreRegistryRegistersAllTable77Types) {
    ProviderRegistry reg = make_core_provider_registry();
    EXPECT_EQ(reg.names(),
              (std::vector<std::string>{
                  "callable", "channel", "combined", "command",
                  "command-stream", "file", "static", "system", "test",
                  "timer"}));
    for (const std::string& name : reg.names()) {
        ASSERT_TRUE(reg.lookup(name) != nullptr) << name;
        EXPECT_EQ(reg.lookup(name)->origin, "core");
    }
    // Optional-capability extensions are absent until a real implementation
    // is registered; the core registry never advertises throw-only stubs.
    EXPECT_EQ(reg.lookup("http"), nullptr);
    EXPECT_EQ(reg.lookup("stream-socket"), nullptr);
    EXPECT_FALSE(reg.lookup("command")->optional_capability);
    // Kind-default merges (Tables 7.7/7.13).
    EXPECT_EQ(reg.lookup("command-stream")->default_merge, "append");
    EXPECT_EQ(reg.lookup("channel")->default_merge, "append");
    EXPECT_EQ(reg.lookup("static")->default_merge, "replace");
}

TEST(ProviderRegistry, ProcessLayerTypesAreRealFactories) {
    // M3c replaced the stubs: command/command-stream/system construct for
    // valid declarations and reject invalid ones (AVUI-DAT-012…020).
    ProviderRegistry reg = make_core_provider_registry();

    ProviderConfig c1;
    c1.id = "cmd";
    auto p = reg.create("command", std::move(c1),
                        {{"argv", nlohmann::json::array({"/bin/echo", "hi"})}});
    EXPECT_EQ(p->config().default_merge, "replace");

    ProviderConfig c2;
    c2.id = "stream";
    auto s = reg.create("command-stream", std::move(c2),
                        {{"argv", nlohmann::json::array({"/bin/true"})}});
    EXPECT_EQ(s->config().default_merge, "append");
    EXPECT_EQ(s->config().coalesce, CoalesceMode::AppendConcat);

    ProviderConfig c2_exact;
    c2_exact.id = "exact-stream";
    c2_exact.coalesce = CoalesceMode::None;
    auto exact = reg.create(
        "command-stream", std::move(c2_exact),
        {{"argv", nlohmann::json::array({"/bin/true"})}});
    EXPECT_EQ(exact->config().coalesce, CoalesceMode::None);

    // Invalid declarations are configuration errors, not stubs.
    for (const char* name : {"command", "command-stream"}) {
        EXPECT_THROW(reg.create(name, [] { ProviderConfig c; c.id = "x"; return c; }(),
                                nlohmann::json::object()),
                     ProviderError)
            << name;
    }
    // cmd strings with shell metacharacters are syntax errors
    // (AVUI-DAT-012).
    EXPECT_THROW(reg.create("command", [] { ProviderConfig c; c.id = "x"; return c; }(),
                            {{"cmd", "ls | grep x"}}),
                 ProviderError);
    // system: portable CPU default plus compatible legacy views and the
    // complete bounded metric surface.
    ProviderConfig c3;
    c3.id = "sys";
    auto sys = reg.create("system", std::move(c3), nlohmann::json::object());
    EXPECT_EQ(sys->config().default_merge, "replace");
    ProviderConfig c4;
    c4.id = "cpu";
    auto cpu = reg.create("system", std::move(c4), {{"metric", "cpu"}});
    EXPECT_EQ(cpu->poll().metadata.at("metric"), "cpu");
    ProviderConfig c5;
    c5.id = "fs";
    auto filesystem = reg.create("system", std::move(c5),
                                 {{"metric", "filesystem"}, {"path", "/"}});
    EXPECT_EQ(filesystem->poll().value.at("path"), "/");
    EXPECT_THROW(reg.create("system", [] { ProviderConfig c; c.id = "x"; return c; }(),
                            {{"metric", "bogus"}}),
                 ProviderError);
    EXPECT_THROW(reg.create("system", [] { ProviderConfig c; c.id = "x"; return c; }(),
                            {{"metric", "cpu"}, {"path", "/"}}),
                 ProviderError);

}

TEST(ProviderRegistry, OptionalExtensionExistsOnlyWithRealFactory) {
    ProviderRegistry reg = make_core_provider_registry();
    ProviderRegistration http;
    http.name = "http";
    http.mode = ProviderMode::Pull;
    http.default_merge = "replace";
    http.optional_capability = true;
    http.origin = "extension:test-http";
    http.factory = [](ProviderConfig config, const nlohmann::json& value,
                      ProviderFactoryServices) {
        return std::make_unique<StaticProvider>(std::move(config), value);
    };
    ASSERT_TRUE(reg.add(std::move(http)).ok);
    ASSERT_NE(reg.lookup("http"), nullptr);
    EXPECT_TRUE(reg.lookup("http")->optional_capability);
    ProviderConfig config;
    config.id = "http-real";
    std::unique_ptr<Provider> provider =
        reg.create("http", std::move(config), {{"body", "ok"}});
    ASSERT_NE(provider, nullptr);
    EXPECT_EQ(provider->poll().value, (nlohmann::json{{"body", "ok"}}));
}

TEST(ProviderRegistry, CodeOnlyTypesHaveNoConfigFactory) {
    // callable: no serialized callables ever (AVUI-DAT-010); channel and
    // combined need application objects — config wiring is M4.
    ProviderRegistry reg = make_core_provider_registry();
    for (const char* name : {"callable", "channel", "combined"}) {
        EXPECT_THROW(reg.create(name, [] { ProviderConfig c; c.id = "x"; return c; }(),
                                nlohmann::json::object()),
                     ProviderError)
            << name;
    }
}

TEST(ProviderRegistry, UnknownTypeIsAValidationError) {
    ProviderRegistry reg = make_core_provider_registry();
    EXPECT_THROW(reg.create("bogus", [] { ProviderConfig c; c.id = "x"; return c; }(),
                            nlohmann::json::object()),
                 ProviderError);
    EXPECT_FALSE(reg.is_registered("bogus"));
}

TEST(ProviderRegistry, DuplicateRegistrationFollowsTheOverrideRule) {
    // The §6.5.1 duplicate rule applied to providers (Table 7.7).
    ProviderRegistry reg = make_core_provider_registry();
    ProviderRegistration dup;
    dup.name = "static";
    dup.origin = "plugin:mine";
    const ProviderRegistrationResult blocked = reg.add(dup);
    EXPECT_FALSE(blocked.ok);
    EXPECT_NE(blocked.diagnostic.find("core"), std::string::npos);
    EXPECT_NE(blocked.diagnostic.find("plugin:mine"), std::string::npos);

    dup.override_existing = true;
    const ProviderRegistrationResult overridden = reg.add(std::move(dup));
    EXPECT_TRUE(overridden.ok);
    EXPECT_EQ(reg.lookup("static")->origin, "plugin:mine");
}

TEST(ProviderRegistry, FactoryRetainsItsActiveCallbackAcrossOverride) {
    ProviderRegistry registry;
    auto lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> weak = lifetime;
    ProviderRegistration registration;
    registration.name = "extension";
    registration.origin = "app:first";
    registration.factory =
        [&registry, held = lifetime,
         &weak](ProviderConfig config, const nlohmann::json& value,
                ProviderFactoryServices) {
            ProviderRegistration replacement;
            replacement.name = "extension";
            replacement.origin = "app:replacement";
            replacement.override_existing = true;
            replacement.factory =
                [](ProviderConfig next, const nlohmann::json& input,
                   ProviderFactoryServices) {
                    return std::make_unique<StaticProvider>(std::move(next),
                                                            input);
                };
            EXPECT_TRUE(registry.add(std::move(replacement)).ok);
            EXPECT_FALSE(weak.expired());
            return std::make_unique<StaticProvider>(std::move(config), value);
        };
    ASSERT_TRUE(registry.add(std::move(registration)).ok);
    lifetime.reset();
    ProviderConfig config;
    config.id = "extension";
    std::unique_ptr<Provider> provider = registry.create(
        "extension", std::move(config), nlohmann::json{{"value", "first"}});
    EXPECT_TRUE(weak.expired());
    EXPECT_EQ(provider->poll().value, (nlohmann::json{{"value", "first"}}));
}

TEST(ProviderRegistry, BoundaryIsBoundedAndFactoryFailuresStayTypedAndSafe) {
    EXPECT_TRUE(valid_provider_type_name("extension-2"));
    for (const std::string& invalid : std::vector<std::string>{
             "", "-extension", "extension-", "extension--two", "X",
             std::string(257, 'x')}) {
        EXPECT_FALSE(valid_provider_type_name(invalid));
        EXPECT_EQ(ProviderRegistry{}.lookup(invalid), nullptr);
    }

    ProviderRegistry bounded;
    for (std::size_t index = 0; index < 256; ++index) {
        ProviderRegistration registration;
        registration.name = "extension-" + std::to_string(index);
        ASSERT_TRUE(bounded.add(std::move(registration)).ok) << index;
    }
    const std::vector<std::string> before = bounded.names();
    ProviderRegistration overflow;
    overflow.name = "overflow";
    const ProviderRegistrationResult overflow_result =
        bounded.add(std::move(overflow));
    EXPECT_FALSE(overflow_result.ok);
    EXPECT_EQ(bounded.names(), before);

    ProviderRegistration replacement;
    replacement.name = "extension-0";
    replacement.origin = "replacement";
    replacement.override_existing = true;
    EXPECT_TRUE(bounded.add(std::move(replacement)).ok);
    EXPECT_EQ(bounded.size(), 256u);

    ProviderRegistration invalid_merge;
    invalid_merge.name = "invalid-merge";
    invalid_merge.default_merge = "upsert";
    EXPECT_FALSE(ProviderRegistry{}.add(std::move(invalid_merge)).ok);
    ProviderRegistration invalid_status;
    invalid_status.name = "invalid-status";
    invalid_status.status = std::string(257, 'x');
    EXPECT_FALSE(ProviderRegistry{}.add(std::move(invalid_status)).ok);

    ProviderRegistry factories;
    ProviderRegistration failing;
    failing.name = "failing";
    failing.factory = [](ProviderConfig, const nlohmann::json&,
                         ProviderFactoryServices)
        -> std::unique_ptr<Provider> {
        throw std::runtime_error("\x1b]52;clipboard\x07" +
                                 std::string(2'000, 'x'));
    };
    ASSERT_TRUE(factories.add(std::move(failing)).ok);
    ProviderConfig failed_config;
    failed_config.id = "failed";
    try {
        (void)factories.create("failing", std::move(failed_config),
                               nlohmann::json::object());
        FAIL() << "throwing factory unexpectedly succeeded";
    } catch (const ProviderError& error) {
        const std::string diagnostic = error.what();
        EXPECT_EQ(diagnostic.find('\x1b'), std::string::npos);
        EXPECT_LT(diagnostic.size(), 1'300u);
    }

    ProviderRegistration null_factory;
    null_factory.name = "null-factory";
    null_factory.factory = [](ProviderConfig, const nlohmann::json&,
                              ProviderFactoryServices) {
        return std::unique_ptr<Provider>{};
    };
    ASSERT_TRUE(factories.add(std::move(null_factory)).ok);
    ProviderConfig null_config;
    null_config.id = "null";
    EXPECT_THROW(factories.create("null-factory", std::move(null_config),
                                  nlohmann::json::object()),
                 ProviderError);
}

TEST_F(ProvidersFixture, RegistryCreatesStaticAndTestProviders) {
    // Low-level factories consume the same documents accepted by the schema
    // pipeline and retain direct-API semantic validation.
    ProviderRegistry reg = make_core_provider_registry();
    ProviderConfig config = base_config("reg-static");
    auto p = reg.create("static", std::move(config), {{"value", 7}});
    manager.add(std::move(p));
    auto* got = watch("reg-static");
    manager.start("reg-static");
    pump();
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->at(0).value, 7);

    ProviderConfig tconfig = base_config("reg-test");
    auto tp = reg.create("test", std::move(tconfig),
                         {{"steps",
                           nlohmann::json::array(
                               {{{"delay_ms", 10},
                                 {"kind", "degraded"},
                                 {"value", 9},
                                 {"malformed", 3}}})}});
    const auto* typed = dynamic_cast<const TestProvider*>(tp.get());
    ASSERT_NE(typed, nullptr);
    ASSERT_EQ(typed->steps().size(), 1u);
    EXPECT_EQ(typed->steps().front().malformed, 3u);
    manager.add(std::move(tp));
    auto* tgot = watch("reg-test");
    manager.start("reg-test");
    pump();
    EXPECT_TRUE(tgot->empty());
    advance_to(10);
    ASSERT_EQ(tgot->size(), 1u);
    EXPECT_EQ(tgot->at(0).value, 9);
    EXPECT_EQ(tgot->at(0).quality, SampleQuality::Degraded);
    EXPECT_EQ(tgot->at(0).metadata.at("malformed"), 3);

    const auto invalid_config = [] {
        ProviderConfig selected;
        selected.id = "invalid-test";
        return selected;
    };
    for (const nlohmann::json& declaration : {
             nlohmann::json{{"steps", nlohmann::json::array({42})}},
             nlohmann::json{{"steps", nlohmann::json::array(
                                          {{{"delay_ms", -1}}})}},
             nlohmann::json{{"steps", nlohmann::json::array(
                                          {{{"count", 65'537}}})}},
             nlohmann::json{{"steps", nlohmann::json::array(
                                          {{{"malformed", "three"}}})}},
             nlohmann::json{{"steps", nlohmann::json::array(
                                          {{{"exit_code", 1LL << 40}}})}},
             nlohmann::json{{"steps", nlohmann::json::array({{{"kind", 7}}})}},
             nlohmann::json{{"steps", nlohmann::json::array({{{"error", 7}}})}},
             nlohmann::json{{"steps", nlohmann::json::array(
                                          {{{"kind", "value"}}})},
                            {"repeat", "yes"}},
         }) {
        EXPECT_THROW(reg.create("test", invalid_config(), declaration),
                     ProviderError);
    }

    TestStep negative_delay;
    negative_delay.delay_ms = -1;
    EXPECT_THROW(TestProvider(invalid_config(), {negative_delay}), ProviderError);
    TestStep excessive_count;
    excessive_count.count = 65'537;
    EXPECT_THROW(TestProvider(invalid_config(), {excessive_count}), ProviderError);
}

} // namespace
} // namespace avui::data::test
