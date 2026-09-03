// Structured error root — Schema 15.1 (`avui.error/v1`), spec file 14
// §15.1.2, with the hierarchy surface contract of spec file 13 §14.3.6.
//
// One common error root carries the complete Schema 15.1 field set so a
// single failure object serves the widget error surface, the diagnostics
// sink, the audit trail, the crash report, and the control plane's
// structured protocol errors. The root is the common base for internal use
// and conversion at the future stable C ABI (AVUI-ABI-007/008): all state
// lives in this base (nothing to slice), errors travel as values or as
// references, and no exception ever crosses the future C boundary — the
// ABI translation layer converts any caught exception into
// `to_abi_error_object()`.
//
// Parity contract with python/avui/errors.py (task B00-E1): identical
// closed field set, identical text/numeric domains and bounds, identical
// sanitization pipeline (secret redaction then avui::text::sanitize then
// ASCII single-line collapse then deterministic UTF-8 truncation), and
// byte-identical canonical serialization of the shared fixture corpus at
// tests/errors/avui_error_v1.json (parity per AVUI-TEST-035).
//
// Constructor and record-validation failures are programming/data-boundary
// failures reported as std::invalid_argument with bounded messages that
// never echo hostile input; the domain failures themselves are represented
// by Error values. No routine in this module catches anything, so fatal
// conditions are never contained here.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui {

// Closed Table 15.1 scope taxonomy (AVUI-REL-001). Serialized as the
// `category` field of the `avui.error/v1` record.
enum class ErrorScope : std::uint8_t {
    Property,
    Widget,
    Provider,
    View,
    Backend,
    Application,
};

// Closed C-ABI/protocol category set (Schema 12.1 of spec file 11,
// Table 17.16 of spec file 16). Carried as `category` by the protocol
// error projection.
enum class ErrorCategory : std::uint8_t {
    Runtime,
    Config,
    Protocol,
    Io,
    Capability,
};

const char* error_scope_name(ErrorScope scope);
bool error_scope_from_string(const std::string& text, ErrorScope& out);

const char* error_category_name(ErrorCategory category);
bool error_category_from_string(const std::string& text, ErrorCategory& out);

// Deterministic scope -> C-ABI category projection used by the ABI
// translation layer; the closed ABI set additionally holds `protocol`,
// which has no Table 15.1 scope.
ErrorCategory error_scope_abi_category(ErrorScope scope);

struct ErrorConfigSource {
    std::string file;
    std::uint32_t line = 0;   // 0..2^32-1 (closed domain)
    std::uint32_t column = 0; // 0..2^32-1 (closed domain)
};

// One entry of the sanitized cause chain (bounded per kMaxCause*).
struct ErrorCause {
    std::string type;
    std::string message;
};

// Truthful sanitization attestation (`sanitized` of Schema 15.1).
struct ErrorSanitization {
    bool applied = true;
    std::vector<std::string> removed; // sorted closed token set
    bool secrets_redacted = false;
};

// Non-slicing structured error root (AVUI-PLG-023 native counterpart).
// All fields live in the base; internal queues and stores hold Error by
// value or as std::optional/Error references so no context is lost to
// slicing.
class Error : public std::runtime_error {
public:
    static constexpr const char* kSchema = "avui.error/v1";
    static constexpr const char* kRedactionMask = "***REDACTED***";
    static constexpr std::size_t kMaxCodeBytes = 128;
    static constexpr std::size_t kMaxSummaryBytes = 512;
    static constexpr std::size_t kMaxMessageBytes = 16 * 1024;
    static constexpr std::size_t kMaxDetailBytes = 16 * 1024;
    static constexpr std::size_t kMaxRemediationBytes = 4 * 1024;
    static constexpr std::size_t kMaxContextBytes = 16 * 1024;
    static constexpr std::size_t kMaxAddressBytes = 1024;
    static constexpr std::size_t kMaxSourceBytes = 1024;
    static constexpr std::size_t kMaxStableIdBytes = 256;
    static constexpr std::size_t kMaxLifecycleBytes = 256;
    static constexpr std::size_t kMaxTraceIdBytes = 256;
    static constexpr std::size_t kMaxConfigFileBytes = 512;
    static constexpr std::size_t kMaxCauseDepth = 8;
    static constexpr std::size_t kMaxCauseTypeBytes = 128;
    static constexpr std::size_t kMaxCauseMessageBytes = 1024;
    static constexpr std::size_t kMaxSecretValues = 64;
    static constexpr std::size_t kMaxSecretValueBytes = 4096;
    static constexpr std::uint64_t kMaxSequence = 0xFFFFFFFFFFFFFFFFULL;
    static constexpr std::uint32_t kMaxSourcePosition = 0xFFFFFFFFU;

    // Optional fields with safe defaults; empty means "absent" exactly as
    // the Python realization's None.
    struct Options {
        std::string code; // empty -> kDefaultCode
        ErrorCategory category = ErrorCategory::Runtime;
        ErrorScope scope = ErrorScope::Property;
        bool retry_safe = false;
        nlohmann::json context = nlohmann::json::object();
        std::string address;
        std::string source;
        std::string remediation; // empty -> default remediation
        std::string summary;     // empty -> derived from the message
        std::string detail;      // empty -> derived from the message
        std::string stable_id;
        std::optional<ErrorConfigSource> config_source;
        std::string lifecycle_state;
        std::string trace_id;
        // Closed keys {event, command, sample}; at least one entry when set.
        std::map<std::string, std::uint64_t> sequence;
        std::vector<ErrorCause> causes;
        std::vector<std::string> secret_values;
    };

    static constexpr const char* kDefaultCode = "runtime.error";
    static constexpr const char* kDefaultRemediation =
        "Inspect the structured context and correct the failed operation.";

    // Throws std::invalid_argument (bounded message, no hostile echo) when
    // a closed grammar or bound is violated.
    explicit Error(std::string message);
    explicit Error(std::string message, const Options& options);

    const std::string& code() const noexcept { return code_; }
    ErrorCategory category() const noexcept { return category_; }
    ErrorScope scope() const noexcept { return scope_; }
    bool retry_safe() const noexcept { return retry_safe_; }
    bool retryable() const noexcept { return retry_safe_; }
    const nlohmann::json& context() const noexcept { return context_; }
    const std::string& remediation() const noexcept { return remediation_; }
    const std::string& summary() const noexcept { return summary_; }
    const std::string& detail() const noexcept { return detail_; }
    const std::string& trace_id() const noexcept { return trace_id_; }
    const std::optional<ErrorConfigSource>& config_source() const noexcept
    {
        return config_source_;
    }
    const std::optional<std::string>& lifecycle_state() const noexcept
    {
        return lifecycle_state_;
    }
    const std::map<std::string, std::uint64_t>& sequence() const noexcept
    {
        return sequence_;
    }
    const std::vector<ErrorCause>& causes() const noexcept { return causes_; }
    const ErrorSanitization& sanitization() const noexcept { return sanitized_; }
    bool is_fatal() const noexcept { return scope_ == ErrorScope::Application; }
    int32_t abi_category() const noexcept
    {
        return static_cast<int32_t>(category_);
    }

    // Project onto Schema 15.1 (`avui.error/v1`); absent optionals are
    // omitted. Object identity keys come from the sanitized record
    // projections of address/stableId/configSource.
    nlohmann::json to_error_record() const;

    // Deterministic canonical JSON: sorted keys, compact separators, raw
    // UTF-8 — byte-identical to the Python realization.
    std::string serialize() const;

    // Closed C-ABI/protocol error projection (Schema 12.1 fields:
    // code, category ordinal, retryable, message, optional JSON context).
    struct AbiErrorObject {
        std::string code;
        std::int32_t category = 0;
        std::int32_t retryable = 0;
        std::string message;
        std::string context_json; // empty when the context is empty
    };
    AbiErrorObject to_abi_error_object() const;

    // Validate the closed record grammar (throws std::invalid_argument on
    // the first violated field) and rebuild an equivalent Error. The
    // sanitized attestation travels with the record so replayed records
    // serialize byte-stably.
    static void validate_error_record(const nlohmann::json& record);
    static Error from_record(const nlohmann::json& record);
    static Error from_record(std::string_view bytes);

private:
    Error(std::string message, const Options& options, nlohmann::json attestation);

    std::string code_;
    ErrorCategory category_ = ErrorCategory::Runtime;
    ErrorScope scope_ = ErrorScope::Property;
    bool retry_safe_ = false;
    nlohmann::json context_ = nlohmann::json::object();
    std::string remediation_;
    std::string summary_;
    std::string detail_;
    std::string trace_id_;
    std::optional<ErrorConfigSource> config_source_;
    std::optional<std::string> lifecycle_state_;
    std::map<std::string, std::uint64_t> sequence_;
    std::vector<ErrorCause> causes_;
    ErrorSanitization sanitized_;
    std::optional<nlohmann::json> record_attestation_;
    std::optional<std::string> object_address_;
    std::optional<std::string> object_stable_id_;
};

} // namespace avui
