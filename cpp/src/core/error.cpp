// Structured error root — implementation. See core/error.hpp for the
// contract; python/avui/errors.py is the normative parity twin (task
// B00-E1) and tests/errors/avui_error_v1.json is the shared corpus whose
// sanitized expectations and canonical serializations must match here
// byte-for-byte.
#include <avui/core/error.hpp>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

#include <algorithm>
#include <cmath>
#include <set>
#include <string_view>
#include <utility>

namespace avui {
namespace {

constexpr std::string_view kRemovedControl = "control-characters";
constexpr std::string_view kRemovedEscape = "escape-sequences";
constexpr std::string_view kRemovedOsc = "osc-sequences";
constexpr std::string_view kEllipsis = "\xE2\x80\xA6"; // U+2026
constexpr std::string_view kReplacementUtf8 = "\xEF\xBF\xBD"; // U+FFFD

[[noreturn]] void reject(const std::string& message)
{
    throw std::invalid_argument(message);
}

std::string require_bounded_text(
    const std::string& field, const std::string& value, std::size_t maximum)
{
    if (value.empty() || value.find('\0') != std::string::npos) {
        reject(field + " must be non-empty text without NUL");
    }
    if (!text::is_valid_utf8(value)) {
        reject(field + " must be valid Unicode");
    }
    if (value.size() > maximum) {
        reject(field + " exceeds " + std::to_string(maximum) + " UTF-8 bytes");
    }
    return value;
}

// Free-text fields are bounded by deterministic truncation instead of
// rejection so hostile interpolation cannot prevent the error itself from
// being raised (mirrors python _free_text).
std::string require_free_text(
    const std::string& field, const std::string& value)
{
    if (value.find('\0') != std::string::npos) {
        reject(field + " must be text without NUL");
    }
    if (!text::is_valid_utf8(value)) {
        reject(field + " must be valid Unicode");
    }
    return value;
}

// Stable dotted lowercase identifier or uppercase catalog code
// (^[a-z][a-z0-9]*([._-][a-z0-9]+)+$ or ^[A-Z][A-Z0-9]*(-[A-Z0-9]+)+$).
bool valid_code_grammar(const std::string& code)
{
    const bool catalog = code[0] >= 'A' && code[0] <= 'Z';
    const bool dotted = code[0] >= 'a' && code[0] <= 'z';
    if (!catalog && !dotted) {
        return false;
    }
    std::size_t index = 1;
    int separators = 0;
    while (index < code.size()) {
        const char character = code[index];
        if (catalog) {
            if (character == '-') {
                ++separators;
                ++index;
                if (index >= code.size()) {
                    return false;
                }
                continue;
            }
            const bool alnum = (character >= 'A' && character <= 'Z')
                || (character >= '0' && character <= '9');
            if (!alnum) {
                return false;
            }
            ++index;
            continue;
        }
        if (character == '.' || character == '_' || character == '-') {
            ++separators;
            ++index;
            if (index >= code.size()) {
                return false;
            }
            continue;
        }
        const bool lower_alnum = (character >= 'a' && character <= 'z')
            || (character >= '0' && character <= '9');
        if (!lower_alnum) {
            return false;
        }
        ++index;
    }
    return separators > 0;
}

std::string redact_secrets(
    const std::string& text,
    const std::vector<std::string>& values,
    bool& secrets_redacted)
{
    if (values.empty()) {
        return text;
    }
    // Longest-first, then lexicographic: deterministic, mirrors python.
    std::vector<std::string> ordered(values);
    std::sort(ordered.begin(), ordered.end());
    ordered.erase(
        std::unique(ordered.begin(), ordered.end()), ordered.end());
    std::sort(
        ordered.begin(),
        ordered.end(),
        [](const std::string& left, const std::string& right) {
            if (left.size() != right.size()) {
                return left.size() > right.size();
            }
            return left < right;
        });
    std::string output;
    output.reserve(text.size());
    std::size_t position = 0;
    while (position < text.size()) {
        bool matched = false;
        for (const std::string& value : ordered) {
            if (value.size() <= text.size() - position
                && text.compare(position, value.size(), value) == 0) {
                output += Error::kRedactionMask;
                position += value.size();
                matched = true;
                secrets_redacted = true;
                break;
            }
        }
        if (!matched) {
            output += text[position];
            ++position;
        }
    }
    return output;
}

std::set<std::string> detect_removals(const std::string& text)
{
    std::set<std::string> removed;
    const std::size_t escape = text.find('\x1B');
    if (escape != std::string::npos) {
        removed.emplace(kRemovedEscape);
        if (text.find("\x1B]", escape) != std::string::npos) {
            removed.emplace(kRemovedOsc);
        }
    }
    std::size_t position = 0;
    while (position < text.size()) {
        const text::DecodeResult decoded = text::decode_one(text, position);
        if (decoded.status == text::DecodeStatus::Ok) {
            const char32_t codepoint = decoded.code_point;
            // ESC (0x1B) bytes are attributed to escape-sequence removal,
            // never double-counted as generic control-character removal.
            if ((codepoint < 0x20 && codepoint != 0x09 && codepoint != 0x0A
                 && codepoint != 0x1B)
                || codepoint == 0x7F
                || (codepoint >= 0x80 && codepoint <= 0x9F)) {
                removed.emplace(kRemovedControl);
                break;
            }
        }
        position += decoded.length;
    }
    return removed;
}

// ASCII whitespace only, so the byte-wise C++ scan matches the Python
// codepoint scan exactly; Unicode line separators survive (multi-line
// `detail` is allowed and they are not ASCII line breaks).
bool is_ascii_space(char character)
{
    return character == ' '
        || (character >= '\t' && character <= '\r');
}

std::string collapse_single_line(const std::string& text)
{
    std::string output;
    output.reserve(text.size());
    bool pending = false;
    for (const char character : text) {
        if (is_ascii_space(character)) {
            pending = true;
            continue;
        }
        if (pending && !output.empty()) {
            output += ' ';
        }
        pending = false;
        output += character;
    }
    return output;
}

std::string truncate_utf8(const std::string& value, std::size_t maximum)
{
    if (value.size() <= maximum) {
        return value;
    }
    const std::string clipped = value.substr(0, maximum - 3);
    std::size_t position = 0;
    while (position < clipped.size()) {
        const text::DecodeResult decoded = text::decode_one(clipped, position);
        if (decoded.status != text::DecodeStatus::Ok) {
            break;
        }
        position += decoded.length;
    }
    return value.substr(0, position) + std::string(kEllipsis);
}

std::string sanitize_text(
    const std::string& raw,
    const std::vector<std::string>& secret_values,
    bool single_line,
    std::size_t maximum,
    std::set<std::string>& removed,
    bool& secrets_redacted)
{
    const std::set<std::string> detected = detect_removals(raw);
    removed.insert(detected.begin(), detected.end());
    const std::string redacted =
        redact_secrets(raw, secret_values, secrets_redacted);
    std::string sanitized = text::sanitize(
        redacted,
        text::SanitizeOptions{
            text::ControlPolicy::ReplacementChar, 8, false});
    if (single_line) {
        sanitized = collapse_single_line(sanitized);
    }
    return truncate_utf8(sanitized, maximum);
}

void require_finite_numbers(const nlohmann::json& value)
{
    if (value.is_number_float()) {
        const double number = value.get<double>();
        if (!std::isfinite(number)) {
            reject("error context must contain exact JSON values");
        }
        return;
    }
    if (value.is_object()) {
        for (const auto& entry : value.items()) {
            require_finite_numbers(entry.value());
        }
        return;
    }
    if (value.is_array()) {
        for (const auto& entry : value) {
            require_finite_numbers(entry);
        }
    }
}

const nlohmann::json& require_member(
    const nlohmann::json& record, const char* key)
{
    const auto found = record.find(key);
    if (found == record.end()) {
        reject(std::string("error record requires the Schema 15.1 mandatory "
                           "field: ")
               + key);
    }
    return *found;
}

void require_string_member(
    const nlohmann::json& record, const char* key, std::size_t maximum)
{
    const nlohmann::json& value = require_member(record, key);
    if (!value.is_string()) {
        reject(std::string("error record ") + key + " must be a string");
    }
    const std::string text = value.get<std::string>();
    if (!text::is_valid_utf8(text)) {
        reject(std::string("error record ") + key + " must be valid Unicode");
    }
    if (text.size() > maximum) {
        reject(
            std::string("error record ") + key + " exceeds "
            + std::to_string(maximum) + " UTF-8 bytes");
    }
}

std::uint64_t require_sequence_counter(
    const nlohmann::json& sequence, const char* key)
{
    const auto found = sequence.find(key);
    if (found == sequence.end() || found->is_null()) {
        return 0;
    }
    if (!found->is_number_integer() || found->is_number_float()
        || found->is_boolean() || !found->is_number_unsigned()) {
        reject(
            std::string("error record sequence ") + key
            + " must be an integer in 0..18446744073709551615");
    }
    return found->get<std::uint64_t>();
}

bool sequence_key_present(const nlohmann::json& sequence, const char* key)
{
    const auto found = sequence.find(key);
    return found != sequence.end() && !found->is_null();
}

} // namespace

const char* error_scope_name(ErrorScope scope)
{
    switch (scope) {
    case ErrorScope::Property:
        return "property";
    case ErrorScope::Widget:
        return "widget";
    case ErrorScope::Provider:
        return "provider";
    case ErrorScope::View:
        return "view";
    case ErrorScope::Backend:
        return "backend";
    case ErrorScope::Application:
        return "application";
    }
    return "property";
}

bool error_scope_from_string(const std::string& text, ErrorScope& out)
{
    for (const ErrorScope scope : {
             ErrorScope::Property,
             ErrorScope::Widget,
             ErrorScope::Provider,
             ErrorScope::View,
             ErrorScope::Backend,
             ErrorScope::Application,
         }) {
        if (text == error_scope_name(scope)) {
            out = scope;
            return true;
        }
    }
    return false;
}

const char* error_category_name(ErrorCategory category)
{
    switch (category) {
    case ErrorCategory::Runtime:
        return "runtime";
    case ErrorCategory::Config:
        return "config";
    case ErrorCategory::Protocol:
        return "protocol";
    case ErrorCategory::Io:
        return "io";
    case ErrorCategory::Capability:
        return "capability";
    }
    return "runtime";
}

bool error_category_from_string(const std::string& text, ErrorCategory& out)
{
    for (const ErrorCategory category : {
             ErrorCategory::Runtime,
             ErrorCategory::Config,
             ErrorCategory::Protocol,
             ErrorCategory::Io,
             ErrorCategory::Capability,
         }) {
        if (text == error_category_name(category)) {
            out = category;
            return true;
        }
    }
    return false;
}

ErrorCategory error_scope_abi_category(ErrorScope scope)
{
    switch (scope) {
    case ErrorScope::Property:
        return ErrorCategory::Config;
    case ErrorScope::Widget:
    case ErrorScope::View:
    case ErrorScope::Application:
        return ErrorCategory::Runtime;
    case ErrorScope::Provider:
    case ErrorScope::Backend:
        return ErrorCategory::Io;
    }
    return ErrorCategory::Runtime;
}

namespace {

std::string validate_message(const std::string& message)
{
    return require_bounded_text("error message", message, Error::kMaxMessageBytes);
}

} // namespace

Error::Error(std::string message)
    : Error(std::move(message), Options(), nlohmann::json())
{
}

Error::Error(std::string message, const Options& options)
    : Error(std::move(message), options, nlohmann::json())
{
}

Error::Error(
    std::string message, const Options& options, nlohmann::json attestation)
    : std::runtime_error(validate_message(message))
{
    std::set<std::string> removed;
    bool secrets_redacted = false;

    if (!options.secret_values.empty()) {
        if (options.secret_values.size() > kMaxSecretValues) {
            reject("error secret values must not exceed 64 entries");
        }
        for (const std::string& value : options.secret_values) {
            if (value.empty() || !text::is_valid_utf8(value)) {
                reject("error secret values must be non-empty strings");
            }
            if (value.size() > kMaxSecretValueBytes) {
                reject("error secret values must not exceed 4096 UTF-8 bytes");
            }
        }
    }
    const std::vector<std::string>& secret_values = options.secret_values;

    code_ = options.code.empty() ? std::string(kDefaultCode) : options.code;
    require_bounded_text("error code", code_, kMaxCodeBytes);
    if (!valid_code_grammar(code_)) {
        reject("error code must be a stable dotted or catalog identifier");
    }
    category_ = options.category;
    scope_ = options.scope;
    retry_safe_ = options.retry_safe;

    // Schema 15.1 text fields, sanitized in the shared pipeline order:
    // detect removals on raw text, redact secrets, strip escapes and
    // replace controls, collapse (summary only), truncate deterministically.
    const std::string& raw_summary =
        options.summary.empty() ? message : options.summary;
    require_free_text("error summary", raw_summary);
    summary_ = sanitize_text(
        raw_summary, secret_values, true, kMaxSummaryBytes, removed, secrets_redacted);
    if (summary_.empty()) {
        summary_ = std::string(kReplacementUtf8);
    }

    const std::string& raw_detail =
        options.detail.empty() ? message : options.detail;
    require_free_text("error detail", raw_detail);
    detail_ = sanitize_text(
        raw_detail, secret_values, false, kMaxDetailBytes, removed, secrets_redacted);
    if (detail_.empty()) {
        detail_ = std::string(kReplacementUtf8);
    }

    remediation_ = options.remediation.empty() ? std::string(kDefaultRemediation)
                                               : options.remediation;
    require_bounded_text("error remediation", remediation_, kMaxRemediationBytes);
    remediation_ = sanitize_text(
        remediation_,
        secret_values,
        true,
        kMaxRemediationBytes,
        removed,
        secrets_redacted);

    if (!options.context.is_object()) {
        reject("error context must be a mapping");
    }
    require_finite_numbers(options.context);
    context_ = nlohmann::json::parse(options.context.dump());
    if (context_.dump().size() > kMaxContextBytes) {
        reject(
            "error context exceeds " + std::to_string(kMaxContextBytes)
            + " UTF-8 bytes");
    }
    if (!options.address.empty()) {
        context_["address"] = require_bounded_text(
            "error address", options.address, kMaxAddressBytes);
    }
    if (!options.source.empty()) {
        context_["source"] = require_bounded_text(
            "error source", options.source, kMaxSourceBytes);
    }
    if (!options.stable_id.empty()) {
        context_["stable_id"] = require_bounded_text(
            "error stable id", options.stable_id, kMaxStableIdBytes);
    }
    const auto context_address = context_.find("address");
    if (context_address != context_.end() && context_address->is_string()) {
        object_address_ = sanitize_text(
            require_free_text(
                "error object address", context_address->get<std::string>()),
            secret_values,
            true,
            kMaxAddressBytes,
            removed,
            secrets_redacted);
    }
    const auto context_stable_id = context_.find("stable_id");
    if (context_stable_id != context_.end() && context_stable_id->is_string()) {
        object_stable_id_ = sanitize_text(
            require_free_text(
                "error object stable id", context_stable_id->get<std::string>()),
            secret_values,
            true,
            kMaxStableIdBytes,
            removed,
            secrets_redacted);
    }

    if (!options.trace_id.empty()) {
        trace_id_ = sanitize_text(
            require_bounded_text(
                "error trace id", options.trace_id, kMaxTraceIdBytes),
            secret_values,
            true,
            kMaxTraceIdBytes,
            removed,
            secrets_redacted);
    }

    if (!options.lifecycle_state.empty()) {
        lifecycle_state_ = sanitize_text(
            require_bounded_text(
                "error lifecycle state", options.lifecycle_state, kMaxLifecycleBytes),
            secret_values,
            true,
            kMaxLifecycleBytes,
            removed,
            secrets_redacted);
    }

    for (const auto& entry : options.sequence) {
        if (entry.first != "event" && entry.first != "command"
            && entry.first != "sample") {
            reject(
                "error sequence keys are closed to event, command, and sample");
        }
    }
    sequence_ = options.sequence;

    if (options.config_source.has_value()) {
        ErrorConfigSource source = *options.config_source;
        source.file = sanitize_text(
            require_bounded_text(
                "error config source file", source.file, kMaxConfigFileBytes),
            secret_values,
            true,
            kMaxConfigFileBytes,
            removed,
            secrets_redacted);
        config_source_ = source;
    }

    if (options.causes.size() > kMaxCauseDepth) {
        reject("error cause chain must not exceed 8 entries");
    }
    for (const ErrorCause& cause : options.causes) {
        ErrorCause sanitized_cause;
        sanitized_cause.type = sanitize_text(
            require_bounded_text("error cause type", cause.type, kMaxCauseTypeBytes),
            secret_values,
            true,
            kMaxCauseTypeBytes,
            removed,
            secrets_redacted);
        sanitized_cause.message = sanitize_text(
            require_free_text("error cause message", cause.message),
            secret_values,
            false,
            kMaxCauseMessageBytes,
            removed,
            secrets_redacted);
        causes_.push_back(std::move(sanitized_cause));
    }

    sanitized_.applied = true;
    sanitized_.removed.assign(removed.begin(), removed.end());
    sanitized_.secrets_redacted = secrets_redacted;
    if (attestation.is_object()) {
        record_attestation_ = std::move(attestation);
    }
}

nlohmann::json Error::to_error_record() const
{
    nlohmann::json record = nlohmann::json::object();
    record["schema"] = kSchema;
    record["code"] = code_;
    record["category"] = error_scope_name(scope_);
    record["summary"] = summary_;
    record["detail"] = detail_;
    if (object_address_.has_value() || object_stable_id_.has_value()
        || config_source_.has_value()) {
        nlohmann::json object = nlohmann::json::object();
        if (object_address_.has_value()) {
            object["address"] = *object_address_;
        }
        if (object_stable_id_.has_value()) {
            object["stableId"] = *object_stable_id_;
        }
        if (config_source_.has_value()) {
            object["configSource"] = {
                {"file", config_source_->file},
                {"line", config_source_->line},
                {"column", config_source_->column},
            };
        }
        record["object"] = object;
    }
    if (lifecycle_state_.has_value()) {
        record["lifecycleState"] = *lifecycle_state_;
    }
    if (!sequence_.empty()) {
        nlohmann::json sequence = nlohmann::json::object();
        for (const char* key : {"event", "command", "sample"}) {
            const auto found = sequence_.find(key);
            sequence[key] = found == sequence_.end()
                ? nlohmann::json()
                : nlohmann::json(found->second);
        }
        record["sequence"] = sequence;
    }
    record["traceId"] = trace_id_;
    if (!causes_.empty()) {
        nlohmann::json chain = nlohmann::json::array();
        for (const ErrorCause& cause : causes_) {
            chain.push_back({{"type", cause.type}, {"message", cause.message}});
        }
        record["causeChain"] = chain;
    }
    record["retrySafe"] = retry_safe_;
    record["remediation"] = remediation_;
    if (record_attestation_.has_value()) {
        record["sanitized"] = *record_attestation_;
    } else {
        record["sanitized"] = {
            {"applied", sanitized_.applied},
            {"removed", sanitized_.removed},
            {"secretsRedacted", sanitized_.secrets_redacted},
        };
    }
    return record;
}

std::string Error::serialize() const
{
    return to_error_record().dump();
}

Error::AbiErrorObject Error::to_abi_error_object() const
{
    AbiErrorObject abi;
    abi.code = code_;
    abi.category = abi_category();
    abi.retryable = retry_safe_ ? 1 : 0;
    abi.message = what();
    if (context_.is_object() && !context_.empty()) {
        abi.context_json = context_.dump();
    }
    return abi;
}

void Error::validate_error_record(const nlohmann::json& record)
{
    if (!record.is_object()) {
        reject("error record must be a mapping");
    }
    static const char* kClosedKeys[] = {
        "schema",      "code",     "category",  "summary",   "detail",
        "object",      "lifecycleState", "sequence", "traceId", "causeChain",
        "retrySafe",   "remediation", "sanitized",
    };
    for (const auto& entry : record.items()) {
        bool known = false;
        for (const char* key : kClosedKeys) {
            if (entry.key() == key) {
                known = true;
                break;
            }
        }
        if (!known) {
            reject("error record fields are closed to Schema 15.1");
        }
    }
    const nlohmann::json& schema = require_member(record, "schema");
    if (!schema.is_string() || schema.get<std::string>() != kSchema) {
        reject("error record schema must be avui.error/v1");
    }
    const nlohmann::json& code = require_member(record, "code");
    require_string_member(record, "code", kMaxCodeBytes);
    if (!valid_code_grammar(code.get<std::string>())) {
        reject("error record code must be a stable dotted or catalog identifier");
    }
    const nlohmann::json& category = require_member(record, "category");
    ErrorScope parsed_scope = ErrorScope::Property;
    if (!category.is_string()
        || !error_scope_from_string(category.get<std::string>(), parsed_scope)) {
        reject("error record category must be a Table 15.1 scope");
    }
    require_string_member(record, "summary", kMaxSummaryBytes);
    const std::string summary = record["summary"].get<std::string>();
    if (summary.find('\n') != std::string::npos
        || summary.find('\r') != std::string::npos) {
        reject("error record summary must be single-line");
    }
    require_string_member(record, "detail", kMaxDetailBytes);
    require_string_member(record, "traceId", kMaxTraceIdBytes);
    require_string_member(record, "remediation", kMaxRemediationBytes);
    const nlohmann::json& retry_safe = require_member(record, "retrySafe");
    if (!retry_safe.is_boolean()) {
        reject("error record retrySafe must be a boolean");
    }
    const nlohmann::json& sanitized = require_member(record, "sanitized");
    if (!sanitized.is_object()) {
        reject("error record sanitized must be a mapping");
    }
    const auto applied = sanitized.find("applied");
    if (applied == sanitized.end() || !applied->is_boolean()) {
        reject("error record sanitized applied must be a boolean");
    }
    const auto secrets_redacted = sanitized.find("secretsRedacted");
    if (secrets_redacted == sanitized.end() || !secrets_redacted->is_boolean()) {
        reject("error record sanitized secretsRedacted must be a boolean");
    }
    const auto removed = sanitized.find("removed");
    if (removed == sanitized.end() || !removed->is_array()) {
        reject("error record sanitized removed must contain only known tokens");
    }
    for (const auto& token : *removed) {
        if (!token.is_string()
            || (token.get<std::string>() != kRemovedControl
                && token.get<std::string>() != kRemovedEscape
                && token.get<std::string>() != kRemovedOsc)) {
            reject("error record sanitized removed must contain only known tokens");
        }
    }
    const auto lifecycle_state = record.find("lifecycleState");
    if (lifecycle_state != record.end() && !lifecycle_state->is_null()) {
        if (!lifecycle_state->is_string()) {
            reject("error record lifecycleState must be a string");
        }
        require_string_member(record, "lifecycleState", kMaxLifecycleBytes);
    }
    const auto sequence = record.find("sequence");
    if (sequence != record.end() && !sequence->is_null()) {
        if (!sequence->is_object()) {
            reject("error record sequence must be a mapping");
        }
        for (const auto& entry : sequence->items()) {
            if (entry.key() != "event" && entry.key() != "command"
                && entry.key() != "sample") {
                reject(
                    "error record sequence keys are closed to event, command, "
                    "sample");
            }
        }
        bool present = false;
        for (const char* key : {"event", "command", "sample"}) {
            if (sequence_key_present(*sequence, key)) {
                present = true;
                require_sequence_counter(*sequence, key);
            }
        }
        if (!present) {
            reject("error record sequence must contain at least one counter");
        }
    }
    const auto error_object = record.find("object");
    if (error_object != record.end() && !error_object->is_null()) {
        if (!error_object->is_object()) {
            reject("error record object must be a mapping");
        }
        for (const auto& entry : error_object->items()) {
            if (entry.key() != "address" && entry.key() != "stableId"
                && entry.key() != "configSource") {
                reject(
                    "error record object keys are closed to address, stableId, "
                    "configSource");
            }
        }
        const auto address = error_object->find("address");
        if (address != error_object->end() && !address->is_null()) {
            if (!address->is_string()) {
                reject("error record object address must be a string");
            }
            if (address->get<std::string>().size() > kMaxAddressBytes) {
                reject(
                    "error record object address exceeds 1024 UTF-8 bytes");
            }
        }
        const auto stable_id = error_object->find("stableId");
        if (stable_id != error_object->end() && !stable_id->is_null()) {
            if (!stable_id->is_string()) {
                reject("error record object stableId must be a string");
            }
            if (stable_id->get<std::string>().size() > kMaxStableIdBytes) {
                reject("error record object stableId exceeds 256 UTF-8 bytes");
            }
        }
        const auto config_source = error_object->find("configSource");
        if (config_source != error_object->end() && !config_source->is_null()) {
            if (!config_source->is_object()) {
                reject("error record object configSource must be a mapping");
            }
            for (const auto& entry : config_source->items()) {
                if (entry.key() != "file" && entry.key() != "line"
                    && entry.key() != "column") {
                    reject(
                        "error record configSource requires exactly file, line, "
                        "column");
                }
            }
            if (config_source->size() != 3) {
                reject(
                    "error record configSource requires exactly file, line, "
                    "column");
            }
            const auto file = config_source->find("file");
            if (file == config_source->end() || !file->is_string()) {
                reject("error record configSource file must be a string");
            }
            if (file->get<std::string>().size() > kMaxConfigFileBytes) {
                reject("error record configSource file exceeds 512 UTF-8 bytes");
            }
            for (const char* key : {"line", "column"}) {
                const auto position = config_source->find(key);
                if (position == config_source->end() || !position->is_number_unsigned()
                    || position->get<std::uint64_t>()
                        > static_cast<std::uint64_t>(kMaxSourcePosition)) {
                    reject(
                        std::string("error record configSource ") + key
                        + " must be an integer in 0..4294967295");
                }
            }
        }
    }
    const auto cause_chain = record.find("causeChain");
    if (cause_chain != record.end() && !cause_chain->is_null()) {
        if (!cause_chain->is_array()) {
            reject("error record causeChain must be a list");
        }
        if (cause_chain->size() > kMaxCauseDepth) {
            reject("error record causeChain exceeds 8 entries");
        }
        for (const auto& cause : *cause_chain) {
            if (!cause.is_object() || cause.size() != 2
                || !cause.contains("type") || !cause.contains("message")) {
                reject("error record cause entries require exactly type and message");
            }
            if (!cause["type"].is_string()) {
                reject("error record cause type must be a string");
            }
            if (cause["type"].get<std::string>().size() > kMaxCauseTypeBytes) {
                reject("error record cause type exceeds 128 UTF-8 bytes");
            }
            if (!cause["message"].is_string()) {
                reject("error record cause message must be a string");
            }
            if (cause["message"].get<std::string>().size()
                > kMaxCauseMessageBytes) {
                reject("error record cause message exceeds 1024 UTF-8 bytes");
            }
        }
    }
}

Error Error::from_record(const nlohmann::json& record)
{
    validate_error_record(record);
    Options options;
    options.code = record["code"].get<std::string>();
    error_scope_from_string(record["category"].get<std::string>(), options.scope);
    options.retry_safe = record["retrySafe"].get<bool>();
    options.summary = record["summary"].get<std::string>();
    options.detail = record["detail"].get<std::string>();
    options.remediation = record["remediation"].get<std::string>();
    options.trace_id = record["traceId"].get<std::string>();
    const auto lifecycle_state = record.find("lifecycleState");
    if (lifecycle_state != record.end() && lifecycle_state->is_string()) {
        options.lifecycle_state = lifecycle_state->get<std::string>();
    }
    const auto error_object = record.find("object");
    if (error_object != record.end() && error_object->is_object()) {
        const auto address = error_object->find("address");
        if (address != error_object->end() && address->is_string()) {
            options.address = address->get<std::string>();
        }
        const auto stable_id = error_object->find("stableId");
        if (stable_id != error_object->end() && stable_id->is_string()) {
            options.stable_id = stable_id->get<std::string>();
        }
        const auto config_source = error_object->find("configSource");
        if (config_source != error_object->end() && config_source->is_object()) {
            ErrorConfigSource source;
            source.file = (*config_source)["file"].get<std::string>();
            source.line = (*config_source)["line"].get<std::uint32_t>();
            source.column = (*config_source)["column"].get<std::uint32_t>();
            options.config_source = source;
        }
    }
    const auto sequence = record.find("sequence");
    if (sequence != record.end() && sequence->is_object()) {
        for (const char* key : {"event", "command", "sample"}) {
            if (sequence_key_present(*sequence, key)) {
                options.sequence[key] =
                    require_sequence_counter(*sequence, key);
            }
        }
    }
    const auto cause_chain = record.find("causeChain");
    if (cause_chain != record.end() && cause_chain->is_array()) {
        for (const auto& cause : *cause_chain) {
            options.causes.push_back(ErrorCause{
                cause["type"].get<std::string>(),
                cause["message"].get<std::string>(),
            });
        }
    }
    return Error(
        record["summary"].get<std::string>(), options, record["sanitized"]);
}

Error Error::from_record(std::string_view bytes)
{
    nlohmann::json record;
    try {
        record = nlohmann::json::parse(bytes);
    } catch (const nlohmann::json::parse_error&) {
        throw std::invalid_argument("error record must be canonical JSON");
    }
    return from_record(record);
}

} // namespace avui
