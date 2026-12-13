// Normalized event record implementation (Schema 5.3 `avui.event/v1`,
// AVUI-EVT-001/002/003; Table 5.9).
#include <avui/runtime/event.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <limits>

#include <avui/core/address.hpp>
#include <avui/text/utf8.hpp>

namespace avui {
namespace {

constexpr std::size_t kMaxEventJsonDepth = 64;
constexpr std::size_t kMaxEventJsonNodes = 100'000;

[[noreturn]] void fail(EventErrorKind kind, const std::string& what) {
    throw EventError(kind, "avui::Event: " + what);
}

std::string require_string(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_string()) {
        fail(EventErrorKind::InvalidShape,
             std::string("field '") + key + "' must be a string");
    }
    return v.get<std::string>();
}

bool require_bool(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_boolean()) {
        fail(EventErrorKind::InvalidShape,
             std::string("field '") + key + "' must be a boolean");
    }
    return v.get<bool>();
}

// Exact Table 5.9 names (AVUI-EVT-003). `focus.scope.*` and `user.*` are
// prefixes and handled separately.
constexpr std::array<const char*, 74> kTaxonomy = {
    "app.lifecycle.changed",
    "view.state.changed",
    "view.activated",
    "view.deactivated",
    "view.available",
    "view.unavailable",
    "view.revived",
    "view.wip.timeout",
    "view.worker.died",
    "view.terminated",
    "view.resized",
    "input.key.pressed",
    "input.key.unhandled",
    "input.text",
    "input.paste",
    "input.mouse.pressed",
    "input.mouse.moved",
    "input.mouse.released",
    "input.mouse.wheel",
    "focus.request",
    "focus.in",
    "focus.out",
    "focus.within",
    "focus.trap.empty",
    "focus.trap.violation",
    "command.invoked",
    "command.completed",
    "command.failed",
    "command.cancelled",
    "provider.state.changed",
    "provider.sample",
    "timer.fired",
    "widget.activated", // file 05 Button semantic event (AVUI-WID-013)
    "text.changed",
    "text.submitted",
    "text.validation_failed",
    "view.searched",
    "view.follow_paused",
    "view.follow_resumed",
    "markdown.link_activated",
    "list.selection_changed",
    "list.item_activated",
    "list.filter_changed",
    "table.selection_changed",
    "table.sort_changed",
    "table.filter_changed",
    "table.cell_activated",
    "form.value_changed", // file 05 form controls (AVUI-WID-023)
    "tree.node_expanded",
    "tree.node_collapsed",
    "tree.selection_changed",
    "tree.branch_error",
    "select.chosen",
    "menu.invoked",
    "palette.invoked",
    "completion.accepted",
    "dialog.opened",
    "dialog.closed",
    "notification.posted",
    "notification.expired",
    "notification.acknowledged",
    "approval.requested",
    "approval.presented",
    "approval.decided",
    "approval.timed_out",
    "approval.withdrawn",
    "session.connecting",
    "session.authenticated",
    "session.rejected",
    "session.active",
    "session.paused",
    "session.resumed",
    "session.quarantined",
    "session.disconnected",
};

// Dotted segments must be non-empty lowercase [a-z0-9_]+ (Schema 5.3 type
// discipline; keeps the taxonomy grep-able and typo-resistant).
bool well_formed_dotted(std::string_view type) {
    if (type.empty() || type.front() == '.' || type.back() == '.') {
        return false;
    }
    for (const char c : type) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                        c == '_' || c == '.';
        if (!ok) {
            return false;
        }
    }
    return type.find("..") == std::string_view::npos;
}

bool valid_modifier(const std::string& m) {
    return m == "shift" || m == "ctrl" || m == "alt" || m == "meta";
}

bool exact_event_json(const nlohmann::json& value, std::size_t depth,
                      std::size_t& nodes, std::string& error) {
    ++nodes;
    if (nodes > kMaxEventJsonNodes || depth > kMaxEventJsonDepth) {
        error = "JSON value exceeds structural bounds";
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned()) {
        return true;
    }
    if (value.is_number_float()) {
        if (!std::isfinite(value.get<double>())) {
            error = "non-finite JSON number";
            return false;
        }
        return true;
    }
    if (value.is_string()) {
        if (!text::is_valid_utf8(value.get_ref<const std::string&>())) {
            error = "invalid UTF-8 JSON string";
            return false;
        }
        return true;
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!exact_event_json(item, depth + 1, nodes, error)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            if (!text::is_valid_utf8(key)) {
                error = "invalid UTF-8 JSON object key";
                return false;
            }
            if (!exact_event_json(item, depth + 1, nodes, error)) {
                return false;
            }
        }
        return true;
    }
    error = "unsupported JSON value";
    return false;
}

void validate_payload(const nlohmann::json& payload) {
    std::size_t nodes = 0;
    std::string error;
    if (!exact_event_json(payload, 0, nodes, error)) {
        fail(EventErrorKind::InvalidPayload,
             "payload is not exact bounded JSON: " + error);
    }
}

bool valid_phase(EventPhase phase) {
    switch (phase) {
    case EventPhase::Capture:
    case EventPhase::Target:
    case EventPhase::Bubble:
    case EventPhase::Direct:
        return true;
    }
    return false;
}

constexpr std::array<const char*, 12> kEventKeys = {
    "$schema", "type", "seq", "ts_ms", "source", "target", "payload",
    "modifiers", "phase", "handled", "default_prevented", "trace_id"};

} // namespace

const char* to_string(EventPhase phase) {
    switch (phase) {
    case EventPhase::Capture:
        return "capture";
    case EventPhase::Target:
        return "target";
    case EventPhase::Bubble:
        return "bubble";
    case EventPhase::Direct:
        return "direct";
    }
    return "target";
}

bool event_phase_from_string(const std::string& s, EventPhase& out) {
    if (s == "capture") {
        out = EventPhase::Capture;
    } else if (s == "target") {
        out = EventPhase::Target;
    } else if (s == "bubble") {
        out = EventPhase::Bubble;
    } else if (s == "direct") {
        out = EventPhase::Direct;
    } else {
        return false;
    }
    return true;
}

bool valid_event_type(std::string_view type) {
    if (!well_formed_dotted(type)) {
        return false;
    }
    for (const char* name : kTaxonomy) {
        if (type == name) {
            return true;
        }
    }
    if (type == "layout.oscillation" || type == "widget.collapsed" ||
        type == "widget.error" || type == "runtime.queue.overflow") {
        return true;
    }
    // Prefix-governed namespaces (Table 5.9): focus.scope.* and the reserved
    // user.* namespace.
    if (type.rfind("focus.scope.", 0) == 0 && type.size() > 12) {
        return true;
    }
    return is_user_event_type(type);
}

bool is_user_event_type(std::string_view type) {
    return type.rfind("user.", 0) == 0 && type.size() > 5 &&
           well_formed_dotted(type);
}

std::vector<std::string> normalize_modifiers(std::vector<std::string> mods) {
    for (const auto& m : mods) {
        if (!valid_modifier(m)) {
            fail(EventErrorKind::InvalidModifier,
                 "modifier '" + m +
                     "' is not in {shift, ctrl, alt, meta}");
        }
    }
    std::sort(mods.begin(), mods.end());
    mods.erase(std::unique(mods.begin(), mods.end()), mods.end());
    return mods;
}

void Event::validate() const {
    if (!valid_event_type(type)) {
        fail(EventErrorKind::InvalidType,
             "type '" + type + "' is not in the Table 5.9 taxonomy");
    }
    if (ts_ms < 0) {
        fail(EventErrorKind::InvalidShape,
             "field 'ts_ms' must be non-negative");
    }
    if (!text::is_valid_utf8(source)) {
        fail(EventErrorKind::InvalidShape,
             "field 'source' must be valid UTF-8");
    }
    if (target.has_value() && !::avui::validate(*target)) {
        fail(EventErrorKind::InvalidAddress,
             "target '" + *target + "' is not a valid avui:// address");
    }
    validate_payload(payload);
    if (normalize_modifiers(modifiers) != modifiers) {
        fail(EventErrorKind::InvalidModifier,
             "field 'modifiers' must be sorted and unique");
    }
    if (!valid_phase(phase)) {
        fail(EventErrorKind::InvalidShape, "field 'phase' is invalid");
    }
    if (!text::is_valid_utf8(trace_id)) {
        fail(EventErrorKind::InvalidShape,
             "field 'trace_id' must be valid UTF-8");
    }
}

nlohmann::json Event::to_json() const {
    validate();
    return nlohmann::json{
        {"$schema", kSchema},
        {"type", type},
        {"seq", seq},
        {"ts_ms", ts_ms},
        {"source", source},
        {"target",
         target.has_value() ? nlohmann::json(*target) : nlohmann::json(nullptr)},
        {"payload", payload},
        {"modifiers", modifiers},
        {"phase", to_string(phase)},
        {"handled", handled},
        {"default_prevented", default_prevented},
        {"trace_id", trace_id}};
}

Event Event::from_json(const nlohmann::json& j) try {
    if (!j.is_object()) {
        fail(EventErrorKind::InvalidShape, "event must be an object");
    }
    if (j.size() != kEventKeys.size()) {
        fail(EventErrorKind::InvalidShape,
             "event must contain exactly the 12 Schema 5.3 fields");
    }
    for (const char* key : kEventKeys) {
        if (!j.contains(key)) {
            fail(EventErrorKind::InvalidShape,
                 std::string("missing field '") + key + "'");
        }
    }
    if (require_string(j, "$schema") != kSchema) {
        fail(EventErrorKind::InvalidShape,
             "schema must be 'avui.event/v1'");
    }
    Event e;
    e.type = require_string(j, "type");
    const auto& seq = j.at("seq");
    if (seq.is_number_unsigned()) {
        e.seq = seq.get<std::uint64_t>();
    } else if (seq.is_number_integer()) {
        const auto value = seq.get<std::int64_t>();
        if (value < 0) {
            fail(EventErrorKind::InvalidShape,
                 "field 'seq' must be an unsigned integer");
        }
        e.seq = static_cast<std::uint64_t>(value);
    } else {
        fail(EventErrorKind::InvalidShape,
             "field 'seq' must be an unsigned integer");
    }
    const auto& ts = j.at("ts_ms");
    if (ts.is_number_unsigned()) {
        const auto value = ts.get<std::uint64_t>();
        if (value >
            static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max())) {
            fail(EventErrorKind::InvalidShape,
                 "field 'ts_ms' exceeds the signed 64-bit domain");
        }
        e.ts_ms = static_cast<std::int64_t>(value);
    } else if (ts.is_number_integer()) {
        e.ts_ms = ts.get<std::int64_t>();
    } else {
        fail(EventErrorKind::InvalidShape,
             "field 'ts_ms' must be an integer");
    }
    e.source = require_string(j, "source");
    const auto& target = j.at("target");
    if (!target.is_null()) {
        if (!target.is_string()) {
            fail(EventErrorKind::InvalidShape,
                 "field 'target' must be a string or null");
        }
        e.target = target.get<std::string>();
    }
    e.payload = j.at("payload");
    if (!j.at("modifiers").is_array()) {
        fail(EventErrorKind::InvalidShape,
             "field 'modifiers' must be an array");
    }
    for (const auto& m : j.at("modifiers")) {
        if (!m.is_string()) {
            fail(EventErrorKind::InvalidShape,
                 "field 'modifiers' entries must be strings");
        }
        e.modifiers.push_back(m.get<std::string>());
    }
    if (!event_phase_from_string(require_string(j, "phase"), e.phase)) {
        fail(EventErrorKind::InvalidShape, "unknown phase");
    }
    e.handled = require_bool(j, "handled");
    e.default_prevented = require_bool(j, "default_prevented");
    e.trace_id = require_string(j, "trace_id");
    e.validate(); // round-tripped records obey the same invariants
    return e;
} catch (const nlohmann::json::exception& ex) {
    // Missing/ill-typed fields surface as the typed event error.
    fail(EventErrorKind::InvalidShape,
         std::string("malformed event JSON: ") + ex.what());
}

Event Event::deserialize(const std::string& bytes) {
    try {
        return from_json(nlohmann::json::parse(bytes));
    } catch (const EventError&) {
        throw;
    } catch (const nlohmann::json::exception& ex) {
        fail(EventErrorKind::InvalidShape,
             std::string("malformed event JSON: ") + ex.what());
    }
}

EventEmitter::EventEmitter(std::function<std::uint64_t()> seq_source,
                           const Clock& clock, std::string source,
                           EventEmitterOrigin origin)
    : seq_source_(std::move(seq_source)), clock_(clock),
      source_(std::move(source)), origin_(origin) {
    if (!seq_source_) {
        fail(EventErrorKind::InvalidShape,
             "event emitter sequence source must be callable");
    }
    if (source_.empty() || !text::is_valid_utf8(source_)) {
        fail(EventErrorKind::InvalidShape,
             "event emitter source must be non-empty valid UTF-8");
    }
}

Event EventEmitter::emit(std::string type, nlohmann::json payload,
                         std::optional<std::string> target, EventPhase phase,
                         std::vector<std::string> modifiers,
                         std::string trace_id) const {
    if (is_user_event_type(type) &&
        origin_ != EventEmitterOrigin::Application) {
        fail(EventErrorKind::ReservedNamespace,
             "framework emitters may not emit reserved user.* events");
    }
    Event e;
    e.type = std::move(type);
    e.ts_ms = clock_.now_ms();
    e.source = source_;
    e.target = std::move(target);
    e.payload = std::move(payload);
    e.modifiers = normalize_modifiers(std::move(modifiers));
    e.phase = phase;
    e.trace_id = std::move(trace_id);
    e.validate();
    e.seq = seq_source_();
    return e;
}

} // namespace avui
