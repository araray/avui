// Protocol recording/replay corpus parity tests (AVUI-CTL-025,
// AVUI-SER-025/026): every scenario document of
// tests/recording/protocol_corpus.json is reproduced byte-for-byte, decoded,
// replayed to its stated report, and every mutation is rejected or detected.
#include <gtest/gtest.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/recording.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::control::test {
namespace {

const std::filesystem::path kCorpusPath =
    std::filesystem::path(__FILE__).parent_path().parent_path().parent_path() /
    ".." / "tests" / "recording" / "protocol_corpus.json";

nlohmann::json load_corpus() {
  std::ifstream stream(kCorpusPath);
  EXPECT_TRUE(stream.good()) << "corpus missing at " << kCorpusPath;
  return nlohmann::json::parse(stream);
}

ClientIdentity identity_from(const nlohmann::json &document) {
  ClientIdentity identity;
  identity.name = document["name"].get<std::string>();
  identity.version = document["version"].get<std::string>();
  identity.transport = document["transport"].get<std::string>();
  identity.origin = document["origin"].get<std::string>();
  return identity;
}

ApprovalRisk risk_from(const std::string &value) {
  if (value == "moderate") {
    return ApprovalRisk::Moderate;
  }
  if (value == "high") {
    return ApprovalRisk::High;
  }
  return ApprovalRisk::Low;
}

ApprovalRecord approval_from(const nlohmann::json &step) {
  const auto &req = step["request"];
  const auto &rec = step["record"];
  ApprovalRequest request;
  request.identifier = req["identifier"].get<std::string>();
  request.capability = req["capability"].get<std::string>();
  request.operation = req["operation"].get<std::string>();
  request.target = req["target"].get<std::string>();
  request.arguments = req["arguments"];
  const auto &origin = req["origin"];
  request.origin.kind =
      origin["kind"] == "external"  ? ApprovalOriginKind::External
      : origin["kind"] == "session" ? ApprovalOriginKind::Session
                                    : ApprovalOriginKind::Local;
  request.origin.name = origin["name"].get<std::string>();
  request.origin.version = origin.value("version", "");
  request.origin.transport = origin.value("transport", "");
  request.origin.adapter = origin.value("adapter", "host");
  request.origin.transport_origin = origin.value("origin", "local");
  request.risk = risk_from(req["risk"].get<std::string>());
  request.trace_id = req["traceId"].get<std::string>();
  request.consequences = req["consequences"].get<std::string>();
  request.data_leaving = req.value("dataLeaving", false);
  request.session_id = req.value("sessionId", "");
  request.capability_resource = req.value("capabilityResource", "");

  ApprovalRecord record;
  record.request = request;
  record.address = "avui://app/demo/approval/" + request.identifier;
  const std::string state = rec["state"].get<std::string>();
  record.state = state == "DECIDED"     ? ApprovalState::Decided
                 : state == "TIMED_OUT" ? ApprovalState::TimedOut
                 : state == "WITHDRAWN" ? ApprovalState::Withdrawn
                                        : ApprovalState::Requested;
  if (rec.contains("verdict") && !rec["verdict"].is_null()) {
    record.verdict = rec["verdict"] == "allow" ? ApprovalVerdict::Allow
                                               : ApprovalVerdict::Deny;
  }
  if (rec.contains("scope") && !rec["scope"].is_null()) {
    const std::string scope = rec["scope"].get<std::string>();
    record.scope = scope == "once"      ? ApprovalScope::Once
                   : scope == "session" ? ApprovalScope::Session
                   : scope == "scoped"  ? ApprovalScope::Scoped
                                        : ApprovalScope::Remembered;
  }
  if (rec.contains("via") && !rec["via"].is_null()) {
    const std::string via = rec["via"].get<std::string>();
    record.via = via == "operator"          ? ApprovalVia::Operator
                 : via == "policy"          ? ApprovalVia::Policy
                 : via == "timeout-default" ? ApprovalVia::TimeoutDefault
                                            : ApprovalVia::Withdrawn;
  }
  record.created_ms = rec.value("createdMs", 0);
  record.updated_ms = rec.value("updatedMs", 0);
  return record;
}

ControlOutcome outcome_from(const nlohmann::json &document) {
  ControlOutcome outcome;
  outcome.id = document["id"].get<std::string>();
  outcome.trace_id = document["traceId"].get<std::string>();
  if (document.contains("result")) {
    outcome.result = document["result"];
    return outcome;
  }
  const auto &error = document["error"];
  const std::string code = error["code"].get<std::string>();
  static const std::map<std::string, ControlErrorCode> kCodes = {
      {"address.unresolvable", ControlErrorCode::AddressUnresolvable},
      {"capability.denied", ControlErrorCode::CapabilityDenied},
      {"consent.required", ControlErrorCode::ConsentRequired},
      {"consent.denied", ControlErrorCode::ConsentDenied},
      {"session.not-active", ControlErrorCode::SessionNotActive},
      {"operation.timeout", ControlErrorCode::OperationTimeout},
      {"operation.cancelled", ControlErrorCode::OperationCancelled},
      {"validation.failed", ControlErrorCode::ValidationFailed},
      {"envelope.unsupported-version", ControlErrorCode::UnsupportedVersion},
      {"action.stale", ControlErrorCode::ActionStale},
      {"config.reload.failed", ControlErrorCode::ConfigReloadFailed},
  };
  outcome.error = StructuredControlError{
      kCodes.at(code), error["category"].get<std::string>(),
      error["retryable"].get<bool>(), error["message"].get<std::string>(),
      std::nullopt};
  return outcome;
}

ProtocolRecorder recorder_for(const nlohmann::json &scenario) {
  const auto &header = scenario["header"];
  return ProtocolRecorder(
      header["application"].get<std::string>(),
      header["adapter"] == "ahp" ? SessionAdapter::Ahp : SessionAdapter::Mcp,
      header["sessionId"].get<std::string>(),
      identity_from(header["clientIdentity"]),
      header["negotiatedVersions"].get<std::vector<std::string>>(),
      scenario.value("maxBytes", 64u * 1024u * 1024u));
}

void record_steps(ProtocolRecorder &recorder, const nlohmann::json &scenario) {
  for (const auto &step : scenario["steps"]) {
    const std::string kind = step["capture"].get<std::string>();
    bool captured = false;
    if (kind == "request") {
      std::optional<nlohmann::json> protocol;
      if (step.contains("protocol")) {
        protocol = step["protocol"];
      }
      captured = recorder.capture_request(
          ControlEnvelope::from_json(step["envelope"]), protocol);
    } else if (kind == "result") {
      std::optional<nlohmann::json> protocol;
      if (step.contains("protocol")) {
        protocol = step["protocol"];
      }
      captured =
          recorder.capture_result(outcome_from(step["outcome"]), protocol);
    } else if (kind == "approval") {
      captured = recorder.capture_approval(approval_from(step));
    } else if (kind == "ahpSnapshot") {
      captured = recorder.capture_ahp_snapshot(step["snapshot"]);
    } else if (kind == "ahpAction") {
      captured = recorder.capture_ahp_action(step["channel"].get<std::string>(),
                                             step["action"]);
    } else if (kind == "ahpReconciliation") {
      captured = recorder.capture_ahp_reconciliation(
          step["channel"].get<std::string>(),
          step["channelSequence"].get<std::uint64_t>(),
          step["outcome"].get<std::string>(),
          step["traceId"].get<std::string>());
    } else {
      FAIL() << "unknown capture kind " << kind;
    }
    EXPECT_EQ(captured, step["captured"].get<bool>())
        << scenario["name"] << ":" << kind;
  }
}

// The corpus reducer: `increment` adds payload.by to state.count.
nlohmann::json counter_reducer(const nlohmann::json &state,
                               const nlohmann::json &action) {
  nlohmann::json next = state;
  next["count"] =
      state["count"].get<int>() + action["payload"]["by"].get<int>();
  return next;
}

// Recording-driven replay environment mirroring a faithful live adapter path.
class SyntheticHooks {
public:
  explicit SyntheticHooks(const LoadedProtocolRecording &recording)
      : recording_(recording) {}

  ReplayHooks hooks() {
    ReplayHooks hooks;
    hooks.submit = [this](const ControlEnvelope &envelope,
                          const ReplayHooks::Completion &completion) {
      return submit(envelope, completion);
    };
    hooks.drain = []() {};
    hooks.pending_approvals = [this]() {
      return parked_ ? std::vector<std::string>{"apr-live-1"}
                     : std::vector<std::string>{};
    };
    hooks.decide_approval = [this](const std::string &identifier,
                                   ApprovalVerdict verdict,
                                   std::optional<ApprovalScope> scope) {
      decide(identifier, verdict, scope);
    };
    hooks.cancel = [](const std::string &) {};
    bool needs_reducer = false;
    for (const auto &entry : recording_.ahp) {
      if (entry.kind == "action") {
        needs_reducer = true;
      }
    }
    if (needs_reducer) {
      hooks.ahp_reducer = counter_reducer;
    }
    return hooks;
  }

private:
  bool submit(const ControlEnvelope &envelope,
              const ReplayHooks::Completion &completion) {
    const ApprovalRecordEntry *approval = matching_approval(envelope);
    if (approval != nullptr) {
      used_approvals_.insert(approval->approval_id);
      parked_ = Parked{envelope.id, completion};
      ControlOutcome intermediate;
      intermediate.id = envelope.id;
      intermediate.trace_id = envelope.trace_id;
      intermediate.error = StructuredControlError{
          ControlErrorCode::ConsentRequired, "capability", true,
          "operator consent is required", std::nullopt};
      completion(intermediate);
      return true;
    }
    deliver(envelope, completion);
    return true;
  }

  void deliver(const ControlEnvelope &envelope,
               const ReplayHooks::Completion &completion) {
    for (const auto &entry : recording_.envelopes) {
      if (entry.direction == "result" &&
          entry.payload.value("id", "") == envelope.id) {
        completion(outcome_from(entry.payload));
        return;
      }
    }
    // Truncated tail: request captured, result not.
    ControlOutcome outcome;
    outcome.id = envelope.id;
    outcome.trace_id = envelope.trace_id;
    outcome.result = nlohmann::json::object();
    completion(outcome);
  }

  void decide(const std::string &, ApprovalVerdict verdict,
              std::optional<ApprovalScope>) {
    if (!parked_) {
      return;
    }
    Parked parked = *parked_;
    parked_ = std::nullopt;
    if (verdict == ApprovalVerdict::Allow) {
      for (const auto &entry : recording_.envelopes) {
        if (entry.direction == "result" &&
            entry.payload.value("id", "") == parked.request_id) {
          parked.completion(outcome_from(entry.payload));
          return;
        }
      }
      return;
    }
    ControlOutcome denied;
    denied.id = parked.request_id;
    denied.trace_id = "trc-" + parked.request_id;
    denied.error = StructuredControlError{
        ControlErrorCode::ConsentDenied, "capability", false,
        "operator denied the request", std::nullopt};
    parked.completion(denied);
  }

  const ApprovalRecordEntry *
  matching_approval(const ControlEnvelope &envelope) {
    for (const auto &entry : recording_.approvals) {
      if (entry.state == "DECIDED" && entry.operation == envelope.method &&
          entry.target == envelope.target &&
          used_approvals_.count(entry.approval_id) == 0) {
        return &entry;
      }
    }
    return nullptr;
  }

  struct Parked {
    std::string request_id;
    ReplayHooks::Completion completion;
  };

  const LoadedProtocolRecording &recording_;
  std::optional<Parked> parked_;
  std::set<std::string> used_approvals_;
};

std::string apply_mutation(nlohmann::json mutated,
                           const nlohmann::json &mutation) {
  const auto &op = mutation["op"];
  if (op.contains("swapEnvelopeEntries")) {
    const auto indices =
        op["swapEnvelopeEntries"].get<std::vector<std::size_t>>();
    auto &entries = mutated["streams"]["envelopes"];
    std::swap(entries[indices[0]], entries[indices[1]]);
  } else if (op.contains("setPath")) {
    nlohmann::json *node = &mutated;
    const auto &path = op["setPath"];
    for (std::size_t depth = 0; depth + 1 < path.size(); ++depth) {
      node = path[depth].is_number() ? &(*node)[path[depth].get<std::size_t>()]
                                     : &(*node)[path[depth].get<std::string>()];
    }
    if (path.back().is_number()) {
      (*node)[path.back().get<std::size_t>()] = op["value"];
    } else {
      (*node)[path.back().get<std::string>()] = op["value"];
    }
  } else if (op.contains("deletePath")) {
    nlohmann::json *node = &mutated;
    const auto &path = op["deletePath"];
    for (std::size_t depth = 0; depth + 1 < path.size(); ++depth) {
      node = path[depth].is_number() ? &(*node)[path[depth].get<std::size_t>()]
                                     : &(*node)[path[depth].get<std::string>()];
    }
    node->erase(path.back().get<std::string>());
  } else {
    ADD_FAILURE() << "unknown mutation op";
  }
  if (mutation["recomputeIntegrity"].get<bool>()) {
    nlohmann::json selected = mutated;
    selected.erase("integrity");
    mutated["integrity"]["digest"] =
        persistence::sha256_digest(selected.dump());
  }
  return mutated.dump() + "\n";
}

TEST(ProtocolRecordingCorpus, ScenariosReproduceByteForByte) {
  const nlohmann::json corpus = load_corpus();
  for (const auto &scenario : corpus["scenarios"]) {
    ProtocolRecorder recorder = recorder_for(scenario);
    record_steps(recorder, scenario);
    EXPECT_EQ(recorder.document().dump(), scenario["document"].dump())
        << "scenario " << scenario["name"] << " document drifted";
    EXPECT_EQ(recorder.truncated(), scenario["truncated"].get<bool>());
  }
}

TEST(ProtocolRecordingCorpus, ScenariosDecodeAndReplay) {
  const nlohmann::json corpus = load_corpus();
  for (const auto &scenario : corpus["scenarios"]) {
    const std::string payload = scenario["document"].dump() + "\n";
    const LoadedProtocolRecording recording =
        decode_protocol_recording(payload);
    SyntheticHooks synthetic(recording);
    const ProtocolReplayReport report =
        replay_protocol(recording, synthetic.hooks());
    const auto &expected = scenario["replay"];
    EXPECT_EQ(report.outcome, expected["outcome"].get<std::string>())
        << scenario["name"]
        << " divergences: " << nlohmann::json(report.divergences).dump();
    if (expected.contains("requestsReplayed")) {
      EXPECT_EQ(report.requests_replayed,
                expected["requestsReplayed"].get<int>())
          << scenario["name"];
      EXPECT_EQ(report.stubs_verified, expected["stubsVerified"].get<int>());
      EXPECT_EQ(report.approvals_resolved,
                expected["approvalsResolved"].get<int>());
      EXPECT_EQ(report.cancellations, expected["cancellations"].get<int>());
      EXPECT_EQ(report.ahp_actions, expected["ahpActions"].get<int>());
      EXPECT_EQ(report.ahp_snapshots_verified,
                expected["ahpSnapshotsVerified"].get<int>());
      EXPECT_EQ(report.ahp_state_digest.has_value(),
                expected["ahpStateDigestPresent"].get<bool>());
    }
    EXPECT_EQ(report.truncated, scenario["truncated"].get<bool>());
  }
}

TEST(ProtocolRecordingCorpus, MutationsAreRejectedOrDetected) {
  const nlohmann::json corpus = load_corpus();
  std::map<std::string, nlohmann::json> scenarios;
  for (const auto &scenario : corpus["scenarios"]) {
    scenarios.emplace(scenario["name"].get<std::string>(), scenario);
  }
  for (const auto &mutation : corpus["mutations"]) {
    const auto &scenario =
        scenarios.at(mutation["scenario"].get<std::string>());
    const std::string payload = apply_mutation(scenario["document"], mutation);
    if (mutation["expect"] == "invalid") {
      EXPECT_THROW(decode_protocol_recording(payload), ProtocolRecordingError)
          << mutation["name"];
    } else {
      const LoadedProtocolRecording recording =
          decode_protocol_recording(payload);
      const LoadedProtocolRecording pristine =
          decode_protocol_recording(scenario["document"].dump() + "\n");
      SyntheticHooks synthetic(pristine);
      const ProtocolReplayReport report =
          replay_protocol(recording, synthetic.hooks());
      EXPECT_EQ(report.outcome, "diverged") << mutation["name"];
    }
  }
}

TEST(ProtocolRecordingCorpus, SecretsAreNeverStored) {
  const nlohmann::json corpus = load_corpus();
  for (const auto &scenario : corpus["scenarios"]) {
    if (scenario["name"] != "secrets-redaction") {
      continue;
    }
    const std::string text = scenario["document"].dump();
    for (const auto &secret : scenario["secretsAbsent"]) {
      EXPECT_EQ(text.find(secret.get<std::string>()), std::string::npos)
          << "secret leaked: " << secret;
    }
    EXPECT_TRUE(scenario["document"]["redaction"]["applied"].get<bool>());
    const LoadedProtocolRecording recording =
        decode_protocol_recording(scenario["document"].dump() + "\n");
    EXPECT_TRUE(recording.redaction_applied);
    EXPECT_FALSE(recording.envelopes[0].redaction_fields.empty());
    EXPECT_EQ(recording.approvals[0].redaction_fields,
              std::vector<std::string>{"arguments.passphrase"});
  }
}

TEST(ProtocolRecording, MalformedArtifactsFailClosed) {
  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() / "avui-b04-protocol-recording";
  std::filesystem::create_directories(directory);
  const std::filesystem::path artifact = directory / "broken.json";
  {
    std::ofstream stream(artifact);
    stream << "{not json";
  }
  ReplayHooks hooks;
  hooks.submit = [](const ControlEnvelope &, const ReplayHooks::Completion &) {
    return false;
  };
  hooks.drain = []() {};
  hooks.pending_approvals = []() { return std::vector<std::string>{}; };
  hooks.decide_approval = [](const std::string &, ApprovalVerdict,
                             std::optional<ApprovalScope>) {};
  const ProtocolReplayReport report = replay_protocol_file(artifact, hooks);
  EXPECT_EQ(report.outcome, "invalid-recording");
  EXPECT_TRUE(report.reason.has_value());
  EXPECT_THROW(decode_protocol_recording("[]"), ProtocolRecordingError);
  EXPECT_THROW(
      decode_protocol_recording("{\"$schema\": \"avui.protocol-record/v1\"}"),
      ProtocolRecordingError);
  std::filesystem::remove_all(directory);
}

TEST(ProtocolRecording, FinalizePersistsAndReloadsVerified) {
  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() / "avui-b04-protocol-finalize";
  std::filesystem::create_directories(directory);
  ProtocolRecorder recorder("avui://app/demo", SessionAdapter::Mcp, "ses-1",
                            identity_from({{"name", "orchestrator-cli"},
                                           {"version", "0.4"},
                                           {"transport", "stdio"},
                                           {"origin", "same-user"}}),
                            {"2026-07-28"});
  const ControlEnvelope envelope =
      ControlEnvelope::from_json({{"envelope", "avui.control/v1"},
                                  {"id", "req-1"},
                                  {"method", "inspect"},
                                  {"target", "avui://app/demo"},
                                  {"arguments", nlohmann::json::object()},
                                  {"traceId", "trc-req-1"}});
  ASSERT_TRUE(recorder.capture_request(envelope));
  ControlOutcome outcome;
  outcome.id = "req-1";
  outcome.trace_id = "trc-req-1";
  outcome.result = nlohmann::json::object({{"summary", "ok"}});
  ASSERT_TRUE(recorder.capture_result(outcome));
  const LoadedProtocolRecording loaded =
      recorder.finalize(directory / "session.protocol.json");
  EXPECT_EQ(loaded.envelopes.size(), 2u);
  EXPECT_EQ(loaded.header.session_id, "ses-1");
  SyntheticHooks synthetic(loaded);
  const ProtocolReplayReport report =
      replay_protocol(loaded, synthetic.hooks());
  EXPECT_TRUE(report.ok());
  std::filesystem::remove_all(directory);
}

} // namespace
} // namespace avui::control::test
