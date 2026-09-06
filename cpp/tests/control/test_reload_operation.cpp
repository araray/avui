// Focused tests for the server-side `config.reload` operation adapter
// (AVUI-CFG-023, ADR-0002 D1-D11). The engine behind the executor seam is
// the L1 transaction engine via the control binding shim; its own focused
// suite lives in cpp/tests/config/test_reload.cpp. CMake registration is a
// recorded integration delta (I02).
#include <avui/control/reload_operation.hpp>

#include <atomic>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/config/reload_control_binding.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/control/reload_client.hpp>
#include <avui/control/session.hpp>
#include <gtest/gtest.h>

#include <stdexcept>

#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::control {
namespace {

const char *kBaseDocumentJson = R"({
  "schema": "avui.app/v1",
  "application": {"id": "com.example.demo", "name": "Demo", "profile": "core"},
  "settings": {"target_fps": 60},
  "views": {
    "main": {"children": [{"type": "label", "id": "title", "text": "Hello"}]}
  }
})";

// Minimal protocol-faithful reload target (mirrors the L1 fake).
class FakeTarget final : public config::ReloadTarget {
public:
  explicit FakeTarget(nlohmann::json document, std::uint64_t generation = 7)
      : document_(std::move(document)), generation_(generation) {}

  const nlohmann::json &running_document() const override { return document_; }
  std::uint64_t configuration_generation() const override {
    return generation_;
  }
  std::uint64_t
  run_on_writer(const std::function<std::uint64_t()> &operation) override {
    events_.push_back("enter");
    if (writer_hook_) {
      writer_hook_();
    }
    const std::uint64_t result = operation();
    events_.push_back("exit");
    return result;
  }
  void apply_reload_changes(const std::vector<config::ReloadChange> &changes,
                            const nlohmann::json &candidate) override {
    events_.push_back("apply");
    if (apply_error_) {
      throw std::runtime_error(apply_error_.value());
    }
    for (const config::ReloadChange &change : changes) {
      captured_[change.path] = value_at(document_, change.path);
      set_at(document_, change.path, value_at(candidate, change.path));
    }
  }
  void restart_provider(const std::string &provider_id) override {
    events_.push_back("restart:" + provider_id);
  }
  void rebuild_view(const std::string &view_id) override {
    events_.push_back("rebuild:" + view_id);
  }
  void restore_reload_changes(
      const std::vector<config::ReloadChange> &changes) override {
    events_.push_back("restore");
    for (const config::ReloadChange &change : changes) {
      const auto captured = captured_.find(change.path);
      if (captured != captured_.end()) {
        set_at(document_, change.path, captured->second);
      }
    }
  }
  std::uint64_t advance_configuration_generation() override {
    events_.push_back("advance");
    return ++generation_;
  }

  void fail_apply(const std::string &message) { apply_error_ = message; }
  void set_writer_hook(std::function<void()> hook) {
    writer_hook_ = std::move(hook);
  }
  const nlohmann::json &document() const { return document_; }
  std::uint64_t generation() const { return generation_; }
  const std::vector<std::string> &events() const { return events_; }

private:
  static const nlohmann::json *node_at(const nlohmann::json &node,
                                       const std::string &path) {
    const nlohmann::json *current = &node;
    std::size_t start = 0;
    while (start <= path.size()) {
      const std::size_t dot = path.find('.', start);
      const std::string segment = dot == std::string::npos
                                      ? path.substr(start)
                                      : path.substr(start, dot - start);
      if (current->is_object()) {
        const auto found = current->find(segment);
        if (found == current->end()) {
          return nullptr;
        }
        current = &found.value();
      } else if (current->is_array()) {
        const std::size_t index = static_cast<std::size_t>(std::stoul(segment));
        if (index >= current->size()) {
          return nullptr;
        }
        current = &(*current)[index];
      } else {
        return nullptr;
      }
      if (dot == std::string::npos) {
        break;
      }
      start = dot + 1;
    }
    return current;
  }
  static nlohmann::json value_at(const nlohmann::json &node,
                                 const std::string &path) {
    const nlohmann::json *found = node_at(node, path);
    return found == nullptr ? nlohmann::json(nullptr) : *found;
  }
  static void set_at(nlohmann::json &node, const std::string &path,
                     const nlohmann::json &value) {
    const std::size_t dot = path.rfind('.');
    const std::string leaf =
        dot == std::string::npos ? path : path.substr(dot + 1);
    nlohmann::json *parent =
        dot == std::string::npos ? &node : &resolve_parent(node, path);
    if (parent->is_object()) {
      (*parent)[leaf] = value;
    }
  }
  static nlohmann::json &resolve_parent(nlohmann::json &node,
                                        const std::string &path) {
    const std::size_t dot = path.rfind('.');
    nlohmann::json *current = &node;
    std::size_t start = 0;
    while (start < dot) {
      const std::size_t next = path.find('.', start);
      const std::string segment = next == std::string::npos
                                      ? path.substr(start)
                                      : path.substr(start, next - start);
      current = &(*current)[segment];
      if (next == std::string::npos) {
        break;
      }
      start = next + 1;
    }
    return *current;
  }

  nlohmann::json document_;
  std::uint64_t generation_;
  std::map<std::string, nlohmann::json> captured_;
  std::vector<std::string> events_;
  std::optional<std::string> apply_error_;
  std::function<void()> writer_hook_;
};

// The wire document is the canonical `avui config normalize` form, so the
// test documents are plan-canonicalized exactly as the binding's
// server-authoritative revalidation (D3) produces them.
nlohmann::json canonical(nlohmann::json document) {
  return config::revalidate_reload_document(document);
}

nlohmann::json base_document() {
  return canonical(nlohmann::json::parse(kBaseDocumentJson));
}

nlohmann::json document_with_fps(int fps) {
  nlohmann::json document = nlohmann::json::parse(kBaseDocumentJson);
  document["settings"]["target_fps"] = fps;
  return canonical(document);
}

nlohmann::json restart_required_document() {
  // The application identity section is restart-required (ADR-0002 D4).
  nlohmann::json document = nlohmann::json::parse(kBaseDocumentJson);
  document["application"]["name"] = "Renamed";
  return canonical(document);
}

ConfigReloadEnvelope make_envelope(nlohmann::json document,
                                   ConfigReloadAllowance allowance = {},
                                   std::string id = "reload-1",
                                   std::optional<std::string> session_id = {}) {
  ConfigReloadEnvelope envelope;
  envelope.id = std::move(id);
  envelope.target = "avui://app/demo";
  envelope.trace_id = "trace-" + envelope.id;
  envelope.arguments.document = std::move(document);
  envelope.arguments.document_digest =
      config_reload_document_digest(envelope.arguments.document);
  envelope.arguments.allowance = allowance;
  envelope.capability_token = "capt_test";
  envelope.session_id = std::move(session_id);
  return envelope;
}

nlohmann::json envelope_document(const ConfigReloadEnvelope &envelope) {
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},
      {"id", envelope.id},
      {"method", "config.reload"},
      {"target", envelope.target},
      {"traceId", envelope.trace_id},
      {"arguments",
       {{"document", envelope.arguments.document},
        {"documentDigest", envelope.arguments.document_digest},
        {"allow",
         {{"providerRestart", envelope.arguments.allowance.provider_restart},
          {"viewRebuild", envelope.arguments.allowance.view_rebuild}}}}}};
  if (envelope.capability_token) {
    document["capabilityToken"] = *envelope.capability_token;
  }
  if (envelope.session_id) {
    document["sessionId"] = *envelope.session_id;
  }
  if (envelope.cancellation_token) {
    document["cancellationToken"] = *envelope.cancellation_token;
  }
  if (envelope.idempotency_key) {
    document["idempotencyKey"] = *envelope.idempotency_key;
  }
  return document;
}

AuditLogOptions audit_options() {
  AuditLogOptions options;
  options.timestamp_factory = [] { return "2026-09-05T10:14:03.512Z"; };
  return options;
}

class ConfigReloadServiceFixture : public ::testing::Test {
protected:
  ConfigReloadServiceFixture()
      : emitter([this] { return ++event_sequence; }, clock, "reload-op-test"),
        audit(audit_options()),
        approvals("avui://app/demo", scheduler, emitter, {}, {}, &audit),
        sessions("avui://app/demo", scheduler, emitter, {}, &approvals, {},
                 kMaximumControlSessions, &audit) {
    target = std::make_unique<FakeTarget>(base_document());
    // The authorizer seam is captured at construction; tests swap the
    // behavior through the indirection below.
    ConfigReloadAuthorizer dispatching_authorizer =
        [this](const ConfigReloadEnvelope &envelope) {
          return authorizer_impl ? authorizer_impl(envelope)
                                 : default_config_reload_authorizer(envelope);
        };
    service = std::make_unique<ConfigReloadService>(
        queue, scheduler, config::make_control_reload_executor(*target),
        config::make_control_reload_previewer(*target), &approvals, &audit,
        std::move(dispatching_authorizer), &sessions);
  }

  void TearDown() override {
    service->close();
    service.reset();
    target.reset();
    sessions.close();
    approvals.close();
    audit.close();
    queue.drain(4096);
  }

  // Submit and drain one admission cycle; returns the delivered outcome.
  ConfigReloadOutcome submit_and_drain(const ConfigReloadEnvelope &envelope) {
    ConfigReloadOutcome delivered;
    bool completed = false;
    const bool accepted = service->submit(envelope_document(envelope),
                                          [&](ConfigReloadOutcome outcome) {
                                            delivered = std::move(outcome);
                                            completed = true;
                                          });
    EXPECT_TRUE(accepted);
    queue.drain(4096);
    scheduler.run_due();
    queue.drain(4096);
    EXPECT_TRUE(completed);
    return delivered;
  }

  VirtualClock clock;
  Queue queue;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  AuditLog audit;
  ApprovalRegistry approvals;
  SessionRegistry sessions;
  ConfigReloadAuthorizer authorizer_impl;
  std::unique_ptr<FakeTarget> target;
  std::unique_ptr<ConfigReloadService> service;
};

// --- argument schema (D2) ---

TEST(ConfigReloadArguments, DigestIsCanonicalSha256) {
  const nlohmann::json document = nlohmann::json::parse(R"({"a":1})");
  // The digest spelling matches the shared `sha256:<hex>` form.
  EXPECT_EQ(config_reload_document_digest(document),
            "sha256:015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a"
            "97f862");
  // Canonical order: key order in the JSON object does not change bytes.
  const nlohmann::json reordered =
      nlohmann::json::parse(R"({"b":2,"a":{"d":4,"c":3}})");
  const nlohmann::json sorted =
      nlohmann::json::parse(R"({"a":{"c":3,"d":4},"b":2})");
  EXPECT_EQ(config_reload_document_digest(reordered),
            config_reload_document_digest(sorted));
}

TEST(ConfigReloadArguments, ParsesClosedSchemaWithDefaults) {
  const nlohmann::json document = document_with_fps(30);
  const nlohmann::json arguments = {
      {"document", document},
      {"documentDigest", config_reload_document_digest(document)}};
  const ConfigReloadArguments parsed = parse_config_reload_arguments(arguments);
  EXPECT_EQ(parsed.document, document);
  EXPECT_FALSE(parsed.allowance.provider_restart);
  EXPECT_FALSE(parsed.allowance.view_rebuild);
}

TEST(ConfigReloadArguments, RejectsUnknownFieldsAndAllowMembers) {
  const nlohmann::json document = document_with_fps(30);
  nlohmann::json arguments = {
      {"document", document},
      {"documentDigest", config_reload_document_digest(document)},
      {"extra", true}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
  arguments = {{"document", document},
               {"documentDigest", config_reload_document_digest(document)},
               {"allow", {{"restartRequired", true}}}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
  arguments = {{"document", document},
               {"documentDigest", config_reload_document_digest(document)},
               {"allow", {{"providerRestart", "yes"}}}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
}

TEST(ConfigReloadArguments, RejectsDigestMismatch) {
  const nlohmann::json document = document_with_fps(30);
  nlohmann::json arguments = {
      {"document", document},
      {"documentDigest",
       "sha256:000000000000000000000000000000000000000000000000000000000000000"
       "0"}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
}

TEST(ConfigReloadArguments, RejectsOverDeepDocument) {
  nlohmann::json deep = nlohmann::json::parse(R"({"leaf":true})");
  for (std::size_t level = 0; level < 80; ++level) {
    deep = {{"nested", deep}};
  }
  nlohmann::json arguments = {
      {"document", deep},
      {"documentDigest", config_reload_document_digest(deep)}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
}

TEST(ConfigReloadArguments, RejectsNonObjectDocument) {
  const nlohmann::json arguments = {
      {"document", nlohmann::json::array({1, 2})},
      {"documentDigest", "sha256:015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec"
                         "5cebeae62276a97f862"}};
  EXPECT_THROW(parse_config_reload_arguments(arguments), ControlEnvelopeError);
}

// --- envelope decoding (Schema 11.1 restricted to the operation) ---

TEST(ConfigReloadEnvelopeDecode, DecodesValidInternalEnvelope) {
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  const ConfigReloadEnvelope decoded =
      decode_config_reload_envelope(envelope_document(envelope));
  EXPECT_EQ(decoded.id, "reload-1");
  EXPECT_EQ(decoded.target, "avui://app/demo");
  EXPECT_EQ(decoded.trace_id, "trace-reload-1");
  EXPECT_TRUE(decoded.internal_consumer());
  EXPECT_EQ(decoded.timeout_ms, kConfigReloadDefaultTimeoutMs);
  EXPECT_EQ(decoded.arguments.document_digest,
            envelope.arguments.document_digest);
}

TEST(ConfigReloadEnvelopeDecode, RejectsWrongMethodMissingTokenBadTarget) {
  nlohmann::json document =
      envelope_document(make_envelope(document_with_fps(30)));
  document["method"] = "property.set";
  EXPECT_THROW(decode_config_reload_envelope(document), ControlEnvelopeError);

  document = envelope_document(make_envelope(document_with_fps(30)));
  document.erase("capabilityToken");
  try {
    decode_config_reload_envelope(document);
    FAIL() << "expected capability-denied failure";
  } catch (const ControlEnvelopeError &failure) {
    EXPECT_EQ(failure.code(), ControlErrorCode::CapabilityDenied);
  }

  document = envelope_document(make_envelope(document_with_fps(30)));
  document["target"] = "avui://app/demo/view/main";
  EXPECT_THROW(decode_config_reload_envelope(document), ControlEnvelopeError);

  document = envelope_document(make_envelope(document_with_fps(30)));
  document["envelope"] = "avui.control/v2";
  try {
    decode_config_reload_envelope(document);
    FAIL() << "expected unsupported-version failure";
  } catch (const ControlEnvelopeError &failure) {
    EXPECT_EQ(failure.code(), ControlErrorCode::UnsupportedVersion);
  }
}

TEST(ConfigReloadEnvelopeDecode, ClampsTimeoutToOperationBounds) {
  nlohmann::json document =
      envelope_document(make_envelope(document_with_fps(30)));
  document["timeoutMs"] = 1;
  EXPECT_EQ(decode_config_reload_envelope(document).timeout_ms,
            kConfigReloadMinimumTimeoutMs);
  document["timeoutMs"] = 10'000'000;
  EXPECT_EQ(decode_config_reload_envelope(document).timeout_ms,
            kConfigReloadMaximumTimeoutMs);
  document["timeoutMs"] = 45'000;
  EXPECT_EQ(decode_config_reload_envelope(document).timeout_ms, 45'000);
}

// --- service: application, rejection, and failure semantics ---

TEST_F(ConfigReloadServiceFixture, AppliesLiveSafeDeltaAtomically) {
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  const ConfigReloadOutcome outcome = submit_and_drain(envelope);
  ASSERT_TRUE(outcome.ok());
  EXPECT_EQ(outcome.id, "reload-1");
  EXPECT_EQ(outcome.trace_id, "trace-reload-1");
  ASSERT_TRUE(outcome.result->contains("outcome"));
  EXPECT_EQ(outcome.result->at("outcome"), "applied");
  EXPECT_EQ(outcome.result->at("generation"), 8);
  ASSERT_NO_THROW(validate_config_reload_result(*outcome.result));
  EXPECT_EQ(target->document()["settings"]["target_fps"], 30);
  const std::vector<std::string> &events = target->events();
  ASSERT_EQ(events.size(), 4);
  EXPECT_EQ(events[0], "enter");
  EXPECT_EQ(events[1], "apply");
  EXPECT_EQ(events[2], "advance");
  EXPECT_EQ(events[3], "exit");
  const ConfigReloadServiceCounters counters = service->counters();
  EXPECT_EQ(counters.accepted, 1);
  EXPECT_EQ(counters.completed, 1);
  EXPECT_EQ(counters.failed, 0);
}

TEST_F(ConfigReloadServiceFixture, RejectedDeltaIsCompletedNotFailed) {
  const ConfigReloadEnvelope envelope =
      make_envelope(restart_required_document());
  const ConfigReloadOutcome outcome = submit_and_drain(envelope);
  ASSERT_TRUE(outcome.ok());
  EXPECT_EQ(outcome.result->at("outcome"), "rejected");
  EXPECT_EQ(outcome.result->at("generation"), 7);
  ASSERT_NO_THROW(validate_config_reload_result(*outcome.result));
  const nlohmann::json &rejected = outcome.result->at("rejected");
  ASSERT_EQ(rejected.size(), 1);
  EXPECT_EQ(rejected[0]["classification"], "restart-required");
  EXPECT_EQ(rejected[0]["path"], "application.name");
  EXPECT_TRUE(target->events().empty());
  EXPECT_EQ(target->generation(), 7);
  const ConfigReloadServiceCounters counters = service->counters();
  EXPECT_EQ(counters.completed, 1);
  EXPECT_EQ(counters.failed, 0);
}

TEST_F(ConfigReloadServiceFixture, RollbackFailureEscalatesToReloadFailed) {
  target->fail_apply("simulated mid-commit failure");
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  const ConfigReloadOutcome outcome = submit_and_drain(envelope);
  ASSERT_FALSE(outcome.ok());
  EXPECT_EQ(outcome.error->code, "config.reload.failed");
  EXPECT_EQ(outcome.error->category, "config");
  EXPECT_TRUE(outcome.error->retryable);
  EXPECT_EQ(target->document()["settings"]["target_fps"], 60);
  EXPECT_EQ(target->generation(), 7);
  const ControlOutcome bridged = outcome.to_control_outcome();
  ASSERT_TRUE(bridged.error.has_value());
  // I02 added the central `ConfigReloadFailed` member; the bridge passes
  // the true D9 code and its `config` category through faithfully (the
  // engine's rollback context is preserved, without a synthetic `code`).
  EXPECT_EQ(bridged.error->code, ControlErrorCode::ConfigReloadFailed);
  EXPECT_EQ(bridged.error->category, "config");
  EXPECT_FALSE(bridged.error->context.value_or(nlohmann::json::object())
                   .contains("code"));
}

TEST_F(ConfigReloadServiceFixture, RevokedAuthorityAbortsBeforeMutation) {
  std::atomic<bool> granted{true};
  authorizer_impl = [&granted](const ConfigReloadEnvelope &) {
    return granted.load() ? ConfigReloadAuthority::Granted
                          : ConfigReloadAuthority::Denied;
  };
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  ConfigReloadOutcome delivered;
  service->submit(
      envelope_document(envelope),
      [&](ConfigReloadOutcome outcome) { delivered = std::move(outcome); });
  granted.store(false); // revocation between admission and application
  queue.drain(4096);
  ASSERT_FALSE(delivered.ok());
  EXPECT_EQ(delivered.error->code, "capability.denied");
  EXPECT_TRUE(target->events().empty());
  EXPECT_EQ(target->document()["settings"]["target_fps"], 60);
}

TEST_F(ConfigReloadServiceFixture, TimeoutBeforeExecutionCompletesNothing) {
  nlohmann::json document =
      envelope_document(make_envelope(document_with_fps(30)));
  document["timeoutMs"] = 5'000;
  ConfigReloadOutcome delivered;
  const bool accepted =
      service->submit(document, [&](ConfigReloadOutcome outcome) {
        delivered = std::move(outcome);
      });
  EXPECT_TRUE(accepted);
  clock.advance_ms(6'000); // expiry passes before the queue drains
  queue.drain(4096);
  scheduler.run_due();
  queue.drain(4096);
  ASSERT_FALSE(delivered.ok());
  EXPECT_EQ(delivered.error->code, "operation.timeout");
  EXPECT_TRUE(target->events().empty());
}

TEST_F(ConfigReloadServiceFixture, CancelAfterCompletionNeverDoubleDelivers) {
  ConfigReloadEnvelope envelope_with_token =
      make_envelope(document_with_fps(30));
  envelope_with_token.cancellation_token = "cnl-1";
  std::size_t deliveries = 0;
  service->submit(envelope_document(envelope_with_token),
                  [&](ConfigReloadOutcome) { ++deliveries; });
  queue.drain(4096);
  EXPECT_EQ(deliveries, 1);
  EXPECT_TRUE(service->cancel("cnl-1"));
  queue.drain(4096);
  scheduler.run_due();
  queue.drain(4096);
  EXPECT_EQ(deliveries, 1);
  EXPECT_EQ(service->counters().completed, 1);
}

TEST_F(ConfigReloadServiceFixture, CancelDuringTransactionDoesNotAbortCommit) {
  // A cancellation arriving while the writer transaction is in flight is a
  // late cancellation: the committed transaction is never half-reverted
  // (ADR-0002 D7), and the operation completes exactly once.
  ConfigReloadEnvelope envelope_with_token =
      make_envelope(document_with_fps(30));
  envelope_with_token.cancellation_token = "cnl-late";
  ConfigReloadService *service_pointer = service.get();
  target->set_writer_hook(
      [service_pointer] { (void)service_pointer->cancel("cnl-late"); });
  ConfigReloadOutcome delivered;
  service->submit(
      envelope_document(envelope_with_token),
      [&](ConfigReloadOutcome outcome) { delivered = std::move(outcome); });
  queue.drain(4096);
  ASSERT_TRUE(delivered.ok());
  EXPECT_EQ(delivered.result->at("outcome"), "applied");
  EXPECT_EQ(target->document()["settings"]["target_fps"], 30);
  EXPECT_EQ(service->counters().completed, 1);
}

TEST_F(ConfigReloadServiceFixture, IdempotencyKeyReplaysFirstOutcome) {
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-a");
  envelope.idempotency_key = "retry-1";
  ConfigReloadOutcome first = submit_and_drain(envelope);
  ASSERT_TRUE(first.ok());

  ConfigReloadEnvelope retry =
      make_envelope(document_with_fps(30), {}, "reload-b");
  retry.idempotency_key = "retry-1";
  ConfigReloadOutcome second = submit_and_drain(retry);
  ASSERT_TRUE(second.ok());
  EXPECT_EQ(second.id, "reload-b"); // replayed under its own envelope id
  EXPECT_EQ(second.result->at("generation"), first.result->at("generation"));
  EXPECT_EQ(target->generation(), 8); // not re-executed
}

TEST_F(ConfigReloadServiceFixture, IdempotencyKeyConflictIsValidationFailure) {
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-a");
  envelope.idempotency_key = "retry-1";
  ConfigReloadOutcome first = submit_and_drain(envelope);
  ASSERT_TRUE(first.ok());

  ConfigReloadEnvelope different =
      make_envelope(document_with_fps(90), {}, "reload-b");
  different.idempotency_key = "retry-1";
  ConfigReloadOutcome second = submit_and_drain(different);
  ASSERT_FALSE(second.ok());
  EXPECT_EQ(second.error->code, "validation.failed");
}

TEST_F(ConfigReloadServiceFixture, QueueBackpressureRejectsWithoutRetention) {
  queue.set_shutdown_admission(true); // lanes 1-4 rejected
  ConfigReloadOutcome delivered;
  const bool accepted = service->submit(
      envelope_document(make_envelope(document_with_fps(30))),
      [&](ConfigReloadOutcome outcome) { delivered = std::move(outcome); });
  queue.set_shutdown_admission(false);
  EXPECT_FALSE(accepted);
  EXPECT_EQ(service->counters().rejected, 1);
  queue.drain(4096);
  EXPECT_EQ(target->generation(), 7);
}

TEST_F(ConfigReloadServiceFixture, CloseCancelsParkedConsentExhaustively) {
  sessions.connect("ses-1", SessionAdapter::Mcp,
                   {"agent", "1.0", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("ses-1", "trace-auth-ses-1");
  sessions.activate("ses-1", {"2026-07-28"}, {}, "trace-active-ses-1");
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-1", "ses-1");
  ConfigReloadOutcome first;
  service->submit(
      envelope_document(envelope),
      [&](ConfigReloadOutcome outcome) { first = std::move(outcome); });
  ASSERT_FALSE(first.ok());
  EXPECT_EQ(first.error->code, "consent.required");
  service->close();
  queue.drain(4096);
  const auto approval = approvals.find("reload-1");
  ASSERT_TRUE(approval.has_value());
  EXPECT_EQ(approval->state, ApprovalState::Withdrawn);
}

// --- consent routing (D7, S3) ---

TEST_F(ConfigReloadServiceFixture,
       ExternalSessionRoutesThroughApprovalOverlay) {
  sessions.connect("ses-1", SessionAdapter::Mcp,
                   {"agent", "1.0", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("ses-1", "trace-auth-ses-1");
  sessions.activate("ses-1", {"2026-07-28"}, {}, "trace-active-ses-1");
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-1", "ses-1");
  ConfigReloadOutcome first;
  service->submit(
      envelope_document(envelope),
      [&](ConfigReloadOutcome outcome) { first = std::move(outcome); });
  ASSERT_FALSE(first.ok());
  EXPECT_EQ(first.error->code, "consent.required");
  EXPECT_TRUE(target->events().empty());

  const auto approval = approvals.find("reload-1");
  ASSERT_TRUE(approval.has_value());
  EXPECT_EQ(approval->request.capability, "config.reload");
  EXPECT_EQ(approval->request.risk, ApprovalRisk::High);
  EXPECT_EQ(approval->request.trace_id, "trace-reload-1");
  // The delta summary carries paths and classifications only.
  const nlohmann::json &summary = approval->request.arguments["deltaSummary"];
  ASSERT_TRUE(summary.is_array());
  ASSERT_FALSE(summary.empty());
  bool saw_change = false;
  for (const auto &entry : summary) {
    if (entry.contains("path") && entry.at("path") == "settings.target_fps") {
      saw_change = true;
      EXPECT_EQ(entry.at("classification"), "live-safe");
      EXPECT_FALSE(entry.contains("detail"));
      EXPECT_FALSE(entry.contains("value"));
    }
  }
  EXPECT_TRUE(saw_change);
  EXPECT_EQ(service->counters().consent_required, 1);

  approvals.decide_operator("reload-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  queue.drain(4096);
  EXPECT_EQ(target->document()["settings"]["target_fps"], 30);
  const ConfigReloadServiceCounters counters = service->counters();
  EXPECT_EQ(counters.consent_resumed, 1);
  EXPECT_EQ(counters.completed, 1);
}

TEST_F(ConfigReloadServiceFixture, ConsentDenialLeavesInstanceUntouched) {
  sessions.connect("ses-1", SessionAdapter::Mcp,
                   {"agent", "1.0", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("ses-1", "trace-auth-ses-1");
  sessions.activate("ses-1", {"2026-07-28"}, {}, "trace-active-ses-1");
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-1", "ses-1");
  std::vector<ConfigReloadOutcome> deliveries;
  service->submit(envelope_document(envelope),
                  [&](ConfigReloadOutcome outcome) {
                    deliveries.push_back(std::move(outcome));
                  });
  ASSERT_EQ(deliveries.size(), 1);
  EXPECT_EQ(deliveries[0].error->code, "consent.required");
  // The parked completion receives the final consent-denied outcome.
  approvals.decide_operator("reload-1", ApprovalVerdict::Deny, std::nullopt);
  queue.drain(4096);
  ASSERT_EQ(deliveries.size(), 2);
  ASSERT_FALSE(deliveries[1].ok());
  EXPECT_EQ(deliveries[1].error->code, "consent.denied");
  EXPECT_EQ(target->document()["settings"]["target_fps"], 60);
  EXPECT_EQ(service->counters().consent_denied, 1);
  EXPECT_EQ(service->counters().completed, 0);
}

TEST_F(ConfigReloadServiceFixture, ExternalSessionDeniedFailsClosed) {
  sessions.connect("ses-1", SessionAdapter::Mcp,
                   {"agent", "1.0", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("ses-1", "trace-auth-ses-1");
  sessions.activate("ses-1", {"2026-07-28"}, {}, "trace-active-ses-1");
  authorizer_impl = [](const ConfigReloadEnvelope &) {
    return ConfigReloadAuthority::Denied;
  };
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-1", "ses-1");
  ConfigReloadOutcome delivered;
  const bool accepted = service->submit(
      envelope_document(envelope),
      [&](ConfigReloadOutcome outcome) { delivered = std::move(outcome); });
  EXPECT_TRUE(accepted);
  queue.drain(4096);
  ASSERT_FALSE(delivered.ok());
  EXPECT_EQ(delivered.error->code, "capability.denied");
  EXPECT_TRUE(target->events().empty());
  EXPECT_EQ(service->counters().denied, 1);
}

TEST_F(ConfigReloadServiceFixture, InactiveSessionIsRejected) {
  sessions.connect("ses-1", SessionAdapter::Mcp,
                   {"agent", "1.0", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("ses-1", "trace-auth-ses-1");
  sessions.activate("ses-1", {"2026-07-28"}, {}, "trace-active-ses-1");
  sessions.pause("ses-1", "trace-pause", "operator paused");
  ConfigReloadEnvelope envelope =
      make_envelope(document_with_fps(30), {}, "reload-1", "ses-1");
  ConfigReloadOutcome delivered;
  service->submit(
      envelope_document(envelope),
      [&](ConfigReloadOutcome outcome) { delivered = std::move(outcome); });
  ASSERT_FALSE(delivered.ok());
  EXPECT_EQ(delivered.error->code, "session.not-active");
  EXPECT_TRUE(target->events().empty());
}

// --- audit correlation (D7) ---

TEST_F(ConfigReloadServiceFixture, AuditRecordsCorrelateByTraceId) {
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  (void)submit_and_drain(envelope);
  const std::vector<AuditRecord> records = audit.records();
  ASSERT_GE(records.size(), 4u);
  bool saw_invoke = false;
  bool saw_granted = false;
  bool saw_result = false;
  for (const AuditRecord &record : records) {
    EXPECT_EQ(record.trace_id, "trace-reload-1");
    EXPECT_EQ(record.operation, "config.reload");
    EXPECT_EQ(record.target, "avui://app/demo");
    // The digest commits to the payload; the payload itself is never
    // stored (redaction before retention, D7).
    EXPECT_EQ(record.payload_digest.size(), 71);
    EXPECT_EQ(record.payload_digest.rfind("sha256:", 0), 0);
    if (record.event == "operation.invoke") {
      saw_invoke = true;
      EXPECT_EQ(record.status, "pending");
    } else if (record.event == "capability.check") {
      if (record.capability_check.has_value() &&
          record.capability_check->result == "granted") {
        saw_granted = true;
        EXPECT_EQ(record.capability_check->grant, "config.reload");
      }
    } else if (record.event == "operation.result") {
      saw_result = true;
      EXPECT_EQ(record.status, "succeeded");
    }
  }
  EXPECT_TRUE(saw_invoke);
  // The engine checks authority at admission and again on the writer: at
  // least two granted capability checks for one applied reload (D7).
  EXPECT_TRUE(saw_granted);
  EXPECT_TRUE(saw_result);
}

// --- capability truth (invariant 7) ---

TEST(ConfigReloadCapability, AdvertisableOnceCatalogEntryLands) {
  // I02 appended the shared catalog entry; the gate must now see it.
  EXPECT_TRUE(config_reload_advertisable(operation_catalog()));
  const nlohmann::json entry = config_reload_catalog_entry();
  // The producer emits exactly the shared `avui.control.operations/v1`
  // artifact descriptor (the closed shape both runtimes validate).
  EXPECT_EQ(entry, operation_catalog().to_json().at("operations").back());
  EXPECT_EQ(entry["name"], "config.reload");
  EXPECT_EQ(entry["sideEffect"], "S3");
  EXPECT_EQ(entry["requiredCapabilities"],
            nlohmann::json::array({"config.reload"}));
  EXPECT_EQ(entry["idempotent"], false);
  EXPECT_EQ(entry["timeout"]["defaultMs"], 60'000);
  EXPECT_EQ(entry["timeout"]["minMs"], 5'000);
  EXPECT_EQ(entry["timeout"]["maxMs"], 300'000);
  EXPECT_EQ(entry["cancellation"], "cooperative");
  EXPECT_EQ(entry["resultSchema"], "ConfigReloadResult");
}

// --- outcome shape ---

TEST(ConfigReloadOutcome, ValidatesExactResponseShape) {
  const ConfigReloadEnvelope envelope = make_envelope(document_with_fps(30));
  const ConfigReloadOutcome applied = ConfigReloadOutcome::success(
      envelope, nlohmann::json{{"generation", 8},
                               {"outcome", "applied"},
                               {"applied", nlohmann::json::array()},
                               {"rejected", nlohmann::json::array()},
                               {"diagnostics", nlohmann::json::array()}});
  const nlohmann::json wire = applied.to_json();
  ASSERT_EQ(wire.size(), 3);
  EXPECT_EQ(wire["id"], "reload-1");
  EXPECT_EQ(wire["traceId"], "trace-reload-1");
  EXPECT_TRUE(wire.contains("result"));
  EXPECT_FALSE(wire.contains("error"));

  ConfigReloadError denial;
  denial.code = "capability.denied";
  denial.category = "capability";
  denial.retryable = false;
  denial.message = "control session cannot reload this application";
  const ConfigReloadOutcome denied =
      ConfigReloadOutcome::failure(envelope, denial);
  const nlohmann::json denied_wire = denied.to_json();
  EXPECT_EQ(denied_wire["error"]["code"], "capability.denied");
  EXPECT_EQ(denied_wire["error"]["category"], "capability");
  const ControlOutcome bridged = denied.to_control_outcome();
  EXPECT_EQ(bridged.error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(bridged.id, "reload-1");
  EXPECT_EQ(bridged.trace_id, "trace-reload-1");
}

} // namespace
} // namespace avui::control
