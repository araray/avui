// Core provider types — Table 7.7 core-1.0 set (AVUI-DAT-010/011).
//
// Implemented here (M3b): static, callable, timer, file, channel,
// combined, test. command/command-stream/system are implemented in their
// dedicated modules. Optional-capability extension providers are registered
// only by embeddings that supply real implementations.
//
// Every type traverses the SAME lifecycle/envelope/queue path as
// production providers (AVUI-DAT-011) — determinism comes from the
// injected virtual clock and scripted inputs, never from a parallel mock
// implementation.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <avui/data/buffers.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/parsers.hpp>
#include <avui/data/provider.hpp>
#include <avui/events/channels.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/secrets/provider.hpp>

namespace avui::data {

// --- static (Table 7.7: pull, once; merge replace) ---
// Fixed value from configuration or code. One-shot: the first successful
// poll completes it (§7.1.1); it then sits READY until stopped.
class StaticProvider final : public Provider {
  public:
    StaticProvider(ProviderConfig config, nlohmann::json value);
    PollResult poll() override;

  private:
    nlohmann::json value_;
};

// --- callable (Table 7.7: pull; merge replace) ---
// Invokes a registered, trusted std::function within the provider scope.
// Serialized callables are NEVER accepted: declarative construction can only
// ask the embedding's trusted resolver for a function registered under that
// provider ID (§7.1/AVUI-DAT-010). Runtime-managed calls always execute on a
// bounded worker pool; sync and future-returning callables therefore never
// block the single writer (AVUI-DAT-001/003).
struct CallableProviderCounters {
    std::uint64_t completed = 0;
    std::uint64_t skipped = 0;
    std::uint64_t queued = 0;
    std::uint64_t collapsed = 0;
    std::uint64_t killed_overlap = 0;
    std::uint64_t executor_rejected = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t timed_out = 0;
    std::uint64_t late_discarded = 0;
    std::uint32_t active = 0;

    nlohmann::json to_json() const;
};

class CallableProvider final : public Provider {
  public:
    using Cancellation = std::shared_ptr<std::atomic<bool>>;
    using Fn = std::function<PollResult()>;
    using ScopedFn = std::function<PollResult(Cancellation)>;
    using AsyncFn = std::function<std::future<PollResult>()>;
    using ScopedAsyncFn =
        std::function<std::future<PollResult>(Cancellation)>;

    CallableProvider(
        ProviderConfig config, Fn fn,
        std::optional<std::uint32_t> max_parallel = std::nullopt,
        std::shared_ptr<ThreadExecutor> executor = nullptr);
    CallableProvider(
        ProviderConfig config, ScopedFn fn,
        std::optional<std::uint32_t> max_parallel = std::nullopt,
        std::shared_ptr<ThreadExecutor> executor = nullptr);
    CallableProvider(
        ProviderConfig config, AsyncFn fn,
        std::optional<std::uint32_t> max_parallel = std::nullopt,
        std::shared_ptr<ThreadExecutor> executor = nullptr);
    CallableProvider(
        ProviderConfig config, ScopedAsyncFn fn,
        std::optional<std::uint32_t> max_parallel = std::nullopt,
        std::shared_ptr<ThreadExecutor> executor = nullptr);

    // Direct code-level invocation remains available for embeddings. The
    // provider lifecycle never calls this method on the writer thread.
    PollResult poll() override;
    bool supports_manual_refresh() const override { return true; }
    ProviderRefreshResult request_refresh() override;
    CallableProviderCounters callable_counters() const;
    const std::optional<std::uint32_t>& max_parallel() const {
        return max_parallel_;
    }

  protected:
    void on_start() override;
    void on_stop() override;
    bool self_scheduled() const override { return true; }

  private:
    using WorkFn = std::function<PollResult(Cancellation)>;
    struct PrivateTag {};
    struct RunState {
        Cancellation cancel;
        Scheduler::TimerId timeout_timer = 0;
    };

    CallableProvider(ProviderConfig config, WorkFn work,
                     std::optional<std::uint32_t> max_parallel,
                     std::shared_ptr<ThreadExecutor> executor, PrivateTag);
    ProviderRefreshResult run_due();
    bool start_run();
    void on_run_timeout(std::uint64_t run_id);
    void on_run_complete(std::uint64_t run_id, PollResult result);
    void schedule_after_run(bool ok);
    void arm_periodic_from_start();

    WorkFn work_;
    std::optional<std::uint32_t> max_parallel_;
    std::shared_ptr<ThreadExecutor> executor_;
    CallableProviderCounters callable_counters_;
    std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected_;
    std::map<std::uint64_t, RunState> runs_;
    std::uint64_t next_run_id_ = 1;
    bool queued_run_ = false;
};

// --- timer (Table 7.7: push; merge replace) ---
// Periodic ticks from the monotonic scheduler clock (virtual time in
// tests). Each tick emits {"tick": n, "timestamp_ms": now} (the value
// shape is an M3b interpretation — the spec pins no timer payload).
class TimerProvider final : public Provider {
  public:
    // Requires config.interval_ms (the tick period).
    explicit TimerProvider(ProviderConfig config);

  protected:
    void on_start() override;
    void on_stop() override;

  private:
    Scheduler::TimerId tick_timer_ = 0;
    std::uint64_t tick_count_ = 0;
};

// --- file (Table 7.7: pull read / push tail) ---
// Read mode: whole-file reads with a size bound (max_bytes), sanitization,
// and the declared Table 7.12 parser, merge replace. Tail mode: polls
// identity/size on the scheduler and incrementally parses appended bytes into
// append record batches; size shrink or identity replacement resets to zero.
// A ${secret:provider/path} path template resolves only for each read/tail
// sweep; diagnostics and metadata retain the reference spelling, never the
// resolved path (AVUI-CFG-020).
enum class FileMode : std::uint8_t { Read, Tail };

struct FileSpec {
    std::string path;
    FileMode mode = FileMode::Read;
    std::uint64_t max_bytes = 8u * 1024u * 1024u;
    ParserSpec parser;
    std::string encoding = "utf-8";
    std::string errors = "replace";
    std::uint16_t tab_width = 8;
    std::uint64_t max_parse_bytes = kDefaultMaxParseBytes;
    std::optional<std::uint32_t> max_parallel;
};

struct FileAcquisition;

struct FileProviderCounters {
    std::uint64_t sweeps = 0;
    std::uint64_t bytes_read = 0;
    std::uint64_t records = 0;
    std::uint64_t batches = 0;
    std::uint64_t rotations = 0;
    std::uint64_t truncated_sweeps = 0;
    std::uint64_t skipped = 0;
    std::uint64_t queued = 0;
    std::uint64_t collapsed = 0;
    std::uint64_t killed_overlap = 0;
    std::uint64_t executor_rejected = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t timed_out = 0;
    std::uint64_t late_discarded = 0;
    std::uint32_t active = 0;

    nlohmann::json to_json() const;
};

class FileProvider final : public Provider {
  public:
    using Mode = FileMode;

    FileProvider(
        ProviderConfig config, FileSpec spec,
        std::size_t buffer_capacity = RecordBuffer::kDefaultCapacity,
        EvictionPolicy eviction = EvictionPolicy::DropOldest,
        std::shared_ptr<secrets::SecretProvider> secrets = nullptr,
        std::shared_ptr<ThreadExecutor> executor = nullptr);

    // Read mode: pull; interval optional (absent = one-shot read).
    // Tail mode: push; interval_ms is the mtime/size poll period.
    FileProvider(ProviderConfig config, std::string path, Mode mode,
                 std::uint64_t max_bytes = kDefaultMaxBytes,
                 std::shared_ptr<secrets::SecretProvider> secrets = nullptr);

    static constexpr std::uint64_t kDefaultMaxBytes = 8u * 1024u * 1024u;

    const FileSpec& file_spec() const { return spec_; }
    const std::string& path() const { return spec_.path; }
    Mode file_mode() const { return spec_.mode; }
    // Thread-safe snapshot; file workers own the live tail buffer.
    RecordBuffer buffer() const;
    FileProviderCounters file_counters() const;

    PollResult poll() override; // read mode (and the tail sweep)
    bool supports_manual_refresh() const override {
        return spec_.mode == Mode::Read;
    }
    ProviderRefreshResult request_refresh() override;

  protected:
    void on_start() override;
    void on_stop() override;
    // Tail mode registers its own sweep timer (Table 7.7 push mode).
    bool self_scheduled() const override { return true; }

  private:
    struct RunState {
        std::shared_ptr<std::atomic<bool>> cancel;
        Scheduler::TimerId timeout_timer = 0;
    };

    ProviderRefreshResult run_due();
    bool start_run();
    void on_run_timeout(std::uint64_t run_id);
    void on_run_complete(std::uint64_t run_id, PollResult result);
    void schedule_after_run(bool ok);
    void arm_periodic_from_start();
    void reset_acquisition();

    FileSpec spec_;
    std::shared_ptr<secrets::SecretProvider> secrets_;
    std::size_t buffer_capacity_;
    EvictionPolicy eviction_;
    std::shared_ptr<FileAcquisition> acquisition_;
    std::shared_ptr<ThreadExecutor> executor_;
    FileProviderCounters file_counters_;
    std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected_;
    std::map<std::uint64_t, RunState> runs_;
    std::uint64_t next_run_id_ = 1;
    bool queued_run_ = false;
};

// --- test (Table 7.7: the conformance instrument, AVUI-DAT-011) ---
// Executes a declared script of (delay, value-or-error) steps against the
// injected virtual clock: fixed sequences, controlled latency, and fault
// injection. Fault kinds cover the AVUI-DAT-011 minimum: non-OK exits,
// timeout expiry, mid-stream kill, output-limit overflow, malformed
// records, and sustained flood.
struct TestStep {
    enum class Kind : std::uint8_t {
        EmitValue,     // one good sample carrying `value`
        EmitDegraded,  // partial-data sample (quality degraded; `malformed`)
        EmitError,     // non-OK exit simulation (`error`, exit_code)
        SpawnFailure,  // process could not be created (`error`)
        Timeout,       // timeout expiry (§7.3.2 kill-sequence outcome)
        MidStreamKill, // partial sample then a mid-stream kill error
        Overflow,      // output-limit overflow (truncation error, DS:DATA-011)
        Flood,         // `count` good samples in one step (sustained overload)
        SequenceGap,   // skip `count` envelope sequence numbers (§7.5.3)
        Wait,          // pure delay, no sample
    };

    std::int64_t delay_ms = 0; // virtual-clock delay BEFORE the step runs
    Kind kind = Kind::EmitValue;
    nlohmann::json value = nullptr;
    std::string error;
    int exit_code = 1;         // non-OK exit for EmitError
    std::uint64_t malformed = 0;
    std::uint64_t count = 0;   // Flood / SequenceGap
};

class TestProvider final : public Provider {
  public:
    // Mode is declared per script (Table 7.7); merge is declared per
    // instance via config.default_merge.
    TestProvider(ProviderConfig config, std::vector<TestStep> steps,
                 bool repeat = false);

    const std::vector<TestStep>& steps() const { return steps_; }
    bool repeat() const { return repeat_; }

  protected:
    void on_start() override;
    void on_stop() override;
    // The script drives delivery on its own step timers (AVUI-DAT-011).
    bool self_scheduled() const override { return true; }

  private:
    void schedule_step(std::size_t index, std::int64_t additional_delay_ms);
    void execute_step(std::size_t index);

    std::vector<TestStep> steps_;
    bool repeat_;
    Scheduler::TimerId step_timer_ = 0;
};

// --- channel (Table 7.7: push; merge append) ---
// Subscribes to the typed pub/sub channels of file 04 §5.6.9 and
// normalizes channel records into the envelope stream (AVUI-DAT-010), so
// typed-channel feeds never depend on the optional stream-socket provider.
// The subscription is lifecycle-scoped to the provider scope
// (AVUI-EVT-013): it cancels with the provider.
inline constexpr std::size_t kChannelBufferCapacity = 1024;
inline constexpr std::size_t kChannelDrainRecords = 128;
inline constexpr std::int64_t kChannelFlushRecoveryMs = 50;

struct ChannelProviderCounters {
    std::uint64_t received = 0;
    std::uint64_t source_dropped = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t flush_recovered = 0;

    nlohmann::json to_json() const;
};

class ChannelProvider final : public Provider {
  public:
    // `selector_text` is the combined `event-pattern @ tag-query` selector
    // (AVUI-TAG-012); `types` may be null (query-half matching disabled).
    ChannelProvider(ProviderConfig config, events::ChannelHub& hub,
                    std::string selector_text,
                    const tags::TypeRegistry* types = nullptr);

    const std::string& selector_text() const { return selector_text_; }
    RecordBuffer buffer() const;
    ChannelProviderCounters channel_counters() const;

  protected:
    void on_start() override;
    void on_stop() override;

  private:
    void accept_event(std::uint64_t generation, const Event& event);
    void post_flush(std::uint64_t generation);
    void drain_records(std::uint64_t generation, bool recovered = false);
    void recover_flush(std::uint64_t generation);

    events::ChannelHub* hub_;
    std::string selector_text_;
    const tags::TypeRegistry* types_;
    mutable std::mutex channel_mutex_;
    RecordBuffer buffer_{kChannelBufferCapacity};
    ChannelProviderCounters channel_counters_;
    std::uint64_t accounted_drops_ = 0;
    std::uint64_t generation_ = 0;
    bool flush_posted_ = false;
    Queue* channel_queue_ = nullptr;
    Scheduler::TimerId flush_watchdog_ = 0;
};

// --- combined (Table 7.7: pull or push; merge declared per instance) ---
// Derives a value from two or more providers under a declared
// synchronization policy. Latest-all/latest-any can operate as push
// derivations or as interval-polled snapshots over the latest member values.
// The draft names join-by-sequence-window but does not declare a window bound;
// declarative construction rejects that spelling rather than inventing one.
class CombinedProvider final : public Provider {
  public:
    enum class SyncPolicy : std::uint8_t {
        LatestAll, // emit once every member has produced; then per update
        LatestAny, // emit on every member sample
    };

    CombinedProvider(ProviderConfig config, ProviderManager& manager,
                     std::vector<std::string> member_ids, SyncPolicy policy,
                     ProviderMode mode = ProviderMode::Push);

    const std::vector<std::string>& member_ids() const { return member_ids_; }
    SyncPolicy policy() const { return policy_; }

  protected:
    void on_start() override;
    void on_stop() override;
    PollResult poll() override;

  private:
    void on_member_sample(std::size_t member_index, const Sample& sample);

    ProviderManager* manager_;
    std::vector<std::string> member_ids_;
    SyncPolicy policy_;
    std::vector<ProviderManager::SubscriptionId> subscriptions_;
    std::vector<std::optional<nlohmann::json>> latest_; // per member
    std::size_t produced_count_ = 0;
};

} // namespace avui::data
