// Core provider types implementation — Table 7.7 core-1.0 set
// (AVUI-DAT-010/011). All types share the base-class lifecycle, envelope,
// and queue path (AVUI-DAT-011).
#include <avui/data/providers.hpp>

#include <cerrno>
#include <cstring>
#include <fstream>
#include <sstream>
#include <sys/stat.h>
#include <utility>

#include <avui/data/redaction.hpp>
#include <avui/text/utf8.hpp>

namespace avui::data {

namespace {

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

} // namespace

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

CallableProvider::CallableProvider(ProviderConfig config, Fn fn)
    : Provider(std::move(config)), fn_(std::move(fn)) {
    mutable_config().mode = ProviderMode::Pull;
    mutable_config().default_merge = "replace";
    if (!fn_) {
        throw ProviderError("CREATED", "configure (empty callable)",
                            mutable_config().id);
    }
}

PollResult CallableProvider::poll() {
    return fn_(); // exceptions are contained by the base (AVUI-DAT-005)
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
    tick_timer_ = scheduler().call_every(*mutable_config().interval_ms, [this, alive] {
        auto keep = alive.lock();
        if (!keep || !*keep || state() != ProviderState::READY) {
            return;
        }
        PollResult r = PollResult::good(
            {{"tick", tick_count_}, {"timestamp_ms", now_ms()}});
        r.metadata["tick"] = tick_count_;
        ++tick_count_;
        deliver(std::move(r));
    });
}

void TimerProvider::on_stop() {
    if (tick_timer_ != 0) {
        scheduler().cancel(tick_timer_);
        tick_timer_ = 0;
    }
}

// --- file ---

FileProvider::FileProvider(ProviderConfig config, std::string path, Mode mode,
                           std::uint64_t max_bytes,
                           std::shared_ptr<secrets::SecretProvider> secrets)
    : Provider(std::move(config)), path_(std::move(path)), file_mode_(mode),
      max_bytes_(max_bytes), secrets_(std::move(secrets)) {
    if (path_.empty()) {
        throw ProviderError("CREATED", "configure (empty file path)",
                            mutable_config().id);
    }
    if (file_mode_ == Mode::Read) {
        mutable_config().mode = ProviderMode::Pull;   // Table 7.7
        mutable_config().default_merge = "replace";
    } else {
        mutable_config().mode = ProviderMode::Push;   // follow mode
        mutable_config().default_merge = "append";
        mutable_config().coalesce = CoalesceMode::None; // append streams never coalesce
        if (!mutable_config().interval_ms.has_value()) {
            // The tail sweep polls mtime/size (bounded, scheduler-driven).
            mutable_config().interval_ms = 1000;
        }
    }
}

void FileProvider::on_start() {
    if (file_mode_ == Mode::Tail) {
        // Tail mode's periodic sweep IS its subscription and its
        // self-healing probe: it keeps polling mtime/size through DEGRADED
        // and FAILED, so a recreated file recovers without a restart
        // (AVUI-DAT-008 analogue for push providers).
        mark_ready();
        const std::int64_t period = *mutable_config().interval_ms;
        std::weak_ptr<bool> alive = alive_token();
        tail_timer_ = scheduler().call_every(period, [this, alive] {
            auto keep = alive.lock();
            if (!keep || !*keep || state() == ProviderState::STOPPING ||
                state() == ProviderState::STOPPED) {
                return;
            }
            deliver(poll());
        });
    }
}

void FileProvider::on_stop() {
    if (file_mode_ == Mode::Tail && tail_timer_ != 0) {
        scheduler().cancel(tail_timer_);
        tail_timer_ = 0;
    }
}

PollResult FileProvider::poll() {
    secrets::SecretResolver resolver(secrets_);
    secrets::SecretResolutionError resolution_error;
    std::string resolved_path;
    if (!resolver.resolve_text(path_, resolved_path, resolution_error)) {
        PollResult result = PollResult::failure(
            secrets::resolution_error_message(resolution_error));
        result.metadata["secret_error"] =
            secrets::to_string(resolution_error.kind);
        result.metadata["path"] = path_;
        return result;
    }
    const Redactor redactor = operation_redactor(resolver.resolved_values());
    struct stat st {};
    if (::stat(resolved_path.c_str(), &st) != 0) {
        return file_open_failure(path_, errno);
    }
    const auto size = static_cast<std::uint64_t>(st.st_size);

    if (file_mode_ == Mode::Read) {
        // Whole-file read with a size bound (Table 7.7); exceeding the
        // bound is a truncation error, not unbounded memory (DS:DATA-011).
        if (size > max_bytes_) {
            PollResult r =
                PollResult::failure("file '" + path_ + "' size " +
                                    std::to_string(size) +
                                    " exceeds max_bytes " +
                                    std::to_string(max_bytes_));
            r.metadata["truncated"] = true;
            r.metadata["bytes"] = size;
            return r;
        }
        std::ifstream in(resolved_path, std::ios::binary);
        if (!in.good()) {
            return file_open_failure(path_, errno);
        }
        std::ostringstream buf;
        buf << in.rdbuf();
        std::string content = buf.str();
        // Decode errors follow the strict default errors policy of §7.4.1
        // step 1 (the full sanitization/parse pipeline is M3c).
        if (!text::is_valid_utf8(content)) {
            return PollResult::failure("file '" + path_ +
                                       "' is not valid UTF-8");
        }
        content = redactor.redact_explicit_values(content);
        PollResult r = PollResult::good(std::move(content));
        r.metadata["path"] = path_;
        r.metadata["bytes"] = size;
        return r;
    }

    // Tail sweep: read appended bytes from the remembered offset.
    bool rotated = false;
    const std::uint64_t device = static_cast<std::uint64_t>(st.st_dev);
    const std::uint64_t inode = static_cast<std::uint64_t>(st.st_ino);
    if (tail_identity_known_ &&
        (tail_device_ != device || tail_inode_ != inode)) {
        tail_offset_ = 0;
        rotated = true;
    }
    tail_device_ = device;
    tail_inode_ = inode;
    tail_identity_known_ = true;
    if (size < tail_offset_) {
        // Truncate/replace detection via size shrink (mtime/size polling,
        // Table 7.7); the rotation policy resets to the start.
        tail_offset_ = 0;
        rotated = true;
    }
    if (size == tail_offset_) {
        // No appended bytes: successful contact, nothing to emit.
        PollResult r;
        r.no_sample = true;
        return r;
    }
    const std::uint64_t wanted = size - tail_offset_;
    const std::uint64_t grant =
        wanted > max_bytes_ ? max_bytes_ : wanted; // bounded reads
    std::ifstream in(resolved_path, std::ios::binary);
    if (!in.good()) {
        return file_open_failure(path_, errno);
    }
    in.seekg(static_cast<std::streamoff>(tail_offset_));
    std::string content(static_cast<std::size_t>(grant), '\0');
    in.read(content.data(), static_cast<std::streamsize>(grant));
    content.resize(static_cast<std::size_t>(in.gcount()));
    const std::uint64_t offset_before = tail_offset_;
    tail_offset_ += content.size();
    const std::size_t read_bytes = content.size();
    if (!text::is_valid_utf8(content)) {
        return PollResult::failure("appended bytes of '" + path_ +
                                   "' are not valid UTF-8");
    }
    content = redactor.redact_explicit_values(content);
    PollResult r = PollResult::good(std::move(content), /*replace=*/false);
    r.metadata["path"] = path_;
    r.metadata["offset_before"] = offset_before;
    r.metadata["bytes"] = read_bytes;
    r.metadata["rotated"] = rotated;
    r.metadata["truncated"] = wanted > grant;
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
    step_timer_ = scheduler().call_later(delay, [this, alive, index] {
        if (auto keep = alive.lock(); keep && *keep) {
            execute_step(index);
        }
    });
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

void ChannelProvider::on_start() {
    // The subscription is lifecycle-scoped to the provider scope
    // (AVUI-EVT-013): it cancels when the scope tears down.
    std::weak_ptr<bool> alive = alive_token();
    auto result = hub_->subscribe(
        *ctx()->scope, selector_text_, types_,
        [this, alive](const Event& event, const tags::TaggableNode*) {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            // Normalize the channel record into the envelope stream
            // (Table 7.7): the event becomes the sample value.
            PollResult r = PollResult::good(
                {{"type", event.type},
                 {"payload", event.payload},
                 {"seq", event.seq},
                 {"ts_ms", event.ts_ms},
                 {"source", event.source}},
                /*replace=*/false);
            r.metadata["channel_seq"] = event.seq;
            deliver(std::move(r));
        });
    if (!result.ok()) {
        std::string why;
        for (const auto& d : result.diagnostics) {
            if (!why.empty()) {
                why += "; ";
            }
            why += d.message;
        }
        start_failed("channel selector rejected: " + why);
    }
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
