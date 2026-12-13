// Shared completion service (AVUI-WID-060) — see completion.hpp.
#include <avui/input/completion.hpp>

#include <algorithm>
#include <cctype>
#include <exception>
#include <stdexcept>
#include <utility>

#include <avui/text/sanitize.hpp>

namespace avui::input {
namespace {

bool stable_name(std::string_view value) {
    if (value.empty() || value.size() > 128 ||
        !(std::isalpha(static_cast<unsigned char>(value.front())) &&
              value.front() != '_') {
        return false;
    }
    return std::all_of(value.begin() + 1, value.end(), [](char item) {
        const auto byte = static_cast<unsigned char>(item);
        return std::isalnum(byte) || item == '_' || item == '-' || item == '.';
    });
}

// Bounded provider digest (mirror of the Python realization): never empty,
// never over the detail bound, cut at a UTF-8 boundary with an ellipsis.
std::string safe_failure_digest(const std::exception& error) {
    std::string selected = error.what();
    if (selected.empty()) {
        selected = "external callback failed";
    }
    std::replace(selected.begin(), selected.end(), '\0', '?');
    if (selected.size() <= kMaxCompletionDetailBytes) {
        return selected;
    }
    const std::string marker = "\xe2\x80\xa6"; // U+2026
    std::size_t limit = kMaxCompletionDetailBytes - marker.size();
    while (limit > 0 &&
           (static_cast<unsigned char>(selected[limit]) & 0xC0) == 0x80) {
        --limit;
    }
    std::string truncated = selected.substr(0, limit);
    while (!truncated.empty() && std::isspace(static_cast<unsigned char>(
                                  truncated.back()))) {
        truncated.pop_back();
    }
    return truncated + marker;
}

} // namespace

CompletionCandidate::CompletionCandidate(std::string text_value,
                                       std::string detail_value)
    : text(std::move(text_value)), detail(std::move(detail_value)) {
    if (text.size() > kMaxCompletionTextBytes) {
        throw std::invalid_argument(
            "completion candidate text exceeds its byte bound");
    }
    if (detail.size() > kMaxCompletionDetailBytes) {
        throw std::invalid_argument(
            "completion candidate detail exceeds its byte bound");
    }
}

CompletionRequest::CompletionRequest(std::uint64_t id, std::string query_value,
                                   std::int64_t budget,
                                   std::size_t candidate_limit)
    : request_id(id), query(std::move(query_value)), budget_ms(budget),
      limit(candidate_limit) {
    if (request_id < 1 || request_id > kMaxCompletionRequestId) {
        throw std::invalid_argument(
            "completion request id must be a positive unsigned integer");
    }
    if (query.size() > kMaxCompletionQueryBytes) {
        throw std::invalid_argument(
            "completion request query exceeds its byte bound");
    }
    if (budget_ms < 1 || budget_ms > kMaxCompletionBudgetMs) {
        throw std::invalid_argument("budget_ms must be in [1, 5000]");
    }
    if (limit < 1 || limit > kMaxCompletionLimit) {
        throw std::invalid_argument("limit must be in [1, 1000]");
    }
}

CompletionResult
CompletionResult::success(std::vector<CompletionCandidate> values) {
    if (values.size() > kMaxCompletionResultCandidates) {
        throw std::invalid_argument(
            "completion result candidates must be bounded");
    }
    CompletionResult result;
    result.ok = true;
    result.candidates = std::move(values);
    return result;
}

CompletionResult CompletionResult::failure(std::string error) {
    if (error.empty()) {
        throw std::invalid_argument(
            "completion failure requires a diagnostic");
    }
    if (error.size() > kMaxCompletionDetailBytes) {
        throw std::invalid_argument(
            "completion result error exceeds its byte bound");
    }
    CompletionResult result;
    result.ok = false;
    result.error = std::move(error);
    return result;
}

bool CompletionRegistry::add(Registration registration, std::string* error) {
    const auto fail = [error](std::string detail) {
        if (error != nullptr) {
            *error = std::move(detail);
        }
        return false;
    };
    if (!stable_name(registration.name)) {
        return fail("completion.name: expected a stable name");
    }
    if (registration.provider_id.empty() ||
        registration.provider_id.size() > kMaxCompletionProviderIdBytes) {
        return fail("completion.provider: expected a bounded provider ID");
    }
    if (!registration.adapter) {
        return fail("completion.adapter: callback is required");
    }
    if (adapters_.count(registration.name) != 0) {
        return fail("completion.duplicate: '" + registration.name + "'");
    }
    adapters_.emplace(registration.name, std::move(registration));
    return true;
}

bool CompletionRegistry::remove(std::string_view name) {
    return adapters_.erase(std::string(name)) != 0;
}

const CompletionRegistry::Registration*
CompletionRegistry::lookup(std::string_view name) const {
    const auto found = adapters_.find(name);
    return found == adapters_.end() ? nullptr : &found->second;
}

std::vector<std::string> CompletionRegistry::names() const {
    std::vector<std::string> values;
    values.reserve(adapters_.size());
    for (const auto& item : adapters_) {
        values.push_back(item.first);
    }
    return values;
}

CompletionSession::CompletionSession(const CompletionService& service,
                                   std::string owner_id,
                                   Scheduler& scheduler, Queue& queue,
                                   Scope* scope, Observer observer)
    : service_(&service), owner_id_(std::move(owner_id)),
      scheduler_(&scheduler), queue_(&queue), scope_(scope),
      observer_(std::move(observer)) {
    if (owner_id_.empty() || owner_id_.size() > kMaxCompletionOwnerIdBytes) {
        throw std::invalid_argument(
            "completion session requires a bounded owner identifier");
    }
}

CompletionSession::~CompletionSession() {
    if (scheduler_ != nullptr && timer_ != 0) {
        scheduler_->cancel(timer_);
    }
    alive_.reset();
}

bool CompletionSession::request(std::string query,
                               std::string adapter_name,
                               std::optional<std::int64_t> budget_ms,
                               std::optional<std::size_t> limit) {
    if (closed_) {
        return false;
    }
    if (query.size() > kMaxCompletionQueryBytes) {
        throw std::invalid_argument(
            "completion request query exceeds its byte bound");
    }
    const std::int64_t selected_budget =
        budget_ms.value_or(kDefaultCompletionBudgetMs);
    const std::size_t selected_limit = limit.value_or(kDefaultCompletionLimit);
    if (budget_ms.has_value() &&
        (selected_budget < 1 || selected_budget > kMaxCompletionBudgetMs)) {
        throw std::invalid_argument("budget_ms must be in [1, 5000]");
    }
    if (limit.has_value() &&
        (selected_limit < 1 || selected_limit > kMaxCompletionLimit)) {
        throw std::invalid_argument("limit must be in [1, 1000]");
    }
    const CompletionRegistry::Registration* registration =
        service_->registry().lookup(adapter_name);
    if (registration == nullptr) {
        return false;
    }
    cancel();
    const std::uint64_t request_id = ++next_request_id_;
    pending_request_ = CompletionRequest(request_id, std::move(query),
                                         selected_budget, selected_limit);
    pending_request_id_ = request_id;
    pending_registration_ = registration;
    timer_ = scheduler_->call_later(
        selected_budget,
        make_deadline(request_id, *registration, selected_budget), scope_);
    const Sink sink = make_sink(request_id);
    try {
        cancel_ = registration->adapter(*pending_request_, sink);
    } catch (const std::invalid_argument&) {
        throw; // programming error: never contained as a provider fault
    } catch (const std::exception& error) {
        finish(request_id,
               CompletionResult::failure(safe_failure_digest(error)),
               provider_failure(registration, request_id, &error));
        return false;
    }
    return true;
}

bool CompletionSession::deliver(std::uint64_t request_id,
                               CompletionResult result) {
    std::optional<Error> failure;
    if (!result.ok) {
        failure = provider_failure(pending_registration_, request_id, nullptr,
                                  result.error);
    }
    return finish(request_id, std::move(result), std::move(failure));
}

void CompletionSession::cancel() {
    if (!pending_request_id_.has_value()) {
        return;
    }
    if (timer_ != 0 && scheduler_ != nullptr) {
        scheduler_->cancel(timer_);
    }
    timer_ = 0;
    if (cancel_) {
        try {
            cancel_();
        } catch (...) {
        }
    }
    cancel_ = {};
    pending_request_id_.reset();
    pending_request_.reset();
    pending_registration_ = nullptr;
}

void CompletionSession::close() {
    cancel();
    closed_ = true;
}

CompletionSession::Sink CompletionSession::make_sink(std::uint64_t request_id) {
    std::weak_ptr<int> guard = alive_;
    Queue* const queue = queue_;
    const std::string coalesce_key = "completion:" + owner_id_;
    return [this, guard, queue, request_id,
            coalesce_key](CompletionResult result) {
        if (guard.expired()) {
            return;
        }
        Message message;
        message.lane = Lane::Provider;
        message.coalesce_key = coalesce_key;
        message.replace_on_coalesce = true;
        message.fn = [this, guard, request_id,
                       result = std::move(result)]() mutable {
            if (!guard.expired()) {
                deliver(request_id, std::move(result));
            }
        };
        if (queue->post(std::move(message)) == PostResult::Rejected) {
            dropped_results_.fetch_add(1, std::memory_order_relaxed);
        }
    };
}

std::function<void()> CompletionSession::make_deadline(
    std::uint64_t request_id,
    const CompletionRegistry::Registration& registration,
    std::int64_t budget_ms) {
    std::weak_ptr<int> guard = alive_;
    return [this, guard, request_id, &registration, budget_ms]() mutable {
        if (guard.expired() || pending_request_id_ != request_id) {
            return;
        }
        if (cancel_) {
            try {
                cancel_();
            } catch (...) {
            }
            cancel_ = {};
        }
        Error::Options options;
        options.code = kCompletionDeadlineCode;
        options.context = {{"provider_id", registration.provider_id},
                           {"budget_ms", budget_ms},
                           {"request_id", request_id}};
        options.source = "avui.input.completion.CompletionSession";
        options.remediation =
            "Raise the request budget or register a faster completion "
            "provider.";
        finish(request_id,
               CompletionResult::failure(
                   "completion request exceeded its budget"),
               Error("completion request exceeded its budget", options));
    };
}

bool CompletionSession::finish(std::uint64_t request_id,
                               const CompletionResult& result,
                               std::optional<Error> failure) {
    if (pending_request_id_ != request_id) {
        return false;
    }
    const std::optional<CompletionRequest> pending = pending_request_;
    if (timer_ != 0 && scheduler_ != nullptr) {
        scheduler_->cancel(timer_);
    }
    timer_ = 0;
    pending_request_id_.reset();
    pending_request_.reset();
    pending_registration_ = nullptr;
    cancel_ = {};
    if (!observer_) {
        return true;
    }
    if (failure.has_value()) {
        observer_(CompletionOutcome{request_id, false, {}, std::move(*failure)});
        return true;
    }
    const std::size_t limit =
        pending.has_value() ? pending->limit : kDefaultCompletionLimit;
    observer_(CompletionOutcome{request_id, true,
                               sanitize_candidates(result, limit), {}});
    return true;
}

std::vector<CompletionCandidate>
CompletionSession::sanitize_candidates(const CompletionResult& result,
                                       std::size_t limit) {
    text::SanitizeOptions options;
    options.control = text::ControlPolicy::Drop;
    std::vector<CompletionCandidate> selected;
    for (const CompletionCandidate& candidate : result.candidates) {
        if (selected.size() == limit) {
            break;
        }
        std::string text_value = text::sanitize(candidate.text, options);
        std::string detail = text::sanitize(candidate.detail, options);
        if (text_value.empty() || text_value.size() > kMaxCompletionTextBytes ||
            detail.size() > kMaxCompletionDetailBytes) {
            ++rejected_candidates_;
            continue;
        }
        selected.emplace_back(std::move(text_value), std::move(detail));
    }
    return selected;
}

std::optional<Error> CompletionSession::provider_failure(
    const CompletionRegistry::Registration* registration,
    std::uint64_t request_id, const std::exception* error,
    const std::string& digest) {
    nlohmann::json context = nlohmann::json::object();
    context["provider_id"] =
        registration != nullptr ? registration->provider_id : "";
    if (request_id >= 1) {
        context["request_id"] = request_id;
    }
    std::string selected = digest;
    if (selected.empty()) {
        selected = error != nullptr ? safe_failure_digest(*error)
                                   : "provider failed";
    }
    Error::Options options;
    options.code = kCompletionProviderFailedCode;
    options.context = std::move(context);
    options.source = "avui.input.completion.CompletionSession";
    options.remediation =
        "Check the registered completion provider; failures are "
        "attributed to it, not to the consumer.";
    return Error(selected, options);
}

CompletionService::CompletionService(CompletionRegistry registry)
    : registry_(std::move(registry)) {}

CompletionSession
CompletionService::create_session(std::string owner_id, Scheduler& scheduler,
                                  Queue& queue, Scope* scope,
                                  CompletionSession::Observer observer) const {
    return CompletionSession(*this, std::move(owner_id), scheduler, queue,
                             scope, std::move(observer));
}

} // namespace avui::input
