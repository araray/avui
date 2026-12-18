// Bounded, redacted avui.audit/v1 protocol audit records.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>

namespace avui::control {

inline constexpr std::string_view kAuditSchema = "avui.audit/v1";
inline constexpr std::size_t kDefaultMaximumAuditRecords = 10'000;
inline constexpr std::size_t kDefaultMaximumAuditBytes = 32u * 1024u * 1024u;
inline constexpr std::size_t kMinimumMaximumAuditBytes = 4'096;

class AuditError : public Error {
public:
  explicit AuditError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

struct AuditClientIdentity {
  std::string name;
  std::string version;
  std::string transport;
  std::string origin;

  void validate() const;
  nlohmann::json to_json() const;
};

AuditClientIdentity internal_audit_identity();

struct AuditCorrelation {
  std::optional<std::string> transcript_block_id;
  std::optional<std::string> tool_call_id;

  void validate() const;
  nlohmann::json to_json() const;
};

struct AuditCapabilityCheck {
  std::string grant;
  std::string result;

  void validate() const;
  nlohmann::json to_json() const;
};

struct AuditEntry {
  std::string session_id;
  std::string adapter;
  AuditClientIdentity client_identity;
  std::string trace_id;
  std::string event;
  std::string status;
  nlohmann::json payload = nullptr;
  std::optional<std::string> operation;
  std::optional<std::string> target;
  std::optional<AuditCapabilityCheck> capability_check;
  std::optional<std::string> approval_ref;
  std::optional<std::string> error_code;
  AuditCorrelation correlation;
  // Optional schema-aware redacted projection. The digest always covers
  // `payload`; this projection only contributes redaction-field metadata.
  std::optional<nlohmann::json> redacted_payload;

  void validate() const;
};

struct AuditRecord {
  std::string record_id;
  std::string timestamp;
  std::uint64_t sequence = 0;
  std::string session_id;
  std::string adapter;
  AuditClientIdentity client_identity;
  std::string trace_id;
  AuditCorrelation correlation;
  std::string event;
  std::optional<std::string> operation;
  std::optional<std::string> target;
  std::optional<AuditCapabilityCheck> capability_check;
  std::optional<std::string> approval_ref;
  std::string status;
  std::optional<std::string> error_code;
  std::vector<std::string> redaction_fields;
  std::string redaction_policy = "default-redact";
  std::string payload_digest;

  void validate() const;
  nlohmann::json to_json() const;
};

AuditRecord audit_record_from_json(const nlohmann::json &document);

using AuditRecordSink =
    std::function<void(const std::vector<AuditRecord> &records)>;

struct AuditLogOptions {
  data::RedactionPolicy redaction_policy;
  std::function<std::string()> timestamp_factory;
  std::vector<AuditRecord> initial_records;
  AuditRecordSink record_sink;
  std::size_t max_records = kDefaultMaximumAuditRecords;
  std::size_t max_bytes = kDefaultMaximumAuditBytes;
};

class AuditLog {
public:
  explicit AuditLog(AuditLogOptions options = {});

  AuditRecord append(AuditEntry entry);
  std::vector<AuditRecord> records() const;
  std::vector<AuditRecord> tail(std::size_t count = 100) const;

  std::size_t count() const noexcept;
  std::size_t retained_bytes() const noexcept;
  void close() noexcept;
  bool closed() const noexcept;

private:
  struct StoredRecord {
    AuditRecord record;
    std::size_t bytes = 0;
  };

  StoredRecord build(AuditEntry entry);
  std::string safe_text(std::string value, std::string path,
                        std::vector<std::string> &fields) const;

  data::Redactor redactor_;
  std::function<std::string()> timestamp_factory_;
  AuditRecordSink record_sink_;
  std::size_t max_records_ = kDefaultMaximumAuditRecords;
  std::size_t max_bytes_ = kDefaultMaximumAuditBytes;
  std::deque<StoredRecord> records_;
  std::size_t retained_bytes_ = 0;
  std::uint64_t next_record_ = 0;
  std::map<std::string, std::uint64_t> sequences_;
  bool closed_ = false;
  mutable std::mutex mutex_;
};

} // namespace avui::control
