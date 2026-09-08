// Per-session protocol recording and safe headless replay (AVUI-CTL-025,
// AVUI-SER-025/026). Mirrors python/avui/control/recording.py byte-for-byte.
#include <avui/control/recording.hpp>

#include <algorithm>
#include <cstdio>
#include <set>
#include <utility>

#include <avui/control/operation_catalog.hpp>
#include <avui/core/address.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaxTextBytes = 4'096;
constexpr std::size_t kMaxRedactionFields = 1'024;
constexpr std::size_t kMaxNegotiatedVersions = 64;

[[noreturn]] void fail(const std::string &message) {
  throw ProtocolRecordingError(message);
}

std::string canonical_bytes(const nlohmann::json &value) {
  // nlohmann object keys are ordered and dump() is compact UTF-8: this is
  // the exact canonical form the Python recorder emits.
  return value.dump();
}

std::string payload_digest(const nlohmann::json &payload) {
  return persistence::sha256_digest(canonical_bytes(payload));
}

std::string bounded_text(const nlohmann::json &value, const std::string &name,
                         bool empty = false) {
  if (!value.is_string()) {
    fail("protocol recording " + name + " must be bounded text");
  }
  const std::string text = value.get<std::string>();
  if ((text.empty() && !empty) || text.size() > kMaxTextBytes ||
      text.find('\0') != std::string::npos) {
    fail("protocol recording " + name + " must be bounded text");
  }
  return text;
}

const nlohmann::json &object_at(const nlohmann::json &value,
                                const std::string &name) {
  if (!value.is_object()) {
    fail("protocol recording " + name + " must be an object");
  }
  return value;
}

void exact_keys(const nlohmann::json &value,
                std::initializer_list<std::string_view> expected,
                const std::string &name) {
  std::set<std::string> actual;
  for (const auto &[key, unused] : value.items()) {
    (void)unused;
    actual.insert(key);
  }
  if (actual != std::set<std::string>(expected.begin(), expected.end())) {
    fail("protocol recording " + name + " has unknown or missing fields");
  }
}

std::uint64_t unsigned_at(const nlohmann::json &value,
                          const std::string &name) {
  if (value.is_number_unsigned()) {
    return value.get<std::uint64_t>();
  }
  if (value.is_number_integer() && value.get<std::int64_t>() >= 0) {
    return static_cast<std::uint64_t>(value.get<std::int64_t>());
  }
  fail("protocol recording " + name + " must be an unsigned integer");
}

bool valid_digest_spelling(const std::string &digest) {
  if (digest.size() != 71 || digest.substr(0, 7) != "sha256:") {
    return false;
  }
  return std::all_of(digest.begin() + 7, digest.end(), [](char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
  });
}

std::string validated_digest(const nlohmann::json &value) {
  const std::string digest = bounded_text(value, "payloadDigest");
  if (!valid_digest_spelling(digest)) {
    fail("protocol recording payloadDigest is invalid");
  }
  return digest;
}

std::vector<std::string> validated_redaction(const nlohmann::json &value) {
  const auto &section = object_at(value, "redaction");
  exact_keys(section, {"applied", "fields"}, "redaction");
  if (!section["applied"].is_boolean()) {
    fail("protocol recording redaction applied flag must be boolean");
  }
  const auto &fields = section["fields"];
  if (!fields.is_array() || fields.size() > kMaxRedactionFields) {
    fail("protocol recording redaction fields must be a bounded text list");
  }
  std::vector<std::string> output;
  for (const auto &field : fields) {
    if (!field.is_string()) {
      fail("protocol recording redaction fields must be a bounded text list");
    }
    output.push_back(field.get<std::string>());
  }
  if (section["applied"].get<bool>() != !output.empty()) {
    fail("protocol recording redaction fields are inconsistent");
  }
  return output;
}

void redacted_paths(const nlohmann::json &raw, const nlohmann::json &redacted,
                    const std::string &prefix, std::vector<std::string> &out) {
  if (raw.is_object() && redacted.is_object()) {
    for (const auto &[key, value] : raw.items()) {
      if (!redacted.contains(key)) {
        out.push_back(prefix + key);
        continue;
      }
      redacted_paths(value, redacted[key], prefix + key + ".", out);
    }
    return;
  }
  if (raw.is_array() && redacted.is_array()) {
    for (std::size_t index = 0; index < raw.size() && index < redacted.size();
         ++index) {
      redacted_paths(raw[index], redacted[index],
                     prefix + std::to_string(index) + ".", out);
    }
    return;
  }
  if (raw != redacted) {
    std::string path = prefix;
    if (!path.empty() && path.back() == '.') {
      path.pop_back();
    }
    out.push_back(std::move(path));
  }
}

std::string digest_document(const nlohmann::json &document) {
  nlohmann::json selected = document;
  selected.erase("integrity");
  return payload_digest(selected);
}

void validate_application_address(const std::string &application) {
  try {
    const Address parsed = parse(application);
    if (canonicalize(application) != application || !parsed.chain.empty()) {
      fail("protocol recording application must be a canonical app address");
    }
  } catch (const ProtocolRecordingError &) {
    throw;
  } catch (const std::exception &) {
    fail("protocol recording application must be a canonical app address");
  }
}

SessionAdapter adapter_from_string(const std::string &value) {
  if (value == "mcp") {
    return SessionAdapter::Mcp;
  }
  if (value == "ahp") {
    return SessionAdapter::Ahp;
  }
  if (value == "host") {
    return SessionAdapter::Host;
  }
  fail("protocol recording adapter is unknown");
}

std::optional<std::string> optional_string(const nlohmann::json &value) {
  if (value.is_null()) {
    return std::nullopt;
  }
  return value.get<std::string>();
}

bool closed_set_contains(std::string_view value,
                         std::initializer_list<std::string_view> set) {
  return std::any_of(set.begin(), set.end(),
                     [value](std::string_view item) { return item == value; });
}

} // namespace

nlohmann::json ProtocolRecordHeader::to_json() const {
  return {
      {"application", application},
      {"adapter", to_string(adapter)},
      {"sessionId", session_id},
      {"clientIdentity",
       {{"name", client_identity.name},
        {"version", client_identity.version},
        {"transport", client_identity.transport},
        {"origin", client_identity.origin}}},
      {"negotiatedVersions", negotiated_versions},
  };
}

ProtocolRecorder::ProtocolRecorder(std::string application,
                                   SessionAdapter adapter,
                                   std::string session_id,
                                   ClientIdentity client_identity,
                                   std::vector<std::string> negotiated_versions,
                                   std::size_t max_bytes,
                                   data::RedactionPolicy redaction_policy)
    : redactor_(std::move(redaction_policy)), max_bytes_(max_bytes) {
  if (application.empty() || application.size() > kMaxTextBytes) {
    fail("protocol recording application must be a canonical app address");
  }
  validate_application_address(application);
  if (session_id.empty() || session_id.size() > kMaxTextBytes ||
      session_id.find('\0') != std::string::npos) {
    fail("protocol recording session id must be bounded text");
  }
  client_identity.validate();
  if (negotiated_versions.size() > kMaxNegotiatedVersions) {
    fail("protocol recording negotiated versions must be bounded text");
  }
  for (const auto &version : negotiated_versions) {
    if (version.empty() || version.size() > 128 ||
        version.find('\0') != std::string::npos) {
      fail("protocol recording negotiated versions must be bounded text");
    }
  }
  if (max_bytes < kMinimumMaxProtocolRecordBytes ||
      max_bytes > kAbsoluteMaxProtocolRecordBytes) {
    throw std::invalid_argument(
        "protocol recording max_bytes is outside supported bounds");
  }
  header_.application = std::move(application);
  header_.adapter = adapter;
  header_.session_id = std::move(session_id);
  header_.client_identity = std::move(client_identity);
  header_.negotiated_versions = std::move(negotiated_versions);
  size_bytes_ = canonical_bytes(document_with_digest(std::nullopt)).size() + 1;
  if (size_bytes_ > max_bytes_) {
    fail("protocol recording size bound cannot hold its metadata");
  }
}

nlohmann::json ProtocolRecorder::document_with_digest(
    std::optional<std::string> digest) const {
  return {
      {"$schema", kProtocolRecordSchema},
      {"header", header_.to_json()},
      {"streams",
       {{"envelopes", envelopes_}, {"approvals", approvals_}, {"ahp", ahp_}}},
      {"redaction",
       {{"applied", redaction_applied_}, {"policy", "default-redact"}}},
      {"truncation",
       {{"truncated", truncated_},
        {"reason",
         truncated_ ? nlohmann::json("size-limit") : nlohmann::json(nullptr)},
        {"sizeLimit", max_bytes_}}},
      {"integrity",
       {{"algorithm", "sha256"},
        {"digest",
         digest.value_or(std::string("sha256:") + std::string(64, '0'))}}},
  };
}

bool ProtocolRecorder::capture(std::string_view stream,
                               const nlohmann::json &payload,
                               const EntryProjection &project) {
  if (finalized_) {
    fail("cannot capture after protocol recording finalization");
  }
  if (truncated_) {
    return false;
  }
  if (!payload.is_object()) {
    fail("protocol recording payload must be an object");
  }
  const std::string digest = payload_digest(payload);
  nlohmann::json redacted = payload;
  redactor_.redact(redacted);
  std::vector<std::string> paths;
  redacted_paths(payload, redacted, "", paths);
  std::sort(paths.begin(), paths.end());
  if (!paths.empty()) {
    redaction_applied_ = true;
  }
  ++next_sequence_;
  nlohmann::json entry = project(redacted);
  entry["sequence"] = next_sequence_;
  entry["redaction"] = {{"applied", !paths.empty()}, {"fields", paths}};
  entry["payloadDigest"] = digest;

  std::vector<nlohmann::json> *entries = nullptr;
  if (stream == "envelopes") {
    entries = &envelopes_;
  } else if (stream == "approvals") {
    entries = &approvals_;
  } else {
    entries = &ahp_;
  }
  const std::size_t delta =
      canonical_bytes(entry).size() + (entries->empty() ? 0 : 1);
  if (size_bytes_ + delta > max_bytes_) {
    truncated_ = true;
    return false;
  }
  entries->push_back(std::move(entry));
  size_bytes_ += delta;
  return true;
}

bool ProtocolRecorder::capture_request(const ControlEnvelope &envelope,
                                       std::optional<nlohmann::json> protocol) {
  nlohmann::json payload = {{"envelope", envelope.to_json()}};
  if (protocol) {
    if (!protocol->is_object()) {
      fail("protocol recording protocol metadata must be an object");
    }
    payload["protocol"] = *protocol;
  }
  return capture("envelopes", payload, [](const nlohmann::json &redacted) {
    nlohmann::json entry = {{"direction", "request"},
                            {"payload", redacted["envelope"]}};
    if (redacted.contains("protocol")) {
      entry["protocol"] = redacted["protocol"];
    }
    return entry;
  });
}

bool ProtocolRecorder::capture_result(const ControlOutcome &outcome,
                                      std::optional<nlohmann::json> protocol) {
  outcome.validate();
  nlohmann::json payload = {{"outcome", outcome.to_json()}};
  if (protocol) {
    if (!protocol->is_object()) {
      fail("protocol recording protocol metadata must be an object");
    }
    payload["protocol"] = *protocol;
  }
  return capture("envelopes", payload, [](const nlohmann::json &redacted) {
    nlohmann::json entry = {{"direction", "result"},
                            {"payload", redacted["outcome"]}};
    if (redacted.contains("protocol")) {
      entry["protocol"] = redacted["protocol"];
    }
    return entry;
  });
}

bool ProtocolRecorder::capture_approval(const ApprovalRecord &record) {
  record.request.validate();
  if (!record.terminal()) {
    fail("protocol recording approvals capture terminal records only");
  }
  const nlohmann::json payload = {
      {"approvalId", record.request.identifier},
      {"operation", record.request.operation},
      {"target", record.request.target},
      {"risk", to_string(record.request.risk)},
      {"state", to_string(record.state)},
      {"verdict", record.verdict ? nlohmann::json(to_string(*record.verdict))
                                 : nlohmann::json(nullptr)},
      {"scope", record.scope ? nlohmann::json(to_string(*record.scope))
                             : nlohmann::json(nullptr)},
      {"via", record.via ? nlohmann::json(to_string(*record.via))
                         : nlohmann::json(nullptr)},
      {"arguments", record.request.arguments},
  };
  return capture("approvals", payload, [](const nlohmann::json &redacted) {
    return nlohmann::json{
        {"approvalId", redacted["approvalId"]},
        {"operation", redacted["operation"]},
        {"target", redacted["target"]},
        {"risk", redacted["risk"]},
        {"state", redacted["state"]},
        {"verdict", redacted["verdict"]},
        {"scope", redacted["scope"]},
        {"via", redacted["via"]},
        {"arguments", redacted["arguments"]},
    };
  });
}

bool ProtocolRecorder::capture_ahp_snapshot(nlohmann::json snapshot) {
  if (!snapshot.is_object() || !snapshot.value("channel", "").size() ||
      !snapshot.contains("sequence") || !snapshot["sequence"].is_number() ||
      !snapshot.contains("state") || !snapshot["state"].is_object()) {
    fail("protocol recording AHP snapshot payload is incomplete");
  }
  return capture("ahp", snapshot, [](const nlohmann::json &redacted) {
    return nlohmann::json{
        {"kind", "snapshot"},
        {"channel", redacted["channel"]},
        {"channelSequence", redacted["sequence"]},
        {"state", redacted["state"]},
        {"action", nullptr},
        {"outcome", nullptr},
        {"traceId", nullptr},
    };
  });
}

bool ProtocolRecorder::capture_ahp_action(std::string channel,
                                          nlohmann::json accepted) {
  if (channel.empty() || channel.size() > kMaxTextBytes) {
    fail("protocol recording AHP channel must be bounded text");
  }
  if (!accepted.is_object() || !accepted.contains("sequence") ||
      !accepted["sequence"].is_number() || !accepted.contains("action") ||
      !accepted["action"].is_object() ||
      !accepted["action"].contains("origin") ||
      !accepted["action"]["origin"].is_object() ||
      !accepted["action"].contains("kind") ||
      !accepted["action"]["kind"].is_string() ||
      !accepted["action"].contains("payload") ||
      !accepted["action"]["payload"].is_object()) {
    fail("protocol recording AHP action payload is incomplete");
  }
  return capture(
      "ahp", accepted,
      [channel = std::move(channel)](const nlohmann::json &redacted) {
        return nlohmann::json{
            {"kind", "action"},
            {"channel", channel},
            {"channelSequence", redacted["sequence"]},
            {"state", nullptr},
            {"action", redacted["action"]},
            {"outcome", nullptr},
            {"traceId", nullptr},
        };
      });
}

bool ProtocolRecorder::capture_ahp_reconciliation(
    std::string channel, std::uint64_t channel_sequence, std::string outcome,
    std::string trace_id) {
  if (channel.empty() || channel.size() > kMaxTextBytes) {
    fail("protocol recording AHP channel must be bounded text");
  }
  if (!closed_set_contains(outcome,
                           {"accepted", "duplicate", "stale", "rejected"})) {
    fail("protocol recording AHP reconciliation outcome is unknown");
  }
  if (trace_id.empty() || trace_id.size() > kMaxTextBytes) {
    fail("protocol recording AHP trace id must be bounded text");
  }
  const nlohmann::json payload = {
      {"channel", channel},
      {"channelSequence", channel_sequence},
      {"outcome", outcome},
      {"traceId", trace_id},
  };
  return capture("ahp", payload, [](const nlohmann::json &redacted) {
    return nlohmann::json{
        {"kind", "reconciliation"},
        {"channel", redacted["channel"]},
        {"channelSequence", redacted["channelSequence"]},
        {"state", nullptr},
        {"action", nullptr},
        {"outcome", redacted["outcome"]},
        {"traceId", redacted["traceId"]},
    };
  });
}

nlohmann::json ProtocolRecorder::document() const {
  const nlohmann::json skeleton = document_with_digest(std::nullopt);
  return document_with_digest(digest_document(skeleton));
}

std::string ProtocolRecorder::to_bytes() const {
  return canonical_bytes(document()) + "\n";
}

LoadedProtocolRecording
ProtocolRecorder::finalize(const std::filesystem::path &path) {
  if (finalized_) {
    fail("protocol recording was already finalized");
  }
  std::error_code ec;
  std::filesystem::create_directories(path.parent_path(), ec);
  const std::string encoded = to_bytes();
  const std::filesystem::path temporary =
      path.parent_path() / ("." + path.filename().string() + ".tmp");
  {
    FILE *stream = std::fopen(temporary.string().c_str(), "wb");
    if (stream == nullptr) {
      throw ProtocolRecordingError("cannot write protocol recording");
    }
    const std::size_t written =
        std::fwrite(encoded.data(), 1, encoded.size(), stream);
    if (written != encoded.size() || std::fflush(stream) != 0 ||
        std::fclose(stream) != 0) {
      std::fclose(stream);
      std::filesystem::remove(temporary, ec);
      throw ProtocolRecordingError("cannot write protocol recording");
    }
  }
#ifndef _WIN32
  std::filesystem::permissions(temporary,
                               std::filesystem::perms::owner_read |
                                   std::filesystem::perms::owner_write,
                               ec);
#endif
  std::filesystem::rename(temporary, path, ec);
  if (ec) {
    std::filesystem::remove(temporary, ec);
    throw ProtocolRecordingError("cannot write protocol recording");
  }
  finalized_ = true;
  return load_protocol_recording(path, max_bytes_);
}

// ---
// Decoding and validation.
// ---

namespace {

ProtocolRecordHeader decode_header(const nlohmann::json &value) {
  const auto &header = object_at(value, "header");
  exact_keys(header,
             {"application", "adapter", "sessionId", "clientIdentity",
              "negotiatedVersions"},
             "header");
  ProtocolRecordHeader output;
  output.application = bounded_text(header["application"], "application");
  validate_application_address(output.application);
  output.adapter =
      adapter_from_string(bounded_text(header["adapter"], "adapter"));
  output.session_id = bounded_text(header["sessionId"], "session id");
  const auto &identity = object_at(header["clientIdentity"], "clientIdentity");
  exact_keys(identity, {"name", "version", "transport", "origin"},
             "clientIdentity");
  output.client_identity.name = bounded_text(identity["name"], "client name");
  output.client_identity.version =
      bounded_text(identity["version"], "client version");
  output.client_identity.transport =
      bounded_text(identity["transport"], "client transport");
  output.client_identity.origin =
      bounded_text(identity["origin"], "client origin");
  output.client_identity.validate();
  const auto &versions = header["negotiatedVersions"];
  if (!versions.is_array() || versions.size() > kMaxNegotiatedVersions) {
    fail("protocol recording negotiated versions must be a bounded text list");
  }
  for (const auto &version : versions) {
    output.negotiated_versions.push_back(
        bounded_text(version, "negotiated version"));
  }
  return output;
}

EnvelopeRecord decode_envelope_entry(const nlohmann::json &value) {
  const auto &entry = object_at(value, "envelope entry");
  for (const auto &[key, unused] : entry.items()) {
    (void)unused;
    if (!closed_set_contains(key, {"sequence", "direction", "payload",
                                   "protocol", "redaction", "payloadDigest"})) {
      fail("protocol recording envelope entry has unknown fields");
    }
  }
  for (const char *required :
       {"sequence", "direction", "payload", "redaction", "payloadDigest"}) {
    if (!entry.contains(required)) {
      fail("protocol recording envelope entry has unknown or missing fields");
    }
  }
  EnvelopeRecord output;
  output.sequence = unsigned_at(entry["sequence"], "envelope sequence");
  output.direction = bounded_text(entry["direction"], "envelope direction");
  if (output.direction != "request" && output.direction != "result") {
    fail("protocol recording envelope direction is unknown");
  }
  output.payload = object_at(entry["payload"], "envelope payload");
  if (entry.contains("protocol")) {
    output.protocol = object_at(entry["protocol"], "protocol metadata");
  }
  output.redaction_fields = validated_redaction(entry["redaction"]);
  output.payload_digest = validated_digest(entry["payloadDigest"]);
  return output;
}

ApprovalRecordEntry decode_approval_entry(const nlohmann::json &value) {
  const auto &entry = object_at(value, "approval entry");
  exact_keys(entry,
             {"sequence", "approvalId", "operation", "target", "risk", "state",
              "verdict", "scope", "via", "arguments", "redaction",
              "payloadDigest"},
             "approval entry");
  ApprovalRecordEntry output;
  output.sequence = unsigned_at(entry["sequence"], "approval sequence");
  output.approval_id = bounded_text(entry["approvalId"], "approval id");
  output.operation = bounded_text(entry["operation"], "approval operation");
  output.target = bounded_text(entry["target"], "approval target");
  output.risk = bounded_text(entry["risk"], "approval risk");
  if (!closed_set_contains(output.risk, {"low", "moderate", "high"})) {
    fail("protocol recording approval risk is unknown");
  }
  output.state = bounded_text(entry["state"], "approval state");
  if (!closed_set_contains(output.state, {"REQUESTED", "PRESENTED", "DECIDED",
                                          "TIMED_OUT", "WITHDRAWN"})) {
    fail("protocol recording approval state is unknown");
  }
  output.verdict = optional_string(entry["verdict"]);
  if (output.verdict &&
      !closed_set_contains(*output.verdict, {"allow", "deny"})) {
    fail("protocol recording approval verdict is unknown");
  }
  output.scope = optional_string(entry["scope"]);
  if (output.scope &&
      !closed_set_contains(*output.scope,
                           {"once", "session", "scoped", "remembered"})) {
    fail("protocol recording approval scope is unknown");
  }
  output.via = optional_string(entry["via"]);
  if (output.via &&
      !closed_set_contains(*output.via, {"policy", "operator",
                                         "timeout-default", "withdrawn"})) {
    fail("protocol recording approval via is unknown");
  }
  output.arguments = object_at(entry["arguments"], "approval arguments");
  output.redaction_fields = validated_redaction(entry["redaction"]);
  output.payload_digest = validated_digest(entry["payloadDigest"]);
  return output;
}

AhpRecordEntry decode_ahp_entry(const nlohmann::json &value) {
  const auto &entry = object_at(value, "AHP entry");
  exact_keys(entry,
             {"sequence", "kind", "channel", "channelSequence", "state",
              "action", "outcome", "traceId", "redaction", "payloadDigest"},
             "AHP entry");
  AhpRecordEntry output;
  output.sequence = unsigned_at(entry["sequence"], "AHP sequence");
  output.kind = bounded_text(entry["kind"], "AHP kind");
  if (!closed_set_contains(output.kind,
                           {"snapshot", "action", "reconciliation"})) {
    fail("protocol recording AHP kind is unknown");
  }
  output.channel = bounded_text(entry["channel"], "AHP channel");
  output.channel_sequence =
      unsigned_at(entry["channelSequence"], "AHP channel sequence");
  if (!entry["state"].is_null()) {
    output.state = object_at(entry["state"], "AHP state");
  }
  if (!entry["action"].is_null()) {
    output.action = object_at(entry["action"], "AHP action");
  }
  output.outcome = optional_string(entry["outcome"]);
  output.trace_id = optional_string(entry["traceId"]);
  if (output.kind == "snapshot") {
    if (!output.state || output.action || output.outcome) {
      fail("protocol recording AHP snapshot is inconsistent");
    }
  } else if (output.kind == "action") {
    if (output.state || !output.action || output.outcome) {
      fail("protocol recording AHP action is inconsistent");
    }
  } else {
    if (output.state || output.action || !output.outcome ||
        !closed_set_contains(*output.outcome,
                             {"accepted", "duplicate", "stale", "rejected"}) ||
        !output.trace_id) {
      fail("protocol recording AHP reconciliation is inconsistent");
    }
  }
  output.redaction_fields = validated_redaction(entry["redaction"]);
  output.payload_digest = validated_digest(entry["payloadDigest"]);
  return output;
}

template <typename Entry>
void ordered_unique(const std::vector<Entry> &entries,
                    const std::string &name) {
  for (std::size_t index = 1; index < entries.size(); ++index) {
    if (entries[index].sequence <= entries[index - 1].sequence) {
      fail("protocol recording " + name +
           " sequence is not strictly increasing");
    }
  }
}

} // namespace

LoadedProtocolRecording decode_protocol_recording(std::string_view payload) {
  if (payload.size() > kAbsoluteMaxProtocolRecordBytes) {
    fail("protocol recording exceeds the absolute read bound");
  }
  nlohmann::json document;
  try {
    document = nlohmann::json::parse(payload);
  } catch (const nlohmann::json::exception &error) {
    throw ProtocolRecordingError(
        std::string("protocol recording is not valid JSON: ") + error.what());
  }
  object_at(document, "envelope");
  exact_keys(
      document,
      {"$schema", "header", "streams", "redaction", "truncation", "integrity"},
      "envelope");
  if (document["$schema"].get<std::string>() != kProtocolRecordSchema) {
    fail("protocol recording schema must be 'avui.protocol-record/v1'");
  }
  const auto &integrity = object_at(document["integrity"], "integrity");
  exact_keys(integrity, {"algorithm", "digest"}, "integrity");
  if (integrity["algorithm"].get<std::string>() != "sha256") {
    fail("protocol recording integrity algorithm is unsupported");
  }
  const std::string digest = validated_digest(integrity["digest"]);
  if (digest != digest_document(document)) {
    fail("protocol recording integrity digest does not match its content");
  }

  LoadedProtocolRecording output;
  output.header = decode_header(document["header"]);

  const auto &redaction = object_at(document["redaction"], "redaction policy");
  exact_keys(redaction, {"applied", "policy"}, "redaction policy");
  if (!redaction["applied"].is_boolean()) {
    fail("protocol recording redaction applied flag must be boolean");
  }
  output.redaction_applied = redaction["applied"].get<bool>();
  if (redaction["policy"].get<std::string>() != "default-redact") {
    fail("protocol recording redaction policy is unsupported");
  }

  const auto &truncation = object_at(document["truncation"], "truncation");
  exact_keys(truncation, {"truncated", "reason", "sizeLimit"}, "truncation");
  if (!truncation["truncated"].is_boolean()) {
    fail("protocol recording truncated flag must be boolean");
  }
  output.truncated = truncation["truncated"].get<bool>();
  const bool reason_ok = output.truncated ? truncation["reason"] == "size-limit"
                                          : truncation["reason"].is_null();
  if (!reason_ok) {
    fail("protocol recording truncation reason is inconsistent");
  }
  const std::uint64_t size_limit =
      unsigned_at(truncation["sizeLimit"], "size limit");
  if (size_limit < kMinimumMaxProtocolRecordBytes ||
      size_limit > kAbsoluteMaxProtocolRecordBytes) {
    fail("protocol recording size limit is outside supported bounds");
  }
  output.size_limit = static_cast<std::size_t>(size_limit);
  if (payload.size() > output.size_limit) {
    fail("protocol recording exceeds its declared size limit");
  }

  const auto &streams = object_at(document["streams"], "streams");
  exact_keys(streams, {"envelopes", "approvals", "ahp"}, "streams");
  for (const char *name : {"envelopes", "approvals", "ahp"}) {
    if (!streams[name].is_array()) {
      fail(std::string("protocol recording stream '") + name +
           "' must be an array");
    }
  }
  for (const auto &item : streams["envelopes"]) {
    output.envelopes.push_back(decode_envelope_entry(item));
  }
  for (const auto &item : streams["approvals"]) {
    output.approvals.push_back(decode_approval_entry(item));
  }
  for (const auto &item : streams["ahp"]) {
    output.ahp.push_back(decode_ahp_entry(item));
  }
  ordered_unique(output.envelopes, "envelopes");
  ordered_unique(output.approvals, "approvals");
  ordered_unique(output.ahp, "ahp");
  std::set<std::uint64_t> sequences;
  const auto collect = [&sequences](std::uint64_t sequence) {
    if (!sequences.insert(sequence).second) {
      fail("protocol recording sequences must be unique across streams");
    }
  };
  for (const auto &entry : output.envelopes) {
    collect(entry.sequence);
  }
  for (const auto &entry : output.approvals) {
    collect(entry.sequence);
  }
  for (const auto &entry : output.ahp) {
    collect(entry.sequence);
  }
  output.size_bytes = payload.size();
  output.integrity_digest = digest;
  return output;
}

LoadedProtocolRecording
load_protocol_recording(const std::filesystem::path &path,
                        std::size_t max_bytes) {
  if (max_bytes < kMinimumMaxProtocolRecordBytes ||
      max_bytes > kAbsoluteMaxProtocolRecordBytes) {
    throw std::invalid_argument("protocol recording read bound is invalid");
  }
  std::error_code ec;
  const auto size = std::filesystem::file_size(path, ec);
  if (ec) {
    throw ProtocolRecordingError("cannot read protocol recording");
  }
  if (size > max_bytes) {
    throw ProtocolRecordingError(
        "protocol recording exceeds the configured read bound");
  }
  FILE *stream = std::fopen(path.string().c_str(), "rb");
  if (stream == nullptr) {
    throw ProtocolRecordingError("cannot read protocol recording");
  }
  std::string payload(size, '\0');
  const std::size_t read = std::fread(payload.data(), 1, size, stream);
  std::fclose(stream);
  if (read != size) {
    throw ProtocolRecordingError("cannot read protocol recording");
  }
output_path_note:
  LoadedProtocolRecording loaded = decode_protocol_recording(payload);
  loaded.path = path;
  return loaded;
}

// ---
// Safe headless replay (AVUI-CTL-025, AVUI-SER-026).
// ---

nlohmann::json ProtocolReplayReport::to_json() const {
  return {
      {"$schema", kProtocolReplaySchema},
      {"outcome", outcome},
      {"sessionId", session_id},
      {"adapter", adapter},
      {"requestsReplayed", requests_replayed},
      {"stubsVerified", stubs_verified},
      {"approvalsResolved", approvals_resolved},
      {"cancellations", cancellations},
      {"ahpActions", ahp_actions},
      {"ahpSnapshotsVerified", ahp_snapshots_verified},
      {"ahpStateDigest", ahp_state_digest ? nlohmann::json(*ahp_state_digest)
                                          : nlohmann::json(nullptr)},
      {"truncated", truncated},
      // AVUI-SER-026: the destructive opt-in is recorded in metadata.
      {"liveDestructiveOptIn", live_destructive},
      {"externalEffects", live_destructive},
      {"divergences", divergences},
      {"reason", reason ? nlohmann::json(*reason) : nlohmann::json(nullptr)},
  };
}

namespace {

std::optional<std::string> recorded_error_code(const nlohmann::json &payload) {
  if (!payload.is_object() || !payload.contains("error") ||
      !payload["error"].is_object() || !payload["error"].contains("code") ||
      !payload["error"]["code"].is_string()) {
    return std::nullopt;
  }
  return payload["error"]["code"].get<std::string>();
}

class ReplayDriver {
public:
  ReplayDriver(const LoadedProtocolRecording &recording,
               const ReplayHooks &hooks, bool live_destructive)
      : recording_(recording), hooks_(hooks),
        live_destructive_(live_destructive) {}

  ProtocolReplayReport run() {
    std::map<std::string, LiveResult> live_by_id;
    for (const auto &entry : recording_.envelopes) {
      if (entry.direction == "request") {
        live_by_id[entry.payload.value("id", "")] = replay_request(entry);
      } else {
        const auto found = live_by_id.find(entry.payload.value("id", ""));
        verify_result(entry,
                      found == live_by_id.end() ? LiveResult{} : found->second);
      }
    }
    reconstruct_ahp();
    ProtocolReplayReport report;
    report.outcome = divergences_.empty() ? std::string(kReplayVerified)
                                          : std::string(kReplayDiverged);
    report.session_id = recording_.header.session_id;
    report.adapter = to_string(recording_.header.adapter);
    report.requests_replayed = requests_replayed_;
    report.stubs_verified = stubs_verified_;
    report.approvals_resolved = approvals_resolved_;
    report.cancellations = cancellations_;
    report.ahp_actions = ahp_actions_;
    report.ahp_snapshots_verified = ahp_snapshots_verified_;
    report.ahp_state_digest = ahp_state_digest_;
    report.truncated = recording_.truncated;
    report.live_destructive = live_destructive_;
    report.divergences = divergences_;
    return report;
  }

private:
  struct LiveResult {
    bool stub = false;
    bool missing = true;
    ControlOutcome outcome;
  };

  void diverge(const std::string &reason) {
    if (divergences_.size() < 64) {
      divergences_.push_back(reason);
    }
  }

  const ApprovalRecordEntry *
  next_recorded_approval(const std::string &operation,
                         const std::string &target) {
    while (approval_cursor_ < recording_.approvals.size()) {
      const auto &candidate = recording_.approvals[approval_cursor_];
      if (candidate.operation == operation && candidate.target == target) {
        ++approval_cursor_;
        return &candidate;
      }
      ++approval_cursor_;
    }
    return nullptr;
  }

  void resolve_consent(const ControlEnvelope &envelope) {
    const ApprovalRecordEntry *recorded =
        next_recorded_approval(envelope.method, envelope.target);
    if (recorded == nullptr) {
      diverge("consent for " + envelope.method + " on " + envelope.target +
              " has no recorded approval");
      return;
    }
    const std::vector<std::string> pending = hooks_.pending_approvals();
    if (pending.empty()) {
      diverge("consent was required but no approval is pending");
      return;
    }
    ++approvals_resolved_;
    if (recorded->state == "DECIDED" && recorded->verdict) {
      const ApprovalVerdict verdict = *recorded->verdict == "allow"
                                          ? ApprovalVerdict::Allow
                                          : ApprovalVerdict::Deny;
      std::optional<ApprovalScope> scope;
      if (recorded->scope) {
        if (*recorded->scope == "once") {
          scope = ApprovalScope::Once;
        } else if (*recorded->scope == "session") {
          scope = ApprovalScope::Session;
        } else if (*recorded->scope == "scoped") {
          scope = ApprovalScope::Scoped;
        } else {
          scope = ApprovalScope::Remembered;
        }
      }
      hooks_.decide_approval(pending.front(), verdict, scope);
    } else if (hooks_.withdraw_approval) {
      hooks_.withdraw_approval(pending.front());
    } else {
      diverge("recorded approval was not decided and cannot be withdrawn");
    }
  }

  bool recorded_result_is_cancelled(const std::string &request_id) const {
    for (const auto &entry : recording_.envelopes) {
      if (entry.direction == "result" &&
          entry.payload.value("id", "") == request_id) {
        const auto code = recorded_error_code(entry.payload);
        return code && *code == "operation.cancelled";
      }
    }
    return false;
  }

  LiveResult replay_request(const EnvelopeRecord &entry) {
    LiveResult live;
    ControlEnvelope recorded_envelope(
        ControlEnvelope::from_json(entry.payload));
    ControlEnvelope envelope =
        hooks_.prepare ? hooks_.prepare(recorded_envelope) : recorded_envelope;
    const bool destructive =
        operation_catalog().descriptor(envelope.method).side_effect ==
        SideEffectLevel::Critical;
    if (destructive && !live_destructive_) {
      live.stub = true;
      live.missing = false;
      return live;
    }
    ++requests_replayed_;
    std::vector<ControlOutcome> outcomes;
    if (!hooks_.submit(envelope, [&outcomes](const ControlOutcome &outcome) {
          outcomes.push_back(outcome);
        })) {
      diverge("replayed request " + envelope.id +
              " hit dispatcher backpressure");
      return live;
    }
    hooks_.drain();
    // Consent parking delivers an intermediate consent.required outcome;
    // resolve from the recording (never a prompt) and drain to terminal.
    for (unsigned guard = 0;
         !outcomes.empty() && outcomes.back().error &&
         outcomes.back().error->code == ControlErrorCode::ConsentRequired &&
         guard < 8;
         ++guard) {
      resolve_consent(envelope);
      hooks_.drain();
    }
    // A recorded cancellation is replayed by token, not re-timed.
    if (envelope.cancellation_token && hooks_.cancel &&
        recorded_result_is_cancelled(envelope.id)) {
      hooks_.cancel(*envelope.cancellation_token);
      ++cancellations_;
      hooks_.drain();
    }
    if (outcomes.empty()) {
      diverge("replayed request " + envelope.id + " produced no outcome");
      return live;
    }
    live.outcome = outcomes.back();
    live.missing = false;
    return live;
  }

  void verify_result(const EnvelopeRecord &entry, const LiveResult &live) {
    const auto recorded_error = recorded_error_code(entry.payload);
    const bool has_result =
        entry.payload.is_object() && entry.payload.contains("result");
    if (!has_result && !recorded_error) {
      diverge("recorded result " + std::to_string(entry.sequence) +
              " has neither result nor error");
      return;
    }
    if (live.stub) {
      // Verified stub: the recorded outcome is structurally sound and is
      // asserted, never re-executed (AVUI-SER-026).
      ++stubs_verified_;
      return;
    }
    if (live.missing) {
      diverge("recorded result " + std::to_string(entry.sequence) +
              " has no live counterpart");
      return;
    }
    if (has_result) {
      if (!live.outcome.ok()) {
        diverge("replayed request " + entry.payload.value("id", "") +
                " failed where the recording succeeded");
        return;
      }
      if (canonical_bytes(*live.outcome.result) !=
          canonical_bytes(entry.payload["result"])) {
        diverge("replayed request " + entry.payload.value("id", "") +
                " result diverged");
      }
      return;
    }
    if (live.outcome.ok() ||
        to_string(live.outcome.error->code) != *recorded_error) {
      diverge("replayed request " + entry.payload.value("id", "") +
              " error diverged from recorded '" + *recorded_error + "'");
    }
  }

  void reconstruct_ahp() {
    if (recording_.ahp.empty()) {
      return;
    }
    if (!hooks_.ahp_reducer) {
      diverge("AHP streams require an injected reducer for replay");
      return;
    }
    nlohmann::json state;
    bool have_state = false;
    std::int64_t head = -1;
    for (const auto &entry : recording_.ahp) {
      if (entry.kind == "snapshot") {
        if (have_state) {
          if (static_cast<std::int64_t>(entry.channel_sequence) != head) {
            diverge("AHP snapshot at head " +
                    std::to_string(entry.channel_sequence) +
                    " does not match folded head " + std::to_string(head));
            continue;
          }
          if (canonical_bytes(*entry.state) != canonical_bytes(state)) {
            diverge("AHP snapshot at head " + std::to_string(head) +
                    " diverged from the reconstructed state");
            continue;
          }
          ++ahp_snapshots_verified_;
        }
        state = *entry.state;
        have_state = true;
        head = static_cast<std::int64_t>(entry.channel_sequence);
      } else if (entry.kind == "action") {
        if (!have_state) {
          diverge("AHP action recorded before any snapshot");
          continue;
        }
        if (static_cast<std::int64_t>(entry.channel_sequence) != head + 1) {
          diverge("AHP action sequence " +
                  std::to_string(entry.channel_sequence) +
                  " does not follow head " + std::to_string(head));
          continue;
        }
        try {
          state = hooks_.ahp_reducer(state, *entry.action);
        } catch (const std::exception &error) {
          diverge(std::string("AHP reducer rejected a recorded action: ") +
                  error.what());
          continue;
        }
        head = static_cast<std::int64_t>(entry.channel_sequence);
        ++ahp_actions_;
      }
      // reconciliation entries are audit markers; reconstruction folds only
      // the authoritative snapshot/action stream.
    }
    if (have_state) {
      ahp_state_digest_ = payload_digest(state);
    }
  }

  const LoadedProtocolRecording &recording_;
  ReplayHooks hooks_;
  bool live_destructive_ = false;
  std::vector<std::string> divergences_;
  std::uint64_t requests_replayed_ = 0;
  std::uint64_t stubs_verified_ = 0;
  std::uint64_t approvals_resolved_ = 0;
  std::uint64_t cancellations_ = 0;
  std::uint64_t ahp_actions_ = 0;
  std::uint64_t ahp_snapshots_verified_ = 0;
  std::optional<std::string> ahp_state_digest_;
  std::size_t approval_cursor_ = 0;
};

ProtocolReplayReport invalid_report(const std::string &reason,
                                    bool live_destructive) {
  ProtocolReplayReport report;
  report.outcome = std::string(kReplayInvalid);
  report.live_destructive = live_destructive;
  report.reason = reason;
  return report;
}

} // namespace

ProtocolReplayReport replay_protocol(const LoadedProtocolRecording &recording,
                                     const ReplayHooks &hooks,
                                     bool allow_live_destructive) {
  if (!hooks.submit || !hooks.drain || !hooks.pending_approvals ||
      !hooks.decide_approval) {
    throw std::invalid_argument(
        "protocol replay requires submit/drain/approval hooks");
  }
  return ReplayDriver(recording, hooks, allow_live_destructive).run();
}

ProtocolReplayReport replay_protocol_file(const std::filesystem::path &path,
                                          const ReplayHooks &hooks,
                                          bool allow_live_destructive,
                                          std::size_t max_bytes) {
  try {
    const LoadedProtocolRecording recording =
        load_protocol_recording(path, max_bytes);
    return replay_protocol(recording, hooks, allow_live_destructive);
  } catch (const ProtocolRecordingError &error) {
    return invalid_report(error.what(), allow_live_destructive);
  }
}

} // namespace avui::control
