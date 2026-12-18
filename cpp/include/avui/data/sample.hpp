// Provider sample envelope — Schema 7.1 `avui.sample/v1` (AVUI-DAT-009,
// file 06 §7.1.3). Every provider sample travels in this typed, immutable
// envelope so bindings can reason about freshness, order, provenance, and
// quality instead of receiving unqualified values.
//
// Invariants (AVUI-DAT-009): `timestamp_ms` is monotonic-clock milliseconds
// and is the ONLY timestamp freshness logic uses (AVUI-RUN-037);
// `wall_timestamp_ms` is display/logging-only and never drives scheduling or
// staleness; `sequence` is strictly monotonic per provider instance (the
// §7.5.3 gap detection consumes it); `source_id` is the provider's avui://
// address, so provenance survives fan-out and coalescing.
//
// JSON encoding is deterministic (lexicographic key order via
// nlohmann::json's ordered object, integers only) — the same canonical
// convention as DisplayList/Event JSON — because the serialized envelope is
// a shared cross-language conformance artifact.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::data {

// Envelope quality (Table 7.5); assigned by the provider manager from the
// lifecycle state and parse results, consumed by freshness presentation
// (§7.6.5).
enum class SampleQuality : std::uint8_t { Good, Stale, Degraded, Error };

const char* to_string(SampleQuality quality) noexcept;
bool sample_quality_from_string(std::string_view s, SampleQuality& out) noexcept;

// Typed envelope error (schema/shape violation).
class SampleError : public Error {
public:
  explicit SampleError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()) {}
};

// The Schema 7.1 envelope record.
struct Sample {
    static constexpr const char* kSchema = "avui.sample/v1";

    // The sample itself: scalar, mapping, or record batch. Per-record buffer
    // identity (§7.5.1) is M3c; the envelope sequence is distinct from it.
    nlohmann::json value;
    // Monotonic-clock milliseconds at production (freshness uses ONLY this).
    std::int64_t timestamp_ms = 0;
    // Wall-clock milliseconds for display/logging only; absent when the
    // application injects no wall clock.
    std::optional<std::int64_t> wall_timestamp_ms;
    // Strictly monotonic per provider instance (assigned by the provider).
    std::uint64_t sequence = 0;
    // The provider's avui:// address (file 02 §3.5).
    std::string source_id;
    SampleQuality quality = SampleQuality::Good;
    // JSON-serializable run facts: exit code, duration, byte/record counts,
    // malformed count, truncation flags (Table 7.5). Secret redaction
    // (AVUI-DAT-040) is the producer's obligation before recording here.
    nlohmann::json metadata = nlohmann::json::object();

    // Throws SampleError on shape violations: wrong schema tag, negative
    // timestamp, an invalid avui:// source_id, or a non-object metadata.
    void validate() const;

    // Canonical JSON (deterministic; `$schema` included like Event/DisplayList).
    nlohmann::json to_json() const;
    std::string serialize() const { return to_json().dump(); }
    static Sample from_json(const nlohmann::json& j); // throws SampleError
    static Sample deserialize(const std::string& bytes);
};

} // namespace avui::data
