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
      "session.connecting",   "session.authenticated", "session.active",
      "session.paused",       "session.resumed",       "session.quarantined",
      "session.disconnected", "session.rejected",      "capability.check",
      "approval.requested",   "approval.presented",    "approval.decided",
      "approval.timed_out",   "approval.withdrawn",    "operation.invoke",
      "operation.result",     "data.export",           "input.inject",
      "snapshot.capture",     "snapshot.restore",      "lifecycle.control",
      "replay.marker",        "config.reload"};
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

void exact_keys(const nlohmann::json &value,
                std::initializer_list<std::string_view> keys,
                std::string_view field) {
  if (!value.is_object() || value.size() != keys.size()) {
    fail(std::string(field) + " has an invalid object shape");
  }
  for (const std::string_view key : keys) {
    if (!value.contains(std::string(key))) {
      fail(std::string(field) + " has an invalid object shape");
    }
  }
}

std::optional<std::string> nullable_string(const nlohmann::json &value,
                                           std::string_view field) {
  if (value.is_null()) {
    return std::nullopt;
  }
  if (!value.is_string()) {
    fail(std::string(field) + " must be text or null");
  }
  return value.get<std::string>();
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
  if (raw.is_object() && redacted.is_object() &&
      raw.size() == redacted.size()) {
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
  if (raw.is_array() && redacted.is_array() && raw.size() == redacted.size()) {
    for (std::size_t index = 0; index < raw.size(); ++index) {
      const std::string child = path.empty()
                                    ? "[" + std::to_string(index) + "]"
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
  return {{"transcriptBlockId", transcript_block_id
                                    ? nlohmann::json(*transcript_block_id)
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
  if (approval_ref && (approval_ref->rfind("avui://app/", 0) != 0 ||
                       canonicalize(*approval_ref) != *approval_ref)) {
    fail("approval reference must be a canonical address");
  }
  if (capability_check) {
    capability_check->validate();
  }
  correlation.validate();
  std::size_t nodes = 0;
  validate_json(payload, 0, nodes);
  if (redacted_payload) {
    nodes = 0;
    validate_json(*redacted_payload, 0, nodes);
  }
}

void AuditRecord::validate() const {
  bounded_text(record_id, "record id", 256);
  if (!valid_timestamp(timestamp)) {
    fail("timestamp must be an RFC3339 UTC value");
  }
  if (sequence == 0) {
    fail("sequence must be positive");
  }
  AuditEntry probe{session_id,  adapter,          client_identity, trace_id,
                   event,       status,           nullptr,         operation,
                   target,      capability_check, approval_ref,    error_code,
                   correlation, std::nullopt};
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
  return {
      {"$schema", kAuditSchema},
      {"recordId", record_id},
      {"timestamp", timestamp},
      {"sequence", sequence},
      {"sessionId", session_id},
      {"adapter", adapter},
      {"clientIdentity", client_identity.to_json()},
      {"traceId", trace_id},
      {"correlation", correlation.to_json()},
      {"event", event},
      {"operation",
       operation ? nlohmann::json(*operation) : nlohmann::json(nullptr)},
      {"target", target ? nlohmann::json(*target) : nlohmann::json(nullptr)},
      {"capabilityCheck", capability_check ? capability_check->to_json()
                                           : nlohmann::json(nullptr)},
      {"approvalRef",
       approval_ref ? nlohmann::json(*approval_ref) : nlohmann::json(nullptr)},
      {"outcome",
       {{"status", status},
        {"errorCode",
         error_code ? nlohmann::json(*error_code) : nlohmann::json(nullptr)}}},
      {"redaction",
       {{"applied", !redaction_fields.empty()},
        {"fields", redaction_fields},
        {"policy", redaction_policy}}},
      {"payloadDigest", payload_digest}};
}

AuditRecord audit_record_from_json(const nlohmann::json &document) {
  try {
    exact_keys(document,
               {"$schema", "recordId", "timestamp", "sequence", "sessionId",
                "adapter", "clientIdentity", "traceId", "correlation", "event",
                "operation", "target", "capabilityCheck", "approvalRef",
                "outcome", "redaction", "payloadDigest"},
               "audit record");
    if (!document.at("$schema").is_string() ||
        document.at("$schema").get<std::string>() != kAuditSchema) {
      fail("record schema is unknown");
    }
    const nlohmann::json &identity = document.at("clientIdentity");
    exact_keys(identity, {"name", "version", "transport", "origin"},
               "audit client identity");
    const nlohmann::json &correlation = document.at("correlation");
    exact_keys(correlation, {"transcriptBlockId", "toolCallId"},
               "audit correlation");
    const nlohmann::json &outcome = document.at("outcome");
    exact_keys(outcome, {"status", "errorCode"}, "audit outcome");
    const nlohmann::json &redaction = document.at("redaction");
    exact_keys(redaction, {"applied", "fields", "policy"}, "audit redaction");
    if (!redaction.at("applied").is_boolean() ||
        !redaction.at("fields").is_array()) {
      fail("audit redaction has invalid field types");
    }
    std::optional<AuditCapabilityCheck> capability_check;
    const nlohmann::json &capability = document.at("capabilityCheck");
    if (!capability.is_null()) {
      exact_keys(capability, {"grant", "result"}, "audit capability check");
      capability_check =
          AuditCapabilityCheck{capability.at("grant").get<std::string>(),
                               capability.at("result").get<std::string>()};
    }
    AuditRecord record{
        document.at("recordId").get<std::string>(),
        document.at("timestamp").get<std::string>(),
        document.at("sequence").get<std::uint64_t>(),
        document.at("sessionId").get<std::string>(),
        document.at("adapter").get<std::string>(),
        {identity.at("name").get<std::string>(),
         identity.at("version").get<std::string>(),
         identity.at("transport").get<std::string>(),
         identity.at("origin").get<std::string>()},
        document.at("traceId").get<std::string>(),
        {nullable_string(correlation.at("transcriptBlockId"),
                         "transcript block id"),
         nullable_string(correlation.at("toolCallId"), "tool call id")},
        document.at("event").get<std::string>(),
        nullable_string(document.at("operation"), "operation"),
        nullable_string(document.at("target"), "target"),
        std::move(capability_check),
        nullable_string(document.at("approvalRef"), "approval reference"),
        outcome.at("status").get<std::string>(),
        nullable_string(outcome.at("errorCode"), "error code"),
        redaction.at("fields").get<std::vector<std::string>>(),
        redaction.at("policy").get<std::string>(),
        document.at("payloadDigest").get<std::string>()};
    record.validate();
    if (redaction.at("applied").get<bool>() !=
        !record.redaction_fields.empty()) {
      fail("redaction applied flag does not match its field set");
    }
    return record;
  } catch (const nlohmann::json::exception &) {
    fail("record contains a value with the wrong JSON type");
  }
}

AuditLog::AuditLog(AuditLogOptions options)
    : redactor_(std::move(options.redaction_policy)),
      timestamp_factory_(options.timestamp_factory
                             ? std::move(options.timestamp_factory)
                             : std::function<std::string()>(default_timestamp)),
      record_sink_(std::move(options.record_sink)),
      max_records_(options.max_records), max_bytes_(options.max_bytes) {
  if (max_records_ < 2 || max_records_ > kDefaultMaximumAuditRecords) {
    fail("record bound is invalid");
  }
  if (max_bytes_ < kMinimumMaximumAuditBytes ||
      max_bytes_ > kDefaultMaximumAuditBytes) {
    fail("byte bound is invalid");
  }
  std::set<std::string> record_ids;
  for (AuditRecord &record : options.initial_records) {
    record.validate();
    if (!record_ids.insert(record.record_id).second) {
      fail("initial record ids must be unique");
    }
    const auto found = sequences_.find(record.session_id);
    if (found != sequences_.end() && record.sequence <= found->second) {
      fail("initial per-session sequences must increase");
    }
    sequences_[record.session_id] = record.sequence;
    if (record.record_id.rfind("aud_", 0) == 0 && record.record_id.size() > 4 &&
        std::all_of(record.record_id.begin() + 4, record.record_id.end(),
                    [](unsigned char character) {
                      return character >= '0' && character <= '9';
                    })) {
      try {
        next_record_ = std::max(next_record_,
                                static_cast<std::uint64_t>(
                                    std::stoull(record.record_id.substr(4))));
      } catch (const std::exception &) {
        fail("initial numeric record id is out of range");
      }
    }
    const std::size_t bytes = record.to_json().dump().size();
    if (records_.size() + 1 > max_records_ ||
        retained_bytes_ + bytes > max_bytes_) {
      fail("initial records exceed the configured retention bound");
    }
    retained_bytes_ += bytes;
    records_.push_back({std::move(record), bytes});
  }
  next_record_ =
      std::max(next_record_, static_cast<std::uint64_t>(records_.size()));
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
  nlohmann::json redacted_payload =
      entry.redacted_payload.value_or(raw_payload);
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
  entry.session_id =
      safe_text(std::move(entry.session_id), "sessionId", fields);
  entry.trace_id = safe_text(std::move(entry.trace_id), "traceId", fields);
  if (entry.correlation.transcript_block_id) {
    entry.correlation.transcript_block_id =
        safe_text(std::move(*entry.correlation.transcript_block_id),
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
  entry.status = safe_text(std::move(entry.status), "outcome.status", fields);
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
  AuditRecord record{"aud_" + std::to_string(++next_record_),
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
  std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    fail("log is closed");
  }
  StoredRecord record = build(std::move(entry));
  const bool overflow = records_.size() + 1 > max_records_ ||
                        retained_bytes_ + record.bytes > max_bytes_;
  std::optional<StoredRecord> marker;
  std::size_t eviction_count = 0;
  std::size_t retained_after_eviction = retained_bytes_;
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
    while (
        eviction_count < records_.size() &&
        (records_.size() - eviction_count + 2 > max_records_ ||
         retained_after_eviction + record.bytes + marker->bytes > max_bytes_)) {
      retained_after_eviction -= records_[eviction_count].bytes;
      ++eviction_count;
    }
    if (records_.size() - eviction_count + 2 > max_records_ ||
        retained_after_eviction + record.bytes + marker->bytes > max_bytes_) {
      fail("record and retention marker exceed the bound");
    }
  }
  if (record_sink_) {
    std::vector<AuditRecord> batch;
    batch.reserve(marker ? 2 : 1);
    batch.push_back(record.record);
    if (marker) {
      batch.push_back(marker->record);
    }
    record_sink_(batch);
  }
  for (std::size_t index = 0; index < eviction_count; ++index) {
    retained_bytes_ -= records_.front().bytes;
    records_.pop_front();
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
  std::lock_guard<std::mutex> lock(mutex_);
  std::vector<AuditRecord> output;
  output.reserve(records_.size());
  for (const StoredRecord &stored : records_) {
    output.push_back(stored.record);
  }
  return output;
}

std::vector<AuditRecord> AuditLog::tail(std::size_t count) const {
  std::lock_guard<std::mutex> lock(mutex_);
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

std::size_t AuditLog::count() const noexcept {
  std::lock_guard<std::mutex> lock(mutex_);
  return records_.size();
}

std::size_t AuditLog::retained_bytes() const noexcept {
  std::lock_guard<std::mutex> lock(mutex_);
  return retained_bytes_;
}

void AuditLog::close() noexcept {
  std::lock_guard<std::mutex> lock(mutex_);
  closed_ = true;
}

bool AuditLog::closed() const noexcept {
  std::lock_guard<std::mutex> lock(mutex_);
  return closed_;
}

} // namespace avui::control
