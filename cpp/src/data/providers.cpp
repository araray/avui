// Core provider types implementation — Table 7.7 core-1.0 set
// (AVUI-DAT-010/011). All types share the base-class lifecycle, envelope,
// and queue path (AVUI-DAT-011).
#include <avui/data/providers.hpp>

#include <atomic>
#include <cerrno>
#include <cstring>
#include <fstream>
#include <iterator>
#include <mutex>
#include <sys/stat.h>
#include <utility>

#ifdef _WIN32
#include <avui/portable/windows.hpp>
#endif

#include <avui/data/redaction.hpp>

#include "i18n_messages.hpp"

namespace {

// Stable file identity for tail rotation detection. POSIX uses
// (st_dev, st_ino); Windows' struct stat reports st_ino == 0 for every
// file, so the identity is the volume serial + file index from the open
// handle (GetFileInformationByHandle) — the same replacement the
// framework's Python realization keys on.
struct FileIdentity {
    std::uint64_t high = 0;
    std::uint64_t low = 0;
};

FileIdentity file_identity(const std::string& path) {
#ifdef _WIN32
    const std::wstring wide(path.begin(), path.end());
    HANDLE handle = CreateFileW(wide.c_str(), GENERIC_READ,
                                FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                                OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return {};
    }
    BY_HANDLE_FILE_INFORMATION info{};
    const bool ok = GetFileInformationByHandle(handle, &info) != 0;
    CloseHandle(handle);
    if (!ok) {
        return {};
    }
    return {((std::uint64_t)info.nFileIndexHigh << 32) | info.nFileIndexLow,
            info.dwVolumeSerialNumber};
#else
    struct stat probe {};
    if (::stat(path.c_str(), &probe) != 0) {
        return {};
    }
    return {static_cast<std::uint64_t>(probe.st_dev),
            static_cast<std::uint64_t>(probe.st_ino)};
#endif
}

} // namespace

namespace avui::data {

namespace {

constexpr std::size_t kMaxTestSteps = 65'536;
constexpr std::uint64_t kMaxTestCount = 65'536;

PollResult file_open_failure(const std::string& display_path, int err) {
    PollResult r = PollResult::failure("cannot open '" + display_path +
                                       "': " + std::strerror(err));
    r.metadata["path"] = display_path;
    return r;
}

Redactor operation_redactor(
    const std::vector<std::string>& resolved_values) {
    RedactionPolicy policy;
    policy.secret_values = resolved_values;
    return Redactor(std::move(policy));
}

std::shared_ptr<ThreadExecutor> default_provider_executor() {
    static std::weak_ptr<ThreadExecutor> weak;
    static std::mutex mutex;
    std::lock_guard<std::mutex> lock(mutex);
    std::shared_ptr<ThreadExecutor> shared = weak.lock();
    if (!shared) {
        shared = std::make_shared<ThreadExecutor>();
        weak = shared;
    }
    return shared;
}

FileSpec legacy_file_spec(std::string path, FileMode mode,
                          std::uint64_t max_bytes) {
    FileSpec spec;
    spec.path = std::move(path);
    spec.mode = mode;
    spec.max_bytes = max_bytes;
    return spec;
}

void redact_records(std::vector<nlohmann::json>& records,
                    const Redactor& redactor) {
    for (auto& record : records) {
        redactor.redact_explicit_values(record);
    }
}

void append_buffer_records(RecordBuffer& buffer,
                           std::vector<nlohmann::json>& output) {
    output.reserve(output.size() + buffer.size());
    for (std::size_t index = 0; index < buffer.size(); ++index) {
        output.push_back(buffer.at(index).record);
    }
    buffer.consume_oldest(buffer.size());
}

std::vector<nlohmann::json>
retain_tail_records(RecordBuffer& buffer,
                    std::vector<nlohmann::json> records) {
    std::vector<nlohmann::json> output;
    for (auto& record : records) {
        if (buffer.policy() == EvictionPolicy::Block &&
            buffer.size() == buffer.capacity()) {
            // The synchronous provider cannot park the writer. Drain one
            // bounded chunk into this envelope, then resume ingestion; the
            // complete envelope remains bounded by the per-sweep byte cap.
            append_buffer_records(buffer, output);
        }
        if (buffer.ingest(std::move(record)) == IngestResult::WouldBlock) {
            throw ProviderError("READY", "drain blocked file buffer", "file");
        }
    }
    append_buffer_records(buffer, output);
    return output;
}

} // namespace

struct FileAcquisition {
    FileAcquisition(FileSpec spec, std::size_t capacity,
                    EvictionPolicy eviction,
                    std::shared_ptr<secrets::SecretProvider> secrets)
        : spec_(std::move(spec)), secrets_(std::move(secrets)),
          buffer_(capacity, eviction) {
        if (spec_.mode == FileMode::Tail) {
            reset_tail_parser();
        }
    }

    void reset_tail_parser();
    PollResult poll(const std::atomic<bool>* run_cancel = nullptr);

    bool is_cancelled(const std::atomic<bool>* run_cancel) const {
        return cancelled.load() ||
               (run_cancel != nullptr && run_cancel->load());
    }

    FileSpec spec_;
    std::shared_ptr<secrets::SecretProvider> secrets_;
    RecordBuffer buffer_;
    std::uint64_t tail_offset_ = 0;
    std::uint64_t tail_device_ = 0;
    std::uint64_t tail_inode_ = 0;
    bool tail_identity_known_ = false;
    std::unique_ptr<ParserPipeline> tail_pipeline_;
    std::uint64_t tail_counted_malformed_ = 0;
    std::uint64_t tail_counted_skipped_ = 0;
    std::uint64_t tail_counted_short_rows_ = 0;
    std::atomic<bool> cancelled{false};
    mutable std::mutex tail_mutex_;
};

nlohmann::json FileProviderCounters::to_json() const {
    return {{"sweeps", sweeps},
            {"bytes_read", bytes_read},
            {"records", records},
            {"batches", batches},
            {"rotations", rotations},
            {"truncated_sweeps", truncated_sweeps},
            {"skipped", skipped},
            {"queued", queued},
            {"collapsed", collapsed},
            {"killed_overlap", killed_overlap},
            {"executor_rejected", executor_rejected},
            {"queue_rejected", queue_rejected},
            {"timed_out", timed_out},
            {"late_discarded", late_discarded},
            {"active", active}};
}

// --- static ---

StaticProvider::StaticProvider(ProviderConfig config, nlohmann::json value)
    : Provider(std::move(config)), value_(std::move(value)) {
    mutable_config().mode = ProviderMode::Pull;      // Table 7.7: pull, once
    mutable_config().default_merge = "replace";
}

PollResult StaticProvider::poll() {
    return PollResult::good(value_);
}

// --- callable ---

CallableProvider::CallableProvider(
    ProviderConfig config, Fn fn,
    std::optional<std::uint32_t> max_parallel,
    std::shared_ptr<ThreadExecutor> executor)
    : CallableProvider(
          std::move(config),
          fn ? WorkFn([selected = std::move(fn)](Cancellation) {
              return selected();
          }) : WorkFn{},
          max_parallel, std::move(executor), PrivateTag{}) {}

CallableProvider::CallableProvider(
    ProviderConfig config, ScopedFn fn,
    std::optional<std::uint32_t> max_parallel,
    std::shared_ptr<ThreadExecutor> executor)
    : CallableProvider(std::move(config), WorkFn(std::move(fn)), max_parallel,
                       std::move(executor), PrivateTag{}) {}

CallableProvider::CallableProvider(
    ProviderConfig config, AsyncFn fn,
    std::optional<std::uint32_t> max_parallel,
    std::shared_ptr<ThreadExecutor> executor)
    : CallableProvider(
          std::move(config),
          fn ? WorkFn([selected = std::move(fn)](Cancellation) {
              return selected().get();
          }) : WorkFn{},
          max_parallel, std::move(executor), PrivateTag{}) {}

CallableProvider::CallableProvider(
    ProviderConfig config, ScopedAsyncFn fn,
    std::optional<std::uint32_t> max_parallel,
    std::shared_ptr<ThreadExecutor> executor)
    : CallableProvider(
          std::move(config),
          fn ? WorkFn([selected = std::move(fn)](Cancellation cancel) {
              return selected(std::move(cancel)).get();
          }) : WorkFn{},
          max_parallel, std::move(executor), PrivateTag{}) {}

CallableProvider::CallableProvider(
    ProviderConfig config, WorkFn work,
    std::optional<std::uint32_t> max_parallel,
    std::shared_ptr<ThreadExecutor> executor, PrivateTag)
    : Provider(std::move(config)), work_(std::move(work)),
      max_parallel_(max_parallel), executor_(std::move(executor)),
      queue_rejected_(std::make_shared<std::atomic<std::uint64_t>>(0)) {
    mutable_config().mode = ProviderMode::Pull;
    mutable_config().default_merge = "replace";
    if (!work_) {
        throw ProviderError("CREATED", "configure (empty callable)",
                            mutable_config().id);
    }
    if (max_parallel_.has_value() && *max_parallel_ == 0) {
        throw ProviderError("CREATED",
                            "configure (max_parallel must be positive)",
                            mutable_config().id);
    }
    if (mutable_config().overlap == OverlapPolicy::Parallel &&
        !max_parallel_.has_value()) {
        throw ProviderError(
            "CREATED", "configure (parallel overlap requires max_parallel)",
            mutable_config().id);
    }
    if (!executor_) {
        executor_ = default_provider_executor();
    }
}

PollResult CallableProvider::poll() {
    return work_(std::make_shared<std::atomic<bool>>(false));
}

nlohmann::json CallableProviderCounters::to_json() const {
    return {{"completed", completed},
            {"skipped", skipped},
            {"queued", queued},
            {"collapsed", collapsed},
            {"killed_overlap", killed_overlap},
            {"executor_rejected", executor_rejected},
            {"queue_rejected", queue_rejected},
            {"timed_out", timed_out},
            {"late_discarded", late_discarded},
            {"active", active}};
}

CallableProviderCounters CallableProvider::callable_counters() const {
    CallableProviderCounters counters = callable_counters_;
    counters.queue_rejected = queue_rejected_->load();
    return counters;
}

void CallableProvider::on_start() {
    queued_run_ = false;
    const std::int64_t delay = config().run_on_start
                                   ? 0
                                   : config().initial_delay_ms;
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

void CallableProvider::on_stop() {
    for (auto& [run_id, run] : runs_) {
        (void)run_id;
        run.cancel->store(true);
        if (run.timeout_timer != 0) {
            scheduler().cancel(run.timeout_timer);
        }
    }
    callable_counters_.late_discarded += runs_.size();
    runs_.clear();
    queued_run_ = false;
    callable_counters_.active = 0;
}

ProviderRefreshResult CallableProvider::request_refresh() {
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED &&
        state() != ProviderState::FAILED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.invalid_state",
            {{"provider", i18n::Argument::text("'" + id() + "'")},
             {"state", i18n::Argument::text(to_string(state()))}}));
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
        slot = 0;
    }
    return run_due();
}

ProviderRefreshResult CallableProvider::run_due() {
    poll_timer_slot() = 0;
    if (state() == ProviderState::FAILED) {
        note_probe_entered();
    }
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.not_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    arm_periodic_from_start();
    if (!runs_.empty()) {
        switch (config().overlap) {
        case OverlapPolicy::Skip:
            ++callable_counters_.skipped;
            return ProviderRefreshResult::skipped(l10n::translate(
                "data.provider.refresh.skipped_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Queue:
            if (queued_run_) {
                ++callable_counters_.collapsed;
            } else {
                queued_run_ = true;
                ++callable_counters_.queued;
            }
            return ProviderRefreshResult::accepted(l10n::translate(
                "data.provider.refresh.queued_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Parallel:
            if (runs_.size() >= *max_parallel_) {
                ++callable_counters_.skipped;
                return ProviderRefreshResult::skipped(l10n::translate(
                    "data.provider.refresh.skipped_parallel_cap",
                    {{"provider", i18n::Argument::text("'" + id() + "'")}}));
            }
            break;
        case OverlapPolicy::Kill:
            for (auto& [run_id, run] : runs_) {
                (void)run_id;
                if (!run.cancel->exchange(true)) {
                    ++callable_counters_.killed_overlap;
                }
                if (run.timeout_timer != 0) {
                    scheduler().cancel(run.timeout_timer);
                }
            }
            callable_counters_.late_discarded += runs_.size();
            runs_.clear();
            callable_counters_.active = 0;
            break;
        }
    }
    return start_run()
               ? ProviderRefreshResult::accepted(l10n::translate(
                     "data.provider.refresh.accepted",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}))
               : ProviderRefreshResult::failed(l10n::translate(
                     "data.provider.refresh.rejected_executor",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}));
}

bool CallableProvider::start_run() {
    const std::uint64_t run_id = next_run_id_++;
    auto cancel = std::make_shared<std::atomic<bool>>(false);
    runs_.emplace(run_id, RunState{cancel, 0});
    callable_counters_.active = static_cast<std::uint32_t>(runs_.size());
    note_poll_started();

    const std::int64_t started_ms = now_ms();
    WorkFn work = work_;
    const std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected =
        queue_rejected_;
    Queue* queue = ctx()->queue;
    std::weak_ptr<bool> alive = alive_token();
    const bool submitted = executor_->try_submit(
        [work = std::move(work), cancel, queue_rejected, queue,
         alive = std::move(alive), this, run_id, started_ms]() mutable {
            PollResult result;
            try {
                if (cancel->load()) {
                    result.no_sample = true;
                } else {
                    result = work(cancel);
                }
            } catch (const std::exception& error) {
                result = PollResult::failure(error.what());
            } catch (...) {
                result = PollResult::failure(
                    "callable worker failed: unknown exception");
            }
            const PostResult posted = queue->post(Message{
                [alive, this, run_id, started_ms,
                 result = std::move(result)]() mutable {
                    auto keep = alive.lock();
                    if (!keep || !*keep) {
                        return;
                    }
                    result.duration_ms = now_ms() - started_ms;
                    on_run_complete(run_id, std::move(result));
                },
                Lane::Provider, "", false, 0});
            if (posted == PostResult::Rejected) {
                ++*queue_rejected;
            }
        });
    if (!submitted) {
        ++callable_counters_.executor_rejected;
        runs_.erase(run_id);
        callable_counters_.active =
            static_cast<std::uint32_t>(runs_.size());
        deliver(PollResult::failure(
            "executor submission queue full (AVUI-RUN-040 bounded skip)"));
        schedule_after_run(false);
        return false;
    }
    std::weak_ptr<bool> timeout_alive = alive_token();
    runs_.at(run_id).timeout_timer = scheduler().call_later(
        config().timeout_ms,
        [this, timeout_alive = std::move(timeout_alive), run_id] {
            if (auto keep = timeout_alive.lock(); keep && *keep) {
                on_run_timeout(run_id);
            }
        }, lifecycle_scope());
    return true;
}

void CallableProvider::on_run_timeout(std::uint64_t run_id) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    found->second.cancel->store(true);
    found->second.timeout_timer = 0;
    runs_.erase(found);
    callable_counters_.active = static_cast<std::uint32_t>(runs_.size());
    ++callable_counters_.timed_out;
    ++callable_counters_.late_discarded;

    PollResult failure = PollResult::failure(
        "callable timed out after " + std::to_string(config().timeout_ms) +
        " ms");
    failure.metadata["timeout"] = true;
    deliver(std::move(failure));
    schedule_after_run(false);
}

void CallableProvider::on_run_complete(std::uint64_t run_id,
                                       PollResult result) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    if (found->second.timeout_timer != 0) {
        scheduler().cancel(found->second.timeout_timer);
    }
    const bool cancelled = found->second.cancel->load();
    runs_.erase(found);
    callable_counters_.active = static_cast<std::uint32_t>(runs_.size());
    if (state() == ProviderState::STOPPING ||
        state() == ProviderState::STOPPED) {
        ++callable_counters_.late_discarded;
        return;
    }
    if (cancelled) {
        ++callable_counters_.late_discarded;
        if (queued_run_ && runs_.empty()) {
            queued_run_ = false;
            (void)start_run();
        }
        return;
    }

    ++callable_counters_.completed;
    const bool ok = result.ok;
    deliver(std::move(result));
    schedule_after_run(ok);
}

void CallableProvider::arm_periodic_from_start() {
    if (!config().interval_from_start || !config().interval_ms.has_value()) {
        return;
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
    }
    std::weak_ptr<bool> alive = alive_token();
    slot = scheduler().call_later(
        jittered_interval_ms(), [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

void CallableProvider::schedule_after_run(bool ok) {
    const auto cancel_armed = [this] {
        Scheduler::TimerId& slot = poll_timer_slot();
        if (slot != 0) {
            scheduler().cancel(slot);
            slot = 0;
        }
    };
    if (queued_run_) {
        queued_run_ = false;
        cancel_armed();
        std::weak_ptr<bool> alive = alive_token();
        poll_timer_slot() = scheduler().call_later(
            0, [this, alive = std::move(alive)] {
                if (auto keep = alive.lock(); keep && *keep) {
                    (void)run_due();
                }
            }, lifecycle_scope());
        return;
    }
    if (!config().interval_ms.has_value() && state() != ProviderState::FAILED &&
        state() != ProviderState::DEGRADED) {
        return;
    }
    std::int64_t delay;
    if (state() == ProviderState::FAILED) {
        delay = config().retry.cap_ms;
        cancel_armed();
    } else if (!ok) {
        delay = backoff_delay_ms();
        cancel_armed();
    } else {
        if (config().interval_from_start) {
            return;
        }
        delay = jittered_interval_ms();
    }
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

// --- timer ---

TimerProvider::TimerProvider(ProviderConfig config)
    : Provider(std::move(config)) {
    mutable_config().mode = ProviderMode::Push; // Table 7.7
    mutable_config().default_merge = "replace";
    if (!mutable_config().interval_ms.has_value()) {
        throw ProviderError("CREATED", "configure (timer requires interval)",
                            mutable_config().id);
    }
}

void TimerProvider::on_start() {
    // Scheduler ticks from the monotonic clock (Table 7.7); the repeating
    // timer posts to the timer lane, so ticks land on the UI thread at
    // drain (AVUI-DAT-001/002). Missed-tick coalescing is the scheduler's
    // (AVUI-RUN-038).
    std::weak_ptr<bool> alive = alive_token();
    tick_timer_ = scheduler().call_every(
        *mutable_config().interval_ms,
        [this, alive] {
            auto keep = alive.lock();
            if (!keep || !*keep || state() != ProviderState::READY) {
                return;
            }
            PollResult r = PollResult::good(
                {{"tick", tick_count_}, {"timestamp_ms", now_ms()}});
            r.metadata["tick"] = tick_count_;
            ++tick_count_;
            deliver(std::move(r));
        },
        lifecycle_scope());
}

void TimerProvider::on_stop() {
    if (tick_timer_ != 0) {
        scheduler().cancel(tick_timer_);
        tick_timer_ = 0;
    }
}

// --- file ---

FileProvider::FileProvider(
    ProviderConfig config, FileSpec spec, std::size_t buffer_capacity,
    EvictionPolicy eviction,
    std::shared_ptr<secrets::SecretProvider> secrets,
    std::shared_ptr<ThreadExecutor> executor)
    : Provider(std::move(config)), spec_(std::move(spec)),
      secrets_(std::move(secrets)), buffer_capacity_(buffer_capacity),
      eviction_(eviction), executor_(std::move(executor)),
      queue_rejected_(std::make_shared<std::atomic<std::uint64_t>>(0)) {
    if (spec_.path.empty() || spec_.path.find('\0') != std::string::npos) {
        throw ProviderError("CREATED", "configure (empty file path)",
                            mutable_config().id);
    }
    if (spec_.max_bytes == 0) {
        throw ProviderError("CREATED", "configure (max_bytes must be positive)",
                            mutable_config().id);
    }
    if (spec_.max_bytes == 0 || spec_.max_bytes > 0x7FFF'FFFFu) {
        throw ProviderError("CREATED", "configure (max_bytes out of range)",
                            mutable_config().id);
    }
    if (spec_.encoding != "utf-8" && spec_.encoding != "utf8") {
        throw ProviderError("CREATED",
                            "configure (only UTF-8 file decoding is supported)",
                            mutable_config().id);
    }
    if (spec_.errors != "strict" && spec_.errors != "replace" &&
        spec_.errors != "ignore") {
        throw ProviderError(
            "CREATED", "configure (errors must be strict|replace|ignore)",
            mutable_config().id);
    }
    if (spec_.tab_width > kMaxParserTabWidth) {
        throw ProviderError("CREATED",
                            "configure (tab_width must be in range 0..255)",
                            mutable_config().id);
    }
    if (spec_.max_parse_bytes == 0 ||
        spec_.max_parse_bytes > kMaxParseBytes) {
        throw ProviderError(
            "CREATED", "configure (max_parse_bytes must be in range 1.." +
                           std::to_string(kMaxParseBytes) + ")",
            mutable_config().id);
    }
    (void)ParserPipeline(spec_.parser, spec_.encoding, spec_.errors,
                         spec_.tab_width, spec_.max_parse_bytes);
    if (spec_.max_parallel.has_value() && *spec_.max_parallel == 0) {
        throw ProviderError(
            "CREATED", "configure (max_parallel must be positive)",
            mutable_config().id);
    }
    if (spec_.mode == Mode::Tail &&
        mutable_config().overlap == OverlapPolicy::Parallel) {
        throw ProviderError(
            "CREATED",
            "configure (parallel overlap is not valid for ordered file tails)",
            mutable_config().id);
    }
    if (mutable_config().overlap == OverlapPolicy::Parallel &&
        !spec_.max_parallel.has_value()) {
        throw ProviderError(
            "CREATED", "configure (parallel overlap requires max_parallel)",
            mutable_config().id);
    }
    if (spec_.mode == FileMode::Read) {
        mutable_config().mode = ProviderMode::Pull;   // Table 7.7
        mutable_config().default_merge = "replace";
    } else {
        mutable_config().mode = ProviderMode::Push;   // follow mode
        mutable_config().default_merge = "append";
        if (mutable_config().coalesce == CoalesceMode::LatestValue) {
            mutable_config().coalesce = CoalesceMode::AppendConcat;
        }
        if (!mutable_config().interval_ms.has_value()) {
            // The tail sweep polls mtime/size (bounded, scheduler-driven).
            mutable_config().interval_ms = 1000;
        }
    }
    if (!executor_) {
        executor_ = default_provider_executor();
    }
    reset_acquisition();
}

FileProvider::FileProvider(
    ProviderConfig config, std::string path, Mode mode,
    std::uint64_t max_bytes,
    std::shared_ptr<secrets::SecretProvider> secrets)
    : FileProvider(std::move(config),
                   legacy_file_spec(std::move(path), mode, max_bytes),
                   RecordBuffer::kDefaultCapacity,
                   EvictionPolicy::DropOldest, std::move(secrets)) {}

void FileAcquisition::reset_tail_parser() {
    tail_pipeline_ = std::make_unique<ParserPipeline>(
        spec_.parser, spec_.encoding, spec_.errors, spec_.tab_width,
        spec_.max_parse_bytes);
    tail_counted_malformed_ = 0;
    tail_counted_skipped_ = 0;
    tail_counted_short_rows_ = 0;
}

void FileProvider::reset_acquisition() {
    acquisition_ = std::make_shared<FileAcquisition>(
        spec_, buffer_capacity_, eviction_, secrets_);
}

RecordBuffer FileProvider::buffer() const {
    std::lock_guard<std::mutex> lock(acquisition_->tail_mutex_);
    return acquisition_->buffer_;
}

void FileProvider::on_start() {
    if (acquisition_->cancelled.load()) {
        reset_acquisition();
    }
    queued_run_ = false;
    const std::int64_t delay =
        spec_.mode == Mode::Tail
            ? *config().interval_ms
            : (config().run_on_start ? 0 : config().initial_delay_ms);
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

void FileProvider::on_stop() {
    acquisition_->cancelled = true;
    for (auto& [run_id, run] : runs_) {
        (void)run_id;
        run.cancel->store(true);
        if (run.timeout_timer != 0) {
            scheduler().cancel(run.timeout_timer);
        }
    }
    file_counters_.late_discarded += runs_.size();
    runs_.clear();
    queued_run_ = false;
    file_counters_.active = 0;
}

FileProviderCounters FileProvider::file_counters() const {
    FileProviderCounters counters = file_counters_;
    counters.queue_rejected = queue_rejected_->load();
    return counters;
}

ProviderRefreshResult FileProvider::request_refresh() {
    if (!supports_manual_refresh()) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.not_manually_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED &&
        state() != ProviderState::FAILED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.invalid_state",
            {{"provider", i18n::Argument::text("'" + id() + "'")},
             {"state", i18n::Argument::text(to_string(state()))}}));
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
        slot = 0;
    }
    return run_due();
}

ProviderRefreshResult FileProvider::run_due() {
    poll_timer_slot() = 0;
    if (state() == ProviderState::FAILED) {
        note_probe_entered();
    }
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.not_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    arm_periodic_from_start();
    if (!runs_.empty()) {
        switch (config().overlap) {
        case OverlapPolicy::Skip:
            ++file_counters_.skipped;
            return ProviderRefreshResult::skipped(l10n::translate(
                "data.provider.refresh.skipped_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Queue:
            if (queued_run_) {
                ++file_counters_.collapsed;
            } else {
                queued_run_ = true;
                ++file_counters_.queued;
            }
            return ProviderRefreshResult::accepted(l10n::translate(
                "data.provider.refresh.queued_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Parallel:
            if (runs_.size() >= *spec_.max_parallel) {
                ++file_counters_.skipped;
                return ProviderRefreshResult::skipped(l10n::translate(
                    "data.provider.refresh.skipped_parallel_cap",
                    {{"provider", i18n::Argument::text("'" + id() + "'")}}));
            }
            break;
        case OverlapPolicy::Kill:
            for (auto& [run_id, run] : runs_) {
                (void)run_id;
                if (!run.cancel->exchange(true)) {
                    ++file_counters_.killed_overlap;
                }
            }
            if (spec_.mode == Mode::Tail) {
                queued_run_ = true;
                return ProviderRefreshResult::accepted(l10n::translate(
                    "data.provider.refresh.queued_tail_kill",
                    {{"provider", i18n::Argument::text("'" + id() + "'")}}));
            }
            break;
        }
    }
    return start_run()
               ? ProviderRefreshResult::accepted(l10n::translate(
                     "data.provider.refresh.accepted",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}))
               : ProviderRefreshResult::failed(l10n::translate(
                     "data.provider.refresh.rejected_executor",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}));
}

bool FileProvider::start_run() {
    const std::uint64_t run_id = next_run_id_++;
    auto cancel = std::make_shared<std::atomic<bool>>(false);
    runs_.emplace(run_id, RunState{cancel, 0});
    file_counters_.active = static_cast<std::uint32_t>(runs_.size());
    note_poll_started();

    const std::int64_t started_ms = now_ms();
    const std::shared_ptr<FileAcquisition> acquisition = acquisition_;
    const std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected =
        queue_rejected_;
    Queue* queue = ctx()->queue;
    std::weak_ptr<bool> alive = alive_token();
    const bool submitted = executor_->try_submit(
        [acquisition, cancel, queue_rejected, queue,
         alive = std::move(alive), this, run_id, started_ms]() mutable {
            PollResult result;
            try {
                result = acquisition->poll(cancel.get());
            } catch (const std::exception& error) {
                result = PollResult::failure(error.what());
            } catch (...) {
                result = PollResult::failure("file worker failed: internal");
            }
            const PostResult posted = queue->post(Message{
                [alive, this, run_id, started_ms,
                 result = std::move(result)]() mutable {
                    auto keep = alive.lock();
                    if (!keep || !*keep) {
                        return;
                    }
                    result.duration_ms = now_ms() - started_ms;
                    on_run_complete(run_id, std::move(result));
                },
                Lane::Provider, "", false, 0});
            if (posted == PostResult::Rejected) {
                ++*queue_rejected;
            }
        });
    if (!submitted) {
        ++file_counters_.executor_rejected;
        runs_.erase(run_id);
        file_counters_.active = static_cast<std::uint32_t>(runs_.size());
        PollResult failure = PollResult::failure(
            "executor submission queue full (AVUI-RUN-040 bounded skip)");
        deliver(std::move(failure));
        schedule_after_run(false);
        return false;
    }
    std::weak_ptr<bool> timeout_alive = alive_token();
    runs_.at(run_id).timeout_timer = scheduler().call_later(
        config().timeout_ms,
        [this, timeout_alive = std::move(timeout_alive), run_id] {
            if (auto keep = timeout_alive.lock(); keep && *keep) {
                on_run_timeout(run_id);
            }
        }, lifecycle_scope());
    return true;
}

void FileProvider::on_run_timeout(std::uint64_t run_id) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    const bool already_cancelled = found->second.cancel->exchange(true);
    found->second.timeout_timer = 0;
    runs_.erase(found);
    file_counters_.active = static_cast<std::uint32_t>(runs_.size());
    ++file_counters_.late_discarded;

    if (already_cancelled) {
        if (queued_run_ && runs_.empty()) {
            queued_run_ = false;
            (void)start_run();
        }
        return;
    }

    ++file_counters_.timed_out;
    PollResult failure = PollResult::failure(
        "file operation timed out after " +
        std::to_string(config().timeout_ms) + " ms");
    failure.metadata["timeout"] = true;
    deliver(std::move(failure));
    schedule_after_run(false);
}

void FileProvider::on_run_complete(std::uint64_t run_id, PollResult result) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    if (found->second.timeout_timer != 0) {
        scheduler().cancel(found->second.timeout_timer);
    }
    const bool cancelled = found->second.cancel->load();
    runs_.erase(found);
    file_counters_.active = static_cast<std::uint32_t>(runs_.size());
    if (state() == ProviderState::STOPPING ||
        state() == ProviderState::STOPPED) {
        ++file_counters_.late_discarded;
        return;
    }
    if (cancelled) {
        ++file_counters_.late_discarded;
        if (queued_run_ && runs_.empty()) {
            queued_run_ = false;
            (void)start_run();
        }
        return;
    }

    ++file_counters_.sweeps;
    file_counters_.bytes_read +=
        result.metadata.value("bytes", std::uint64_t{0});
    file_counters_.records +=
        result.metadata.value("records", std::uint64_t{0});
    if (result.metadata.value("rotated", false)) {
        ++file_counters_.rotations;
    }
    if (result.metadata.value("truncated", false)) {
        ++file_counters_.truncated_sweeps;
    }
    if (!result.no_sample && result.value.is_array()) {
        ++file_counters_.batches;
    }
    const bool ok = result.ok;
    deliver(std::move(result));
    schedule_after_run(ok);
}

void FileProvider::arm_periodic_from_start() {
    if (!config().interval_from_start || !config().interval_ms.has_value()) {
        return;
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
    }
    std::weak_ptr<bool> alive = alive_token();
    slot = scheduler().call_later(
        jittered_interval_ms(), [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

void FileProvider::schedule_after_run(bool ok) {
    const auto cancel_armed = [this] {
        Scheduler::TimerId& slot = poll_timer_slot();
        if (slot != 0) {
            scheduler().cancel(slot);
            slot = 0;
        }
    };
    if (queued_run_) {
        queued_run_ = false;
        cancel_armed();
        std::weak_ptr<bool> alive = alive_token();
        poll_timer_slot() = scheduler().call_later(
            0, [this, alive = std::move(alive)] {
                if (auto keep = alive.lock(); keep && *keep) {
                    (void)run_due();
                }
            }, lifecycle_scope());
        return;
    }
    if (!config().interval_ms.has_value() && state() != ProviderState::FAILED &&
        state() != ProviderState::DEGRADED) {
        return;
    }
    std::int64_t delay;
    if (state() == ProviderState::FAILED) {
        delay = config().retry.cap_ms;
        cancel_armed();
    } else if (!ok) {
        delay = backoff_delay_ms();
        cancel_armed();
    } else {
        if (config().interval_from_start) {
            return;
        }
        delay = jittered_interval_ms();
    }
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

PollResult FileProvider::poll() {
    return acquisition_->poll();
}

PollResult FileAcquisition::poll(const std::atomic<bool>* run_cancel) {
    std::unique_lock<std::mutex> tail_lock(tail_mutex_, std::defer_lock);
    if (spec_.mode == FileMode::Tail) {
        tail_lock.lock();
    }
    if (is_cancelled(run_cancel)) {
        PollResult cancelled_result;
        cancelled_result.no_sample = true;
        return cancelled_result;
    }
    secrets::SecretResolver resolver(secrets_);
    secrets::SecretResolutionError resolution_error;
    std::string resolved_path;
    if (!resolver.resolve_text(spec_.path, resolved_path, resolution_error)) {
        PollResult result = PollResult::failure(
            secrets::resolution_error_message(resolution_error));
        result.metadata["secret_error"] =
            secrets::to_string(resolution_error.kind);
        result.metadata["path"] = spec_.path;
        return result;
    }
    if (is_cancelled(run_cancel)) {
        PollResult cancelled_result;
        cancelled_result.no_sample = true;
        return cancelled_result;
    }
    const Redactor redactor = operation_redactor(resolver.resolved_values());
    struct stat st {};
    if (::stat(resolved_path.c_str(), &st) != 0) {
        return file_open_failure(spec_.path, errno);
    }
    if (st.st_size < 0) {
        return file_open_failure(spec_.path, EIO);
    }
    const auto size = static_cast<std::uint64_t>(st.st_size);

    if (spec_.mode == FileMode::Read) {
        // Whole-file read with a size bound (Table 7.7); exceeding the
        // bound is a truncation error, not unbounded memory (DS:DATA-011).
        if (size > spec_.max_bytes) {
            PollResult r =
                PollResult::failure("file '" + spec_.path + "' size " +
                                    std::to_string(size) +
                                    " exceeds max_bytes " +
                                    std::to_string(spec_.max_bytes));
            r.metadata["truncated"] = true;
            r.metadata["bytes"] = size;
            r.metadata["path"] = spec_.path;
            return r;
        }
        std::ifstream in(resolved_path, std::ios::binary);
        if (!in.good()) {
            return file_open_failure(spec_.path, errno);
        }
        std::string content;
        content.reserve(static_cast<std::size_t>(size));
        char chunk[64 * 1024];
        while (in.good()) {
            if (is_cancelled(run_cancel)) {
                PollResult cancelled_result;
                cancelled_result.no_sample = true;
                return cancelled_result;
            }
            const std::uint64_t room = spec_.max_bytes - content.size();
            const std::size_t request = static_cast<std::size_t>(
                std::min<std::uint64_t>(sizeof(chunk), room + 1));
            in.read(chunk, static_cast<std::streamsize>(request));
            content.append(chunk, static_cast<std::size_t>(in.gcount()));
            if (content.size() > spec_.max_bytes) {
                PollResult r = PollResult::failure(
                    "file '" + spec_.path + "' exceeds max_bytes " +
                    std::to_string(spec_.max_bytes));
                r.metadata["truncated"] = true;
                r.metadata["bytes"] = content.size();
                r.metadata["path"] = spec_.path;
                return r;
            }
        }
        if (is_cancelled(run_cancel)) {
            PollResult cancelled_result;
            cancelled_result.no_sample = true;
            return cancelled_result;
        }
        ParserPipeline pipeline(spec_.parser, spec_.encoding, spec_.errors,
                                spec_.tab_width, spec_.max_parse_bytes);
        pipeline.feed_bytes(redactor.redact_explicit_values(content));
        ParseOutcome parsed = pipeline.finish();
        redact_records(parsed.records, redactor);
        const std::size_t record_count = parsed.records.size();
        PollResult r;
        r.ok = !parsed.run_error;
        r.value = parsed.run_error ? nlohmann::json(nullptr)
                                   : nlohmann::json(std::move(parsed.records));
        r.error = parsed.run_error ? redactor.redact_text(parsed.error) : "";
        r.malformed = parsed.malformed;
        r.metadata["path"] = spec_.path;
        r.metadata["bytes"] = content.size();
        r.metadata["records"] = record_count;
        if (parsed.skipped > 0) {
            r.metadata["skipped"] = parsed.skipped;
        }
        if (parsed.short_rows > 0) {
            r.metadata["short_rows"] = parsed.short_rows;
        }
        return r;
    }

    // Tail sweep: read appended bytes from the remembered offset. A killed
    // run checks its private token before mutating the shared ordered cursor,
    // so its queued successor resumes from the last committed offset.
    if (is_cancelled(run_cancel)) {
        PollResult cancelled_result;
        cancelled_result.no_sample = true;
        return cancelled_result;
    }
    bool rotated = false;
    const FileIdentity identity = file_identity(resolved_path);
    if (tail_identity_known_ &&
        (tail_device_ != identity.high || tail_inode_ != identity.low)) {
        tail_offset_ = 0;
        rotated = true;
    }
    tail_device_ = identity.high;
    tail_inode_ = identity.low;
    tail_identity_known_ = true;
    if (size < tail_offset_) {
        // Truncate/replace detection via size shrink (mtime/size polling,
        // Table 7.7); the rotation policy resets to the start.
        tail_offset_ = 0;
        rotated = true;
    }
    std::vector<nlohmann::json> records;
    std::uint64_t malformed = 0;
    std::uint64_t skipped = 0;
    std::uint64_t short_rows = 0;
    std::string parse_error;

    const auto collect_incremental = [&] {
        RecordParser& parser = tail_pipeline_->parser();
        std::vector<nlohmann::json> ready = tail_pipeline_->take_records();
        const std::uint64_t malformed_delta =
            parser.malformed() - tail_counted_malformed_;
        const std::uint64_t skipped_delta =
            parser.skipped() - tail_counted_skipped_;
        const std::uint64_t short_rows_delta =
            parser.short_rows() - tail_counted_short_rows_;
        const bool progressed = !ready.empty() || malformed_delta > 0 ||
                                skipped_delta > 0 || short_rows_delta > 0;
        records.insert(records.end(),
                       std::make_move_iterator(ready.begin()),
                       std::make_move_iterator(ready.end()));
        malformed += malformed_delta;
        skipped += skipped_delta;
        short_rows += short_rows_delta;
        tail_counted_malformed_ = parser.malformed();
        tail_counted_skipped_ = parser.skipped();
        tail_counted_short_rows_ = parser.short_rows();
        return progressed;
    };

    if (rotated) {
        ParseOutcome finished = tail_pipeline_->finish();
        records.insert(records.end(),
                       std::make_move_iterator(finished.records.begin()),
                       std::make_move_iterator(finished.records.end()));
        malformed += finished.malformed - tail_counted_malformed_;
        skipped += finished.skipped - tail_counted_skipped_;
        short_rows += finished.short_rows - tail_counted_short_rows_;
        if (finished.run_error) {
            parse_error = redactor.redact_text(finished.error);
        }
        reset_tail_parser();
    }

    if (!parse_error.empty()) {
        redact_records(records, redactor);
        PollResult failure = PollResult::failure(parse_error);
        failure.value = retain_tail_records(buffer_, std::move(records));
        failure.replace = false;
        failure.malformed = malformed;
        failure.metadata["path"] = spec_.path;
        failure.metadata["offset_before"] = 0;
        failure.metadata["bytes"] = 0;
        failure.metadata["rotated"] = true;
        return failure;
    }

    if (size == tail_offset_) {
        if (records.empty() && malformed == 0 && skipped == 0 &&
            short_rows == 0) {
            PollResult quiet;
            quiet.no_sample = true;
            return quiet;
        }
        redact_records(records, redactor);
        PollResult completed = PollResult::good(
            retain_tail_records(buffer_, std::move(records)), false);
        completed.malformed = malformed;
        completed.metadata["path"] = spec_.path;
        completed.metadata["offset_before"] = 0;
        completed.metadata["bytes"] = 0;
        completed.metadata["rotated"] = rotated;
        completed.metadata["records"] = completed.value.size();
        if (skipped > 0) {
            completed.metadata["skipped"] = skipped;
        }
        if (short_rows > 0) {
            completed.metadata["short_rows"] = short_rows;
        }
        return completed;
    }
    const std::uint64_t wanted = size - tail_offset_;
    const std::uint64_t grant =
        wanted > spec_.max_bytes ? spec_.max_bytes : wanted; // bounded reads
    std::ifstream in(resolved_path, std::ios::binary);
    if (!in.good()) {
        return file_open_failure(spec_.path, errno);
    }
    in.seekg(static_cast<std::streamoff>(tail_offset_));
    std::string content(static_cast<std::size_t>(grant), '\0');
    in.read(content.data(), static_cast<std::streamsize>(grant));
    content.resize(static_cast<std::size_t>(in.gcount()));
    if (is_cancelled(run_cancel)) {
        PollResult cancelled_result;
        cancelled_result.no_sample = true;
        return cancelled_result;
    }
    const std::uint64_t offset_before = tail_offset_;
    tail_offset_ += content.size();
    const std::size_t read_bytes = content.size();
    tail_pipeline_->feed_bytes(redactor.redact_explicit_values(content));
    const bool progressed = collect_incremental();
    if (tail_pipeline_->parser().has_run_error()) {
        parse_error = redactor.redact_text(tail_pipeline_->parser().error());
        reset_tail_parser();
    } else if (progressed) {
        (void)tail_pipeline_->checkpoint_stream_progress();
    }
    redact_records(records, redactor);
    std::vector<nlohmann::json> retained =
        retain_tail_records(buffer_, std::move(records));
    PollResult r;
    r.ok = parse_error.empty();
    r.error = std::move(parse_error);
    r.value = std::move(retained);
    r.replace = false;
    r.no_sample = r.ok && r.value.empty() && malformed == 0 && skipped == 0 &&
                  short_rows == 0;
    r.malformed = malformed;
    r.metadata["path"] = spec_.path;
    r.metadata["offset_before"] = offset_before;
    r.metadata["bytes"] = read_bytes;
    r.metadata["rotated"] = rotated;
    r.metadata["truncated"] = wanted > grant;
    r.metadata["records"] = r.value.size();
    r.metadata["buffer_dropped"] = buffer_.dropped();
    r.metadata["buffer_ingested"] = buffer_.ingested();
    if (skipped > 0) {
        r.metadata["skipped"] = skipped;
    }
    if (short_rows > 0) {
        r.metadata["short_rows"] = short_rows;
    }
    return r;
}

// --- test (the conformance instrument, AVUI-DAT-011) ---

TestProvider::TestProvider(ProviderConfig config, std::vector<TestStep> steps,
                           bool repeat)
    : Provider(std::move(config)), steps_(std::move(steps)), repeat_(repeat) {
    if (steps_.empty()) {
        throw ProviderError("CREATED", "configure (empty test script)",
                            mutable_config().id);
    }
    if (steps_.size() > kMaxTestSteps) {
        throw ProviderError("CREATED",
                            "configure (test script exceeds 65536 steps)",
                            mutable_config().id);
    }
    for (const TestStep& step : steps_) {
        if (step.delay_ms < 0) {
            throw ProviderError("CREATED",
                                "configure (negative test step delay)",
                                mutable_config().id);
        }
        if (static_cast<std::uint8_t>(step.kind) >
            static_cast<std::uint8_t>(TestStep::Kind::Wait)) {
            throw ProviderError("CREATED",
                                "configure (invalid test step kind)",
                                mutable_config().id);
        }
        if (step.count > kMaxTestCount) {
            throw ProviderError("CREATED",
                                "configure (test step count exceeds 65536)",
                                mutable_config().id);
        }
    }
    // Scripted append streams must declare it (Table 7.9 coalesce rule).
    if (mutable_config().default_merge == "append") {
        mutable_config().coalesce = CoalesceMode::None;
    }
}

void TestProvider::on_start() {
    schedule_step(0, 0);
}

void TestProvider::on_stop() {
    if (step_timer_ != 0) {
        scheduler().cancel(step_timer_);
        step_timer_ = 0;
    }
}

void TestProvider::schedule_step(std::size_t index, std::int64_t extra_ms) {
    const std::int64_t delay = steps_[index].delay_ms + extra_ms;
    std::weak_ptr<bool> alive = alive_token();
    step_timer_ = scheduler().call_later(
        delay,
        [this, alive, index] {
            if (auto keep = alive.lock(); keep && *keep) {
                execute_step(index);
            }
        },
        lifecycle_scope());
}

void TestProvider::execute_step(std::size_t index) {
    step_timer_ = 0;
    if (state() == ProviderState::STOPPING ||
        state() == ProviderState::STOPPED) {
        return;
    }
    const TestStep& step = steps_[index];
    const bool replace = mutable_config().default_merge != "append";
    switch (step.kind) {
    case TestStep::Kind::EmitValue:
        deliver(PollResult::good(step.value, replace));
        break;
    case TestStep::Kind::EmitDegraded: {
        // Malformed/partial records (Table 7.12 `_error` analogue): the
        // sample delivers with quality degraded and the malformed count in
        // metadata, never killing the provider (AVUI-DAT-022 analogue).
        PollResult r = PollResult::good(step.value, replace);
        r.degraded = true;
        r.malformed = step.malformed == 0 ? 1 : step.malformed;
        r.error = step.error;
        deliver(std::move(r));
        break;
    }
    case TestStep::Kind::EmitError: {
        // Non-OK exit simulation (§7.3.2 error record shape).
        PollResult r = PollResult::failure(
            step.error.empty() ? "non-OK exit" : step.error);
        r.exit_code = step.exit_code;
        deliver(std::move(r));
        break;
    }
    case TestStep::Kind::SpawnFailure: {
        PollResult r = PollResult::failure(
            step.error.empty() ? "spawn failure" : step.error);
        r.metadata["spawn_failed"] = true;
        deliver(std::move(r));
        break;
    }
    case TestStep::Kind::Timeout: {
        PollResult r = PollResult::failure(step.error.empty()
                                               ? "timeout expired"
                                               : step.error);
        r.metadata["timeout"] = true;
        deliver(std::move(r));
        break;
    }
    case TestStep::Kind::MidStreamKill: {
        // Partial records already delivered, then the stream dies: the
        // cancelled/killed run reports an error after a partial sample.
        PollResult partial = PollResult::good(step.value, replace);
        partial.metadata["partial"] = true;
        deliver(std::move(partial));
        PollResult killed = PollResult::failure(
            step.error.empty() ? "mid-stream kill" : step.error);
        killed.metadata["killed"] = true;
        deliver(std::move(killed));
        break;
    }
    case TestStep::Kind::Overflow: {
        // Output-limit overflow (DS:DATA-011): truncation error, counted.
        PollResult r = PollResult::failure(
            step.error.empty() ? "output limit exceeded" : step.error);
        r.metadata["truncated"] = true;
        deliver(std::move(r));
        break;
    }
    case TestStep::Kind::Flood: {
        // Sustained overload for the §7.5.2 backpressure assertions.
        const std::uint64_t n = step.count == 0 ? 1 : step.count;
        for (std::uint64_t i = 0; i < n; ++i) {
            nlohmann::json v = step.value.is_null()
                                   ? nlohmann::json({{"flood", i}})
                                   : step.value;
            deliver(PollResult::good(std::move(v), replace));
        }
        break;
    }
    case TestStep::Kind::SequenceGap:
        // Skipped envelope sequences (§7.5.3 gap detection consumes them).
        inject_sequence_gap(step.count == 0 ? 1 : step.count);
        break;
    case TestStep::Kind::Wait:
        break;
    }
    const std::size_t next = index + 1;
    if (next < steps_.size()) {
        schedule_step(next, 0);
    } else if (repeat_) {
        schedule_step(0, 0);
    }
}

// --- channel ---

nlohmann::json ChannelProviderCounters::to_json() const {
    return {{"received", received},
            {"source_dropped", source_dropped},
            {"queue_rejected", queue_rejected},
            {"flush_recovered", flush_recovered}};
}

ChannelProvider::ChannelProvider(ProviderConfig config,
                                 events::ChannelHub& hub,
                                 std::string selector_text,
                                 const tags::TypeRegistry* types)
    : Provider(std::move(config)), hub_(&hub),
      selector_text_(std::move(selector_text)), types_(types) {
    mutable_config().mode = ProviderMode::Push; // Table 7.7
    mutable_config().default_merge = "append";
    mutable_config().coalesce = CoalesceMode::None; // append streams never coalesce
}

RecordBuffer ChannelProvider::buffer() const {
    std::lock_guard<std::mutex> lock(channel_mutex_);
    return buffer_;
}

ChannelProviderCounters ChannelProvider::channel_counters() const {
    std::lock_guard<std::mutex> lock(channel_mutex_);
    return channel_counters_;
}

void ChannelProvider::on_start() {
    std::uint64_t generation = 0;
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        generation = ++generation_;
        buffer_.clear();
        flush_posted_ = false;
        accounted_drops_ = buffer_.dropped();
        channel_queue_ = ctx()->queue;
    }
    // The subscription is lifecycle-scoped to the provider scope
    // (AVUI-EVT-013): it cancels when the scope tears down.
    std::weak_ptr<bool> alive = alive_token();
    auto result = hub_->subscribe(
        *ctx()->scope, selector_text_, types_,
        [this, alive, generation](const Event& event,
                                  const tags::TaggableNode*) {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            accept_event(generation, event);
        });
    if (!result.ok()) {
        {
            std::lock_guard<std::mutex> lock(channel_mutex_);
            ++generation_;
            channel_queue_ = nullptr;
        }
        std::string why;
        for (const auto& d : result.diagnostics) {
            if (!why.empty()) {
                why += "; ";
            }
            why += d.message;
        }
        start_failed("channel selector rejected: " + why);
        return;
    }
    std::weak_ptr<bool> watchdog_alive = alive_token();
    flush_watchdog_ = scheduler().call_every(
        kChannelFlushRecoveryMs,
        [this, watchdog_alive = std::move(watchdog_alive), generation] {
            auto keep = watchdog_alive.lock();
            if (keep && *keep) {
                recover_flush(generation);
            }
        }, lifecycle_scope());
}

void ChannelProvider::on_stop() {
    if (flush_watchdog_ != 0) {
        scheduler().cancel(flush_watchdog_);
        flush_watchdog_ = 0;
    }
    std::lock_guard<std::mutex> lock(channel_mutex_);
    ++generation_;
    buffer_.clear();
    flush_posted_ = false;
    channel_queue_ = nullptr;
}

void ChannelProvider::accept_event(std::uint64_t generation,
                                   const Event& event) {
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        if (generation != generation_ || channel_queue_ == nullptr) {
            return;
        }
        buffer_.ingest({{"type", event.type},
                        {"payload", event.payload},
                        {"seq", event.seq},
                        {"ts_ms", event.ts_ms},
                        {"source", event.source}});
        ++channel_counters_.received;
        channel_counters_.source_dropped = buffer_.dropped();
    }
    post_flush(generation);
}

void ChannelProvider::post_flush(std::uint64_t generation) {
    Queue* queue = nullptr;
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        if (generation != generation_ || channel_queue_ == nullptr ||
            flush_posted_ || buffer_.empty()) {
            return;
        }
        flush_posted_ = true;
        queue = channel_queue_;
    }
    std::weak_ptr<bool> alive = alive_token();
    Message message;
    message.lane = Lane::Provider;
    message.coalesce_key =
        "channel-flush:" + id() + ":" + std::to_string(generation);
    message.replace_on_coalesce = true;
    message.fn = [this, alive, generation] {
        auto keep = alive.lock();
        if (keep && *keep) {
            drain_records(generation);
        }
    };
    if (queue->post(std::move(message)) == PostResult::Rejected) {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        if (generation == generation_) {
            flush_posted_ = false;
            ++channel_counters_.queue_rejected;
        }
    }
}

void ChannelProvider::drain_records(std::uint64_t generation,
                                    bool recovered) {
    std::vector<nlohmann::json> records;
    std::uint64_t dropped = 0;
    bool has_more = false;
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        if (generation != generation_) {
            return;
        }
        const std::size_t take =
            std::min(kChannelDrainRecords, buffer_.size());
        records.reserve(take);
        for (std::size_t index = 0; index < take; ++index) {
            records.push_back(buffer_.at(index).record);
        }
        buffer_.consume_oldest(take);
        flush_posted_ = false;
        dropped = buffer_.dropped() - accounted_drops_;
        accounted_drops_ = buffer_.dropped();
        has_more = !buffer_.empty();
        if (recovered && !records.empty()) {
            ++channel_counters_.flush_recovered;
        }
    }
    for (std::uint64_t index = 0; index < dropped; ++index) {
        note_dropped_post();
    }
    for (nlohmann::json& record : records) {
        PollResult result = PollResult::good(record, /*replace=*/false);
        result.metadata["channel_seq"] = record.at("seq");
        deliver(std::move(result));
    }
    if (has_more) {
        post_flush(generation);
    }
}

void ChannelProvider::recover_flush(std::uint64_t generation) {
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        if (generation != generation_ || buffer_.empty()) {
            return;
        }
    }
    drain_records(generation, true);
}

// --- combined ---

CombinedProvider::CombinedProvider(ProviderConfig config,
                                   ProviderManager& manager,
                                   std::vector<std::string> member_ids,
                                   SyncPolicy policy, ProviderMode mode)
    : Provider(std::move(config)), manager_(&manager),
      member_ids_(std::move(member_ids)), policy_(policy) {
    mutable_config().mode = mode;
    if (member_ids_.size() < 2) {
        throw ProviderError("CREATED",
                            "configure (combined requires >= 2 members)",
                            mutable_config().id);
    }
    latest_.resize(member_ids_.size());
}

PollResult CombinedProvider::poll() {
    if (policy_ == SyncPolicy::LatestAll) {
        for (const auto& value : latest_) {
            if (!value.has_value()) {
                PollResult result;
                result.no_sample = true;
                return result;
            }
        }
    }
    nlohmann::json value = nlohmann::json::object();
    for (std::size_t index = 0; index < member_ids_.size(); ++index) {
        value[member_ids_[index]] = latest_[index].has_value()
                                        ? *latest_[index]
                                        : nlohmann::json(nullptr);
    }
    return PollResult::good(
        std::move(value), mutable_config().default_merge != "append");
}

void CombinedProvider::on_start() {
    // Derives from member providers through the manager's ordinary fan-out
    // (AVUI-DAT-004): the members' single acquisitions feed this provider
    // alongside every other consumer.
    for (std::size_t i = 0; i < member_ids_.size(); ++i) {
        std::weak_ptr<bool> alive = alive_token();
        subscriptions_.push_back(manager_->subscribe(
            member_ids_[i], [this, alive, i](const Sample& sample) {
                auto keep = alive.lock();
                if (keep && *keep) {
                    on_member_sample(i, sample);
                }
            }));
    }
}

void CombinedProvider::on_stop() {
    for (const auto sub : subscriptions_) {
        manager_->unsubscribe(sub);
    }
    subscriptions_.clear();
}

void CombinedProvider::on_member_sample(std::size_t member_index,
                                        const Sample& sample) {
    if (state() != ProviderState::READY &&
        state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED) {
        return; // no production outside the operational states
    }
    latest_[member_index] = sample.value;
    ++produced_count_;
    if (mutable_config().mode == ProviderMode::Pull) {
        return;
    }
    if (policy_ == SyncPolicy::LatestAll) {
        // latest-all: emit only once every member has produced.
        for (const auto& v : latest_) {
            if (!v.has_value()) {
                return;
            }
        }
    }
    PollResult r = poll();
    r.metadata["trigger"] = member_ids_[member_index];
    deliver(std::move(r));
}

} // namespace avui::data
