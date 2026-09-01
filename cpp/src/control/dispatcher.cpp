#include <avui/control/dispatcher.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <map>
#include <mutex>
#include <set>
#include <utility>
#include <vector>

#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/core/address.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumListMembers = 10'000;
constexpr std::size_t kDefaultPageSize = 100;
constexpr std::size_t kMaximumPageSize = 1000;

[[noreturn]] void envelope_fail(const std::string &message) {
  throw ControlEnvelopeError(ControlErrorCode::ValidationFailed, message);
}

void require_text(std::string_view value, std::string_view field) {
  if (value.empty() || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > 1024) {
    throw std::invalid_argument(std::string(field) +
                                " must be bounded non-empty text");
  }
}

bool known_category(std::string_view category) {
  static const std::set<std::string> values = {
      "property", "widget",      "provider", "view",
      "backend",  "application", "protocol", "capability"};
  return values.count(std::string(category)) != 0;
}

StructuredControlError
error(ControlErrorCode code, std::string category, bool retryable,
      std::string message,
      std::optional<nlohmann::json> context = std::nullopt) {
  StructuredControlError result{code, std::move(category), retryable,
                                std::move(message), std::move(context)};
  result.validate();
  return result;
}

struct DispatchArguments {
  std::size_t offset = 0;
  std::size_t page_size = kDefaultPageSize;
};

std::size_t parse_cursor(const std::string &cursor) {
  if (cursor.empty() || cursor.size() > 256) {
    envelope_fail("list cursor must be a non-empty decimal string");
  }
  std::size_t result = 0;
  for (const unsigned char character : cursor) {
    if (character < '0' || character > '9' ||
        result > (std::numeric_limits<std::size_t>::max() -
                  static_cast<std::size_t>(character - '0')) /
                     10) {
      envelope_fail("list cursor must be a non-empty decimal string");
    }
    result = result * 10 + static_cast<std::size_t>(character - '0');
  }
  return result;
}

DispatchArguments validate_arguments(const ControlEnvelope &envelope) {
  if (envelope.method == "inspect" || envelope.method == "get") {
    if (!envelope.arguments.empty()) {
      envelope_fail(envelope.method + " arguments must be empty");
    }
    return {};
  }
  if (envelope.method != "list") {
    envelope_fail("control operation '" + envelope.method +
                  "' has no installed handler");
  }
  for (const auto &[key, value] : envelope.arguments.items()) {
    (void)value;
    if (key != "cursor" && key != "pageSize") {
      envelope_fail("list arguments contain an unknown field");
    }
  }
  DispatchArguments result;
  const auto cursor = envelope.arguments.find("cursor");
  if (cursor != envelope.arguments.end()) {
    if (!cursor->is_string()) {
      envelope_fail("list cursor must be a non-empty decimal string");
    }
    result.offset = parse_cursor(cursor->get<std::string>());
  }
  const auto page_size = envelope.arguments.find("pageSize");
  if (page_size != envelope.arguments.end()) {
    if ((!page_size->is_number_unsigned() && !page_size->is_number_integer()) ||
        (page_size->is_number_unsigned()
             ? page_size->get<std::uint64_t>() < 1 ||
                   page_size->get<std::uint64_t>() > kMaximumPageSize
             : page_size->get<std::int64_t>() < 1 ||
                   page_size->get<std::int64_t>() >
                       static_cast<std::int64_t>(kMaximumPageSize))) {
      envelope_fail("list pageSize must be an integer in [1, 1000]");
    }
    result.page_size = page_size->get<std::size_t>();
  }
  return result;
}

ControlOutcome execute(const std::shared_ptr<ControlObjectResolver> &resolver,
                       SessionRegistry *sessions,
                       Clock &clock, const ControlEnvelope &envelope,
                       std::int64_t submitted_ms,
                       const DispatchArguments &arguments) {
  const std::int64_t now = clock.now_ms();
  if (now >= submitted_ms && static_cast<std::uint64_t>(now - submitted_ms) >=
                                 envelope.effective_timeout_ms()) {
    return ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
  }
  try {
    const std::optional<std::string> external_session =
        envelope.session_id && *envelope.session_id != "internal"
            ? envelope.session_id
            : std::nullopt;
    if (external_session) {
      const auto record = sessions == nullptr
                              ? std::optional<SessionRecord>{}
                              : sessions->find(*external_session);
      if (!record || record->state != SessionState::Active) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::SessionNotActive, "capability", true,
                  "control session is not active",
                  nlohmann::json{{"sessionId", *external_session}}));
      }
    }
    if (envelope.method == "inspect") {
      auto report = resolver->inspect(envelope.target);
      if (!report) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                  "control target is no longer live",
                  nlohmann::json{
                      {"target", envelope.target},
                      {"class", parse(envelope.target).object_class()}}));
      }
      if (external_session) {
        if (!sessions->address_visible(*external_session, envelope.target)) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::CapabilityDenied, "capability", false,
                    "control session cannot inspect this address",
                    nlohmann::json{{"target", envelope.target}}));
        }
        report->child_addresses.erase(
            std::remove_if(
                report->child_addresses.begin(),
                report->child_addresses.end(),
                [sessions, &external_session](const std::string &address) {
                  return !sessions->address_visible(*external_session,
                                                    address);
                }),
            report->child_addresses.end());
      }
      return ControlOutcome::success(envelope, report->to_json());
    }

    if (envelope.method == "get") {
      if (external_session) {
        const std::string target_class = parse(envelope.target).object_class();
        const GrantId required = target_class == "semantree"
                                     ? GrantId::TreeRead
                                     : GrantId::StateRead;
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        if (authorization != AuthorizationResult::Granted) {
          return ControlOutcome::failure(
              envelope,
              error(authorization == AuthorizationResult::SessionNotActive
                        ? ControlErrorCode::SessionNotActive
                        : ControlErrorCode::CapabilityDenied,
                    "capability",
                    authorization == AuthorizationResult::TokenExpired,
                    "control session cannot read this object state",
                    nlohmann::json{
                        {"target", envelope.target},
                        {"authorization", to_string(authorization)}}));
        }
      }
      const auto state = resolver->get(envelope.target);
      if (!state) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                  "control target is no longer live",
                  nlohmann::json{
                      {"target", envelope.target},
                      {"class", parse(envelope.target).object_class()}}));
      }
      return ControlOutcome::success(envelope, state->to_json());
    }

    auto addresses = resolver->list(envelope.target);
    if (!addresses) {
      return ControlOutcome::failure(
          envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                          false, "control target is no longer live",
                          nlohmann::json{{"target", envelope.target}}));
    }
    if (addresses->size() > kMaximumListMembers) {
      throw ControlObjectResolverError("control list exceeds its member bound");
    }
    if (external_session) {
      addresses->erase(
          std::remove_if(
              addresses->begin(), addresses->end(),
              [sessions, &external_session](const std::string &address) {
                return !sessions->address_visible(*external_session,
                                                  address);
              }),
          addresses->end());
    }
    std::sort(addresses->begin(), addresses->end());
    if (std::adjacent_find(addresses->begin(), addresses->end()) !=
        addresses->end()) {
      throw ControlObjectResolverError(
          "control list contains duplicate addresses");
    }
    for (const std::string &address : *addresses) {
      if (text::decode_to_utf32(address).size() > 4096 ||
          canonicalize(address) != address) {
        throw ControlObjectResolverError(
            "control list contains a non-canonical address");
      }
    }
    if (arguments.offset > addresses->size()) {
      return ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "property", true,
                "list cursor is outside the current address page",
                nlohmann::json{{"cursor", std::to_string(arguments.offset)}}));
    }
    const std::size_t end =
        std::min(addresses->size(), arguments.offset + arguments.page_size);
    nlohmann::json selected = nlohmann::json::array();
    for (std::size_t index = arguments.offset; index < end; ++index) {
      selected.push_back((*addresses)[index]);
    }
    return ControlOutcome::success(
        envelope, {{"addresses", std::move(selected)},
                   {"cursor", end < addresses->size()
                                  ? nlohmann::json(std::to_string(end))
                                  : nlohmann::json(nullptr)}});
  } catch (const std::exception &) {
    return ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "application",
                        false, "control object resolver rejected the operation",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
  }
}

} // namespace

void StructuredControlError::validate() const {
  if (!known_category(category)) {
    throw std::invalid_argument("control error category is unknown");
  }
  require_text(message, "control error message");
  if (message.find('\n') != std::string::npos ||
      message.find('\r') != std::string::npos) {
    throw std::invalid_argument(
        "control error message must be single-line text");
  }
  if (context && !context->is_object()) {
    throw std::invalid_argument("control error context must be an object");
  }
}

nlohmann::json StructuredControlError::to_json() const {
  validate();
  nlohmann::json result = {{"code", to_string(code)},
                           {"category", category},
                           {"retryable", retryable},
                           {"message", message}};
  if (context) {
    result["context"] = *context;
  }
  return result;
}

void ControlOutcome::validate() const {
  require_text(id, "control outcome id");
  require_text(trace_id, "control outcome trace id");
  if (result.has_value() == error.has_value()) {
    throw std::invalid_argument(
        "control outcome requires exactly one result or error");
  }
  if (result && !result->is_object()) {
    throw std::invalid_argument("control outcome result must be an object");
  }
  if (error) {
    error->validate();
  }
}

nlohmann::json ControlOutcome::to_json() const {
  validate();
  nlohmann::json output = {{"id", id}, {"traceId", trace_id}};
  if (result) {
    output["result"] = *result;
  } else {
    output["error"] = error->to_json();
  }
  return output;
}

ControlOutcome ControlOutcome::success(const ControlEnvelope &envelope,
                                       nlohmann::json result) {
  ControlOutcome output{envelope.id, envelope.trace_id, std::move(result),
                        std::nullopt};
  output.validate();
  return output;
}

ControlOutcome ControlOutcome::failure(const ControlEnvelope &envelope,
                                       StructuredControlError error) {
  ControlOutcome output{envelope.id, envelope.trace_id, std::nullopt,
                        std::move(error)};
  output.validate();
  return output;
}

struct ControlDispatcher::State {
  struct Pending {
    ControlEnvelope envelope;
    Completion completion;
  };

  State(Clock &selected_clock,
        std::shared_ptr<ControlObjectResolver> selected_resolver,
        SessionRegistry *selected_sessions)
      : clock(&selected_clock), resolver(std::move(selected_resolver)),
        sessions(selected_sessions) {}

  mutable std::mutex mutex;
  Clock *clock = nullptr;
  std::shared_ptr<ControlObjectResolver> resolver;
  SessionRegistry *sessions = nullptr;
  bool closed = false;
  std::uint64_t next_request = 0;
  std::map<std::uint64_t, Pending> pending;
  ControlDispatcherCounters counters;
};

ControlDispatcher::ControlDispatcher(
    Queue &queue, Clock &clock, std::shared_ptr<ControlObjectResolver> resolver,
    SessionRegistry *sessions)
    : queue_(&queue),
      state_(std::make_shared<State>(clock, std::move(resolver), sessions)) {
  if (state_->resolver == nullptr) {
    throw std::invalid_argument("control dispatcher resolver must not be null");
  }
}

ControlDispatcher::~ControlDispatcher() { close(); }

bool ControlDispatcher::submit(ControlEnvelope envelope,
                               Completion completion) {
  if (!completion) {
    throw std::invalid_argument("control completion must not be empty");
  }
  const DispatchArguments arguments = validate_arguments(envelope);
  const std::shared_ptr<State> state = state_;
  std::uint64_t request = 0;
  std::int64_t submitted_ms = 0;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      throw std::logic_error("control dispatcher is closed");
    }
    request = ++state->next_request;
    submitted_ms = state->clock->now_ms();
    state->pending.emplace(request,
                           State::Pending{envelope, std::move(completion)});
  }
  const std::weak_ptr<State> owner = state;
  const PostResult posted =
      queue_->post({[owner, request, envelope = std::move(envelope),
                     submitted_ms, arguments] {
                      const std::shared_ptr<State> selected = owner.lock();
                      if (selected == nullptr) {
                        return;
                      }
                      Completion completion;
                      std::shared_ptr<ControlObjectResolver> resolver;
                      SessionRegistry *sessions = nullptr;
                      {
                        std::lock_guard<std::mutex> lock(selected->mutex);
                        const auto found = selected->pending.find(request);
                        if (found == selected->pending.end() ||
                            selected->resolver == nullptr) {
                          return;
                        }
                        completion = std::move(found->second.completion);
                        selected->pending.erase(found);
                        resolver = selected->resolver;
                        sessions = selected->sessions;
                      }
                      ControlOutcome outcome =
                          execute(resolver, sessions, *selected->clock, envelope,
                                  submitted_ms, arguments);
                      {
                        std::lock_guard<std::mutex> lock(selected->mutex);
                        if (outcome.ok()) {
                          ++selected->counters.completed;
                        } else {
                          ++selected->counters.failed;
                        }
                      }
                      try {
                        completion(std::move(outcome));
                      } catch (...) {
                        std::lock_guard<std::mutex> lock(selected->mutex);
                        ++selected->counters.completion_failures;
                      }
                    },
                    Lane::Internal, "", false, 0, false});
  if (posted == PostResult::Rejected) {
    std::lock_guard<std::mutex> lock(state->mutex);
    state->pending.erase(request);
    ++state->counters.rejected;
    return false;
  }
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    ++state->counters.accepted;
  }
  return true;
}

void ControlDispatcher::close() noexcept {
  const std::shared_ptr<State> state = state_;
  if (state == nullptr) {
    return;
  }
  std::vector<State::Pending> pending;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      return;
    }
    state->closed = true;
    pending.reserve(state->pending.size());
    for (auto &[request, entry] : state->pending) {
      (void)request;
      pending.push_back(std::move(entry));
    }
    state->pending.clear();
    state->resolver.reset();
    state->sessions = nullptr;
    state->counters.cancelled_on_close += pending.size();
  }
  for (State::Pending &entry : pending) {
    ControlOutcome outcome = ControlOutcome::failure(
        entry.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed before execution"));
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.failed;
    }
    try {
      entry.completion(std::move(outcome));
    } catch (...) {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.completion_failures;
    }
  }
}

ControlDispatcherCounters ControlDispatcher::counters() const {
  const std::shared_ptr<State> state = state_;
  std::lock_guard<std::mutex> lock(state->mutex);
  return state->counters;
}

} // namespace avui::control
