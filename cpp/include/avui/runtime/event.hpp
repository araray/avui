// AVUI normalized event record — Schema 5.3 `avui.event/v1` (AVUI-EVT-001)
// and the fixed taxonomy of Table 5.9 (AVUI-EVT-003). Events are immutable,
// JSON-serializable at emit time (AVUI-EVT-002), carry an application-monotonic
// `seq` and a monotonic-clock `ts_ms` (virtual time in tests, §5.6.4).
//
// Lives in avui::runtime because the sequence domain and the clock are
// runtime-owned (file 03, §4.4.1/§4.4.4); backends deliver these records
// from their input streams. Routing/dispatch is M2 (AVUI-EVT-006) and
// deliberately absent here.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/scheduler.hpp>

namespace avui {

enum class EventErrorKind : std::uint8_t {
    InvalidShape,
    InvalidType,
    InvalidPayload,
    InvalidAddress,
    InvalidModifier,
    ReservedNamespace,
};

// Typed event-record error (taxonomy, payload, address, or shape violation).
class EventError : public Error {
public:
    EventError(EventErrorKind kind, std::string message)
        : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()), kind_(kind) {}

    EventErrorKind kind() const noexcept { return kind_; }

private:
    EventErrorKind kind_;
};

// Routing phase (§5.6.4). Only `Target` and `Direct` are meaningful before
// the M2 router exists.
enum class EventPhase : std::uint8_t { Capture, Target, Bubble, Direct };

const char* to_string(EventPhase phase);
bool event_phase_from_string(const std::string& s, EventPhase& out);

// The normalized, immutable event record (Schema 5.3, AVUI-EVT-001).
struct Event {
    static constexpr const char* kSchema = "avui.event/v1";

    std::string type; // dotted, namespaced, from Table 5.9
    std::uint64_t seq = 0; // application-monotonic (assigned at emission)
    std::int64_t ts_ms = 0; // monotonic-clock milliseconds (virtual in tests)
    std::string source;     // emitting role or backend, e.g. "backend:headless"
    std::optional<std::string> target; // avui:// address or null (broadcast)
    nlohmann::json payload = nullptr;  // JSON-serializable (AVUI-EVT-002)
    std::vector<std::string> modifiers; // sorted subset of shift/ctrl/alt/meta
    EventPhase phase = EventPhase::Target;
    bool handled = false;            // mutated only via §5.6.6 routing (M2)
    bool default_prevented = false;  // ditto
    std::string trace_id;            // correlation across files 10/13

    // Throws EventError unless every Schema 5.3 field and the recursively
    // bounded payload are valid. Modifiers must already be sorted and unique.
    void validate() const;

    // Canonical JSON (Schema 5.3); deterministic like DisplayList JSON.
    nlohmann::json to_json() const;
    std::string serialize() const { return to_json().dump(); }
    static Event from_json(const nlohmann::json& j); // throws EventError
    static Event deserialize(const std::string& bytes);
};

// --- Taxonomy (Table 5.9, AVUI-EVT-003) ---

// True when `type` is a member of the fixed taxonomy: an exact Table 5.9
// name, a `focus.scope.*` name, or a `user.*` name.
bool valid_event_type(std::string_view type);

// True for the reserved `user.*` namespace (DS:EVT-002): the framework never
// emits there, so application events are always distinguishable.
bool is_user_event_type(std::string_view type);

// Sort + dedup a modifier set; throws EventError on names outside
// {shift, ctrl, alt, meta} (§5.6.4).
std::vector<std::string> normalize_modifiers(std::vector<std::string> mods);

// Framework emitters may only use the fixed taxonomy. Application emitters
// additionally own the reserved `user.*` namespace (DS:EVT-002).
enum class EventEmitterOrigin : std::uint8_t { Framework, Application };

// Emission helper: assigns `seq` from the Application sequence domain and
// `ts_ms` from a monotonic Clock (VirtualClock in tests), normalizes the
// modifier set, and validates the record before returning it (fail fast,
// AVUI-EVT-002).
class EventEmitter {
public:
    EventEmitter(std::function<std::uint64_t()> seq_source, const Clock& clock,
                 std::string source,
                 EventEmitterOrigin origin = EventEmitterOrigin::Framework);

    Event emit(std::string type, nlohmann::json payload = nullptr,
               std::optional<std::string> target = std::nullopt,
               EventPhase phase = EventPhase::Target,
               std::vector<std::string> modifiers = {},
               std::string trace_id = {}) const;

    const std::string& source() const { return source_; }
    // The monotonic clock ts_ms is stamped from; the router reuses it for
    // slow-handler measurement (AVUI-PERF-004) under virtual time in tests.
    const Clock& clock() const { return clock_; }

private:
    std::function<std::uint64_t()> seq_source_;
    const Clock& clock_;
    std::string source_;
    EventEmitterOrigin origin_;
};

} // namespace avui
