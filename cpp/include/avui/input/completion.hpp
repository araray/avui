// Shared completion service (AVUI-WID-060): byte-bounded candidates,
// budgeted requests, staleness drop by request id, and at-most-one-in-flight
// per consumer.
//
// Providers are std::function adapters executed on the single-writer loop:
// the adapter runs synchronously, results return through the runtime
// queue's PROVIDER lane with a per-owner coalesce key, and the deadline
// rides the scheduler. No threads are created here. A new request
// supersedes the prior one; a late result is dropped by request id,
// observable through CompletionSession::deliver, which reports acceptance.
// Budget expiry surfaces as a structured `completion-deadline` failure
// attributed to the request; starvation/provider faults surface as a
// structured `completion-provider-failed` failure attributed to the
// provider. The consumer decides how to surface either (the completion
// menu simply does not open).
//
// Parity contract with python/avui/input/completion.py: identical bounds,
// identical request/supersession ordering, identical structured failure
// codes and context keys, and the shared adversarial corpus at
// tests/input/completion_staleness_corpus.json replays step-for-step.
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/error.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::input {

inline constexpr std::size_t kMaxCompletionTextBytes = 16u << 10;
inline constexpr std::size_t kMaxCompletionDetailBytes = 4u << 10;
inline constexpr std::size_t kMaxCompletionQueryBytes = 64u << 10;
inline constexpr std::size_t kMaxCompletionResultCandidates = 1000;
inline constexpr std::size_t kMaxCompletionProviderIdBytes = 256;
inline constexpr std::size_t kMaxCompletionOwnerIdBytes = 256;
inline constexpr std::int64_t kDefaultCompletionBudgetMs = 200;
inline constexpr std::size_t kDefaultCompletionLimit = 200;
inline constexpr std::int64_t kMaxCompletionBudgetMs = 5000;
inline constexpr std::size_t kMaxCompletionLimit = 1000;
inline constexpr std::uint64_t kMaxCompletionRequestId =
    0xFFFFFFFFFFFFFFFFULL;

inline constexpr const char* kCompletionDeadlineCode = "completion-deadline";
inline constexpr const char* kCompletionProviderFailedCode =
    "completion-provider-failed";

// One byte-bounded completion candidate (16 KiB text / 4 KiB detail).
// Throws std::invalid_argument when a field exceeds its byte bound.
struct CompletionCandidate {
    std::string text;
    std::string detail;

    CompletionCandidate(std::string text_value,
                        std::string detail_value = std::string());
};

// One budgeted completion request, issued by a consumer session. Throws
// std::invalid_argument when a field violates its closed domain.
struct CompletionRequest {
    std::uint64_t request_id = 0;
    std::string query;
    std::int64_t budget_ms = kDefaultCompletionBudgetMs;
    std::size_t limit = kDefaultCompletionLimit;

    CompletionRequest(std::uint64_t id, std::string query_value,
                      std::int64_t budget = kDefaultCompletionBudgetMs,
                      std::size_t candidate_limit = kDefaultCompletionLimit);
};

// Provider reply: either candidates or one bounded diagnostic. The static
// factories enforce the ok-xor-error shape and the result bound.
struct CompletionResult {
    bool ok = true;
    std::vector<CompletionCandidate> candidates;
    std::string error;

    static CompletionResult success(std::vector<CompletionCandidate> values);
    static CompletionResult failure(std::string error);
};

class CompletionRegistry {
  public:
    using Sink = std::function<void(CompletionResult)>;
    using Cancel = std::function<void()>;
    // Adapters run synchronously on the writer loop and must return
    // promptly. An empty cancellation is valid for an already-completed
    // request.
    using Adapter = std::function<Cancel(const CompletionRequest&, Sink)>;

    struct Registration {
        std::string name;
        std::string provider_id;
        Adapter adapter;
    };

    // Registered-only providers; a duplicate or untyped add is rejected
    // (bounded error text, no hostile echo).
    bool add(Registration registration, std::string* error = nullptr);
    bool remove(std::string_view name);
    const Registration* lookup(std::string_view name) const;
    std::vector<std::string> names() const;

  private:
    std::map<std::string, Registration, std::less<>> adapters_;
};

// Consumer-facing result: sanitized candidates or a structured failure.
struct CompletionOutcome {
    std::uint64_t request_id = 0;
    bool ok = false;
    std::vector<CompletionCandidate> candidates;
    std::optional<Error> failure;
};

class CompletionService;

// At-most-one-in-flight completion machine for one consumer
// (AVUI-WID-060). A new request supersedes (cancels) the prior one;
// results delivered for a superseded request id are dropped and `deliver`
// reports acceptance so ordering stays observable.
class CompletionSession {
  public:
    using Observer = std::function<void(const CompletionOutcome&)>;

    CompletionSession(const CompletionService& service, std::string owner_id,
                      Scheduler& scheduler, Queue& queue,
                      Scope* scope = nullptr,
                      Observer observer = nullptr);
    ~CompletionSession();

    CompletionSession(const CompletionSession&) = delete;
    CompletionSession& operator=(const CompletionSession&) = delete;

    const CompletionService& service() const noexcept { return *service_; }
    const std::string& owner_id() const noexcept { return owner_id_; }
    std::optional<std::uint64_t> pending_request_id() const noexcept {
        return pending_request_id_;
    }
    // Request id the next issued request will carry.
    std::uint64_t peek_next_request_id() const noexcept {
        return next_request_id_ + 1;
    }
    std::uint64_t dropped_results() const noexcept {
        return dropped_results_.load(std::memory_order_relaxed);
    }
    std::uint64_t rejected_candidates() const noexcept {
        return rejected_candidates_;
    }
    bool closed() const noexcept { return closed_; }

    // Issue one budgeted request, superseding any prior one. Returns true
    // when the adapter accepted the request; false when the session is
    // closed or the adapter name is unknown (which never supersedes the
    // prior in-flight request). Budget and limit fall back to the request
    // defaults when nullopt. Throws std::invalid_argument when the query
    // or an explicit budget/limit violates its bound.
    bool request(std::string query, std::string adapter_name,
                std::optional<std::int64_t> budget_ms = std::nullopt,
                std::optional<std::size_t> limit = std::nullopt);

    // Deliver a provider result; stale ids are dropped. Returns true when
    // the result was accepted for the pending request.
    bool deliver(std::uint64_t request_id, CompletionResult result);

    // Supersede any in-flight request without issuing a new one.
    void cancel();

    // Cancel any in-flight request and reject further ones.
    void close();

  private:
    using Sink = CompletionRegistry::Sink;

    bool finish(std::uint64_t request_id, const CompletionResult& result,
               std::optional<Error> failure);
    Sink make_sink(std::uint64_t request_id);
    std::function<void()>
    make_deadline(std::uint64_t request_id,
                 const CompletionRegistry::Registration& registration,
                 std::int64_t budget_ms);
    std::vector<CompletionCandidate>
    sanitize_candidates(const CompletionResult& result, std::size_t limit);
    static std::optional<Error>
    provider_failure(const CompletionRegistry::Registration* registration,
                      std::uint64_t request_id,
                      const std::exception* error,
                      const std::string& digest = std::string());

    const CompletionService* service_;
    std::string owner_id_;
    Scheduler* scheduler_;
    Queue* queue_;
    Scope* scope_;
    Observer observer_;
    std::optional<std::uint64_t> pending_request_id_;
    std::optional<CompletionRequest> pending_request_;
    const CompletionRegistry::Registration* pending_registration_ = nullptr;
    Scheduler::TimerId timer_ = 0;
    CompletionRegistry::Cancel cancel_;
    std::uint64_t next_request_id_ = 0;
    std::atomic<std::uint64_t> dropped_results_{0};
    std::uint64_t rejected_candidates_ = 0;
    bool closed_ = false;
    // Liveness token for posted results and deadlines: a callback that
    // arrives after teardown observes an expired guard and does nothing.
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

// Registry-owning completion service shared by every consumer.
class CompletionService {
  public:
    CompletionService() = default;
    explicit CompletionService(CompletionRegistry registry);

    CompletionRegistry& registry() noexcept { return registry_; }
    const CompletionRegistry& registry() const noexcept {
        return registry_;
    }

    // Create one at-most-one-in-flight session for a consumer widget.
    CompletionSession
    create_session(std::string owner_id, Scheduler& scheduler, Queue& queue,
                    Scope* scope = nullptr,
                    CompletionSession::Observer observer = nullptr) const;

  private:
    CompletionRegistry registry_;
};

} // namespace avui::input
