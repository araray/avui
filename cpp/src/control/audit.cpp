#include <avui/control/audit.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <ctime>
#include <iomanip>
#include <set>
#include <sstream>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumJsonDepth = 64;
constexpr std::size_t kMaximumJsonNodes = 100'000;

[[noreturn]] void fail(const std::string &message) {
  throw AuditError("avui::control::audit: " + message);
}

void bounded_text(std::string_view value, std::string_view field,
                  std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded valid text");
  }
}

void optional_text(const std::optional<std::string> &value,
                   std::string_view field, std::size_t maximum) {
  if (value) {
    bounded_text(*value, field, maximum);
  }
}

const std::set<std::string> &events() {
  static const std::set<std::string> values = {
      "session.connecting", "session.authenticated", "session.active",
      "session.paused", "session.resumed", "session.quarantined",
      "session.disconnected", "session.rejected", "capability.check",
      "approval.requested", "approval.presented", "approval.decided",
      "approval.timed_out", "approval.withdrawn", "operation.invoke",
      "operation.result", "data.export", "input.inject", "snapshot.capture",
      "snapshot.restore", "lifecycle.control", "replay.marker"};
  return values;
}

const std::set<std::string> &adapters() {
  static const std::set<std::string> values = {"mcp", "ahp", "host"};
  return values;
}

const std::set<std::string> &capability_results() {
  static const std::set<std::string> values = {"granted", "denied",
                                               "consent-required"};
  return values;
}

bool valid_timestamp(std::string_view value) {
  if (value.size() < 20 || value.size() > 40 || value.back() != 'Z' ||
      value[4] != '-' || value[7] != '-' || value[10] != 'T' ||
      value[13] != ':' || value[16] != ':') {
    return false;
  }
  for (std::size_t index = 0; index < value.size() - 1; ++index) {
    if (index == 4 || index == 7 || index == 13 || index == 16) {
      continue;
    }
    if (index == 10) {
      continue;
    }
    if (index == 19 && value[index] == '.') {
      continue;
    }
    if (value[index] < '0' || value[index] > '9') {
      return false;
    }
  }
  return true;
}

std::string default_timestamp() {
  using namespace std::chrono;
  const auto now = system_clock::now();
  const auto milliseconds =
      duration_cast<std::chrono::milliseconds>(now.time_since_epoch()) % 1000;
  const std::time_t seconds = system_clock::to_time_t(now);
  std::tm utc{};
#ifdef _WIN32
  gmtime_s(&utc, &seconds);
#else
  gmtime_r(&seconds, &utc);
#endif
  std::ostringstream output;
  output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%S") << '.' << std::setw(3)
         << std::setfill('0') << milliseconds.count() << 'Z';
  return output.str();
}

void validate_json(const nlohmann::json &value, std::size_t depth,
                   std::size_t &nodes) {
  if (depth > kMaximumJsonDepth || ++nodes > kMaximumJsonNodes) {
    fail("payload exceeds the structural bound");
  }
  if (value.is_discarded() ||
      (value.is_number_float() && !std::isfinite(value.get<double>()))) {
    fail("payload must be exact finite JSON");
  }
  if (value.is_object()) {
    for (const auto &[key, item] : value.items()) {
      bounded_text(key, "payload key", 4'096, true);
      validate_json(item, depth + 1, nodes);
    }
  } else if (value.is_array()) {
    for (const auto &item : value) {
      validate_json(item, depth + 1, nodes);
    }
  } else if (value.is_string()) {
    bounded_text(value.get_ref<const std::string &>(), "payload string",
                 1'048'576, true);
  }
}

void diff_paths(const nlohmann::json &raw, const nlohmann::json &redacted,
                const std::string &path, std::vector<std::string> &output) {
  if (raw == redacted) {
    return;
  }
  if (raw.is_object() && redacted.is_object() && raw.size() == redacted.size()) {
    bool keys_match = true;
    for (const auto &[key, value] : raw.items()) {
      (void)value;
      if (!redacted.contains(key)) {
        keys_match = false;
        break;
      }
    }
    if (keys_match) {
      for (const auto &[key, value] : raw.items()) {
        const std::string child = path.empty() ? key : path + "." + key;
        diff_paths(value, redacted.at(key), child, output);
      }
      return;
    }
  }
  if (raw.is_array() && redacted.is_array() &&
      raw.size() == redacted.size()) {
    for (std::size_t index = 0; index < raw.size(); ++index) {
      const std::string child =
          path.empty() ? "[" + std::to_string(index) + "]"
                       : path + "[" + std::to_string(index) + "]";
      diff_paths(raw[index], redacted[index], child, output);
    }
    return;
  }
  output.push_back(path.empty() ? "payload" : path);
}

} // namespace

void AuditClientIdentity::validate() const {
  bounded_text(name, "client name", 256);
  bounded_text(version, "client version", 128, true);
  bounded_text(transport, "client transport", 128);
  bounded_text(origin, "client origin", 256);
}

nlohmann::json AuditClientIdentity::to_json() const {
  validate();
  return {{"name", name},
          {"version", version},
          {"transport", transport},
          {"origin", origin}};
}

AuditClientIdentity internal_audit_identity() {
  return {"avui", "", "internal", "local"};
}

void AuditCorrelation::validate() const {
  optional_text(transcript_block_id, "transcript block id", 256);
  optional_text(tool_call_id, "tool call id", 256);
}

nlohmann::json AuditCorrelation::to_json() const {
  validate();
  return {{"transcriptBlockId",
           transcript_block_id ? nlohmann::json(*transcript_block_id)
                               : nlohmann::json(nullptr)},
          {"toolCallId", tool_call_id ? nlohmann::json(*tool_call_id)
                                      : nlohmann::json(nullptr)}};
}

void AuditCapabilityCheck::validate() const {
  bounded_text(grant, "capability grant", 256);
  if (capability_results().count(result) == 0) {
    fail("capability result is unknown");
  }
}

nlohmann::json AuditCapabilityCheck::to_json() const {
  validate();
  return {{"grant", grant}, {"result", result}};
}

void AuditEntry::validate() const {
  bounded_text(session_id, "session id", 256);
  if (adapters().count(adapter) == 0) {
    fail("adapter is unknown");
  }
  client_identity.validate();
  bounded_text(trace_id, "trace id", 256);
  if (events().count(event) == 0) {
    fail("event is unknown");
  }
  bounded_text(status, "outcome status", 256);
  optional_text(operation, "operation", 128);
  optional_text(target, "target", 4'096);
  optional_text(approval_ref, "approval reference", 4'096);
  optional_text(error_code, "error code", 256);
  if (target && (target->rfind("avui://app/", 0) != 0 ||
                 canonicalize(*target) != *target)) {
    fail("target must be a canonical address");
  }
  if (approval_ref &&
      (approval_ref->rfind("avui://app/", 0) != 0 ||
       canonicalize(*approval_ref) != *approval_ref)) {
    fail("approval reference must be a canonical address");
  }
  if (capability_check) {
    capability_check->validate();
  }
  correlation.validate();
  std::size_t nodes = 0;
  validate_json(payload, 0, nodes);
}

void AuditRecord::validate() const {
  bounded_text(record_id, "record id", 256);
  if (!valid_timestamp(timestamp)) {
    fail("timestamp must be an RFC3339 UTC value");
  }
  if (sequence == 0) {
    fail("sequence must be positive");
  }
  AuditEntry probe{session_id,
                   adapter,
                   client_identity,
                   trace_id,
                   event,
                   status,
                   nullptr,
                   operation,
                   target,
                   capability_check,
                   approval_ref,
                   error_code,
                   correlation};
  probe.validate();
  const std::set<std::string> unique_fields(redaction_fields.begin(),
                                            redaction_fields.end());
  if (redaction_fields.size() > 1'024 ||
      unique_fields.size() != redaction_fields.size()) {
    fail("redaction fields must be bounded and unique");
  }
  for (const std::string &field : redaction_fields) {
    bounded_text(field, "redaction field", 4'096);
  }
  bounded_text(redaction_policy, "redaction policy", 256);
  if (payload_digest.size() != 71 || payload_digest.rfind("sha256:", 0) != 0 ||
      !std::all_of(payload_digest.begin() + 7, payload_digest.end(),
                   [](char character) {
                     return (character >= '0' && character <= '9') ||
                            (character >= 'a' && character <= 'f');
                   })) {
    fail("payload digest must be a SHA-256 commitment");
  }
}

nlohmann::json AuditRecord::to_json() const {
  validate();
  return {{"$schema", kAuditSchema},
          {"recordId", record_id},
          {"timestamp", timestamp},
          {"sequence", sequence},
          {"sessionId", session_id},
          {"adapter", adapter},
          {"clientIdentity", client_identity.to_json()},
          {"traceId", trace_id},
          {"correlation", correlation.to_json()},
          {"event", event},
          {"operation", operation ? nlohmann::json(*operation)
                                  : nlohmann::json(nullptr)},
          {"target", target ? nlohmann::json(*target) : nlohmann::json(nullptr)},
          {"capabilityCheck",
           capability_check ? capability_check->to_json()
                            : nlohmann::json(nullptr)},
          {"approvalRef", approval_ref ? nlohmann::json(*approval_ref)
                                       : nlohmann::json(nullptr)},
          {"outcome",
           {{"status", status},
            {"errorCode", error_code ? nlohmann::json(*error_code)
                                     : nlohmann::json(nullptr)}}},
          {"redaction",
           {{"applied", !redaction_fields.empty()},
            {"fields", redaction_fields},
            {"policy", redaction_policy}}},
          {"payloadDigest", payload_digest}};
}

AuditLog::AuditLog(AuditLogOptions options)
    : redactor_(std::move(options.redaction_policy)),
      timestamp_factory_(options.timestamp_factory
                             ? std::move(options.timestamp_factory)
                             : std::function<std::string()>(default_timestamp)),
      max_records_(options.max_records), max_bytes_(options.max_bytes) {
  if (max_records_ < 2 || max_records_ > 1'000'000) {
    fail("record bound is invalid");
  }
  if (max_bytes_ < kMinimumMaximumAuditBytes ||
      max_bytes_ > 1'073'741'824u) {
    fail("byte bound is invalid");
  }
}

std::string AuditLog::safe_text(std::string value, std::string path,
                                std::vector<std::string> &fields) const {
  const std::string output = redactor_.redact_explicit_values(value);
  if (output != value) {
    fields.push_back(std::move(path));
  }
  return output;
}

AuditLog::StoredRecord AuditLog::build(AuditEntry entry) {
  entry.validate();
  const std::string timestamp = timestamp_factory_();
  if (!valid_timestamp(timestamp)) {
    fail("timestamp factory returned a non-RFC3339 value");
  }
  const nlohmann::json raw_payload = entry.payload;
  nlohmann::json redacted_payload = raw_payload;
  redactor_.redact(redacted_payload);
  std::vector<std::string> fields;
  diff_paths(raw_payload, redacted_payload, "", fields);

  AuditClientIdentity identity{
      safe_text(std::move(entry.client_identity.name), "clientIdentity.name",
                fields),
      safe_text(std::move(entry.client_identity.version),
                "clientIdentity.version", fields),
      safe_text(std::move(entry.client_identity.transport),
                "clientIdentity.transport", fields),
      safe_text(std::move(entry.client_identity.origin),
                "clientIdentity.origin", fields)};
  entry.session_id = safe_text(std::move(entry.session_id), "sessionId", fields);
  entry.trace_id = safe_text(std::move(entry.trace_id), "traceId", fields);
  if (entry.correlation.transcript_block_id) {
    entry.correlation.transcript_block_id = safe_text(
        std::move(*entry.correlation.transcript_block_id),
        "correlation.transcriptBlockId", fields);
  }
  if (entry.correlation.tool_call_id) {
    entry.correlation.tool_call_id =
        safe_text(std::move(*entry.correlation.tool_call_id),
                  "correlation.toolCallId", fields);
  }
  if (entry.operation) {
    entry.operation =
        safe_text(std::move(*entry.operation), "operation", fields);
  }
  if (entry.target) {
    entry.target = safe_text(std::move(*entry.target), "target", fields);
  }
  if (entry.approval_ref) {
    entry.approval_ref =
        safe_text(std::move(*entry.approval_ref), "approvalRef", fields);
  }
  entry.status =
      safe_text(std::move(entry.status), "outcome.status", fields);
  if (entry.error_code) {
    entry.error_code =
        safe_text(std::move(*entry.error_code), "outcome.errorCode", fields);
  }
  std::sort(fields.begin(), fields.end());
  fields.erase(std::unique(fields.begin(), fields.end()), fields.end());
  if (fields.size() > 1'024) {
    fields = {"payload"};
  }

  const std::uint64_t sequence = ++sequences_[entry.session_id];
  AuditRecord record{
      "aud_" + std::to_string(++next_record_),
      timestamp,
      sequence,
      std::move(entry.session_id),
      std::move(entry.adapter),
      std::move(identity),
      std::move(entry.trace_id),
      std::move(entry.correlation),
      std::move(entry.event),
      std::move(entry.operation),
      std::move(entry.target),
      std::move(entry.capability_check),
      std::move(entry.approval_ref),
      std::move(entry.status),
      std::move(entry.error_code),
      std::move(fields),
      "default-redact",
      persistence::sha256_digest(raw_payload.dump())};
  const std::string encoded = record.to_json().dump();
  if (encoded.size() > max_bytes_) {
    fail("record exceeds the byte bound");
  }
  return {std::move(record), encoded.size()};
}

AuditRecord AuditLog::append(AuditEntry entry) {
  if (closed_) {
    fail("log is closed");
  }
  StoredRecord record = build(std::move(entry));
  const bool overflow = records_.size() + 1 > max_records_ ||
                        retained_bytes_ + record.bytes > max_bytes_;
  std::optional<StoredRecord> marker;
  if (overflow) {
    AuditEntry marker_entry;
    marker_entry.session_id = "internal";
    marker_entry.adapter = "host";
    marker_entry.client_identity = internal_audit_identity();
    marker_entry.trace_id = "audit-retention:" + std::to_string(next_record_);
    marker_entry.event = "replay.marker";
    marker_entry.status = "retention-evicted";
    marker_entry.payload = {{"retention", "evicted"}};
    marker_entry.operation = "audit.retention";
    marker = build(std::move(marker_entry));
    while (!records_.empty() &&
           (records_.size() + 2 > max_records_ ||
            retained_bytes_ + record.bytes + marker->bytes > max_bytes_)) {
      retained_bytes_ -= records_.front().bytes;
      records_.pop_front();
    }
    if (records_.size() + 2 > max_records_ ||
        retained_bytes_ + record.bytes + marker->bytes > max_bytes_) {
      fail("record and retention marker exceed the bound");
    }
  }
  const AuditRecord returned = record.record;
  retained_bytes_ += record.bytes;
  records_.push_back(std::move(record));
  if (marker) {
    retained_bytes_ += marker->bytes;
    records_.push_back(std::move(*marker));
  }
  return returned;
}

std::vector<AuditRecord> AuditLog::records() const {
  std::vector<AuditRecord> output;
  output.reserve(records_.size());
  for (const StoredRecord &stored : records_) {
    output.push_back(stored.record);
  }
  return output;
}

std::vector<AuditRecord> AuditLog::tail(std::size_t count) const {
  if (count > max_records_) {
    fail("tail count is invalid");
  }
  const std::size_t selected = std::min(count, records_.size());
  std::vector<AuditRecord> output;
  output.reserve(selected);
  auto iterator = records_.end() - static_cast<std::ptrdiff_t>(selected);
  for (; iterator != records_.end(); ++iterator) {
    output.push_back(iterator->record);
  }
  return output;
}

} // namespace avui::control
