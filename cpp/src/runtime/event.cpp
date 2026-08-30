// Normalized event record implementation (Schema 5.3 `avui.event/v1`,
// AVUI-EVT-001/002/003; Table 5.9).
#include <avui/runtime/event.hpp>

#include <algorithm>
#include <array>

#include <avui/core/address.hpp>

namespace avui {
namespace {

[[noreturn]] void fail(const std::string& what) {
    throw EventError("avui::Event: " + what);
}

std::string require_string(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_string()) {
        fail(std::string("field '") + key + "' must be a string");
    }
    return v.get<std::string>();
}

bool require_bool(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_boolean()) {
        fail(std::string("field '") + key + "' must be a boolean");
    }
    return v.get<bool>();
}

// Exact Table 5.9 names (AVUI-EVT-003). `focus.scope.*` and `user.*` are
// prefixes and handled separately.
constexpr std::array<const char*, 59> kTaxonomy = {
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
    "dialog.opened",
    "dialog.closed",
    "notification.posted",
    "notification.expired",
    "notification.acknowledged",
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
        type == "widget.error") {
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
            fail("modifier '" + m + "' is not in {shift, ctrl, alt, meta}");
        }
    }
    std::sort(mods.begin(), mods.end());
    mods.erase(std::unique(mods.begin(), mods.end()), mods.end());
    return mods;
}

void Event::validate() const {
    if (!valid_event_type(type)) {
        fail("type '" + type + "' is not in the Table 5.9 taxonomy");
    }
    if (target.has_value() && !::avui::validate(*target)) {
        fail("target '" + *target + "' is not a valid avui:// address");
    }
    for (const auto& m : modifiers) {
        if (!valid_modifier(m)) {
            fail("modifier '" + m + "' is not in {shift, ctrl, alt, meta}");
        }
    }
}

nlohmann::json Event::to_json() const {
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
        fail("event must be an object");
    }
    if (require_string(j, "$schema") != kSchema) {
        fail("schema must be 'avui.event/v1'");
    }
    Event e;
    e.type = require_string(j, "type");
    const auto& seq = j.at("seq");
    if (!seq.is_number_unsigned()) {
        fail("field 'seq' must be an unsigned integer");
    }
    e.seq = seq.get<std::uint64_t>();
    const auto& ts = j.at("ts_ms");
    if (!ts.is_number_integer()) {
        fail("field 'ts_ms' must be an integer");
    }
    e.ts_ms = ts.get<std::int64_t>();
    e.source = require_string(j, "source");
    const auto& target = j.at("target");
    if (!target.is_null()) {
        if (!target.is_string()) {
            fail("field 'target' must be a string or null");
        }
        e.target = target.get<std::string>();
    }
    e.payload = j.at("payload");
    if (!j.at("modifiers").is_array()) {
        fail("field 'modifiers' must be an array");
    }
    for (const auto& m : j.at("modifiers")) {
        e.modifiers.push_back(m.get<std::string>());
    }
    if (!event_phase_from_string(require_string(j, "phase"), e.phase)) {
        fail("unknown phase");
    }
    e.handled = require_bool(j, "handled");
    e.default_prevented = require_bool(j, "default_prevented");
    e.trace_id = require_string(j, "trace_id");
    e.validate(); // round-tripped records obey the same invariants
    return e;
} catch (const nlohmann::json::exception& ex) {
    // Missing/ill-typed fields surface as the typed event error.
    fail(std::string("malformed event JSON: ") + ex.what());
}

Event Event::deserialize(const std::string& bytes) {
    return from_json(nlohmann::json::parse(bytes));
}

Event EventEmitter::emit(std::string type, nlohmann::json payload,
                         std::optional<std::string> target, EventPhase phase,
                         std::vector<std::string> modifiers) const {
    Event e;
    e.type = std::move(type);
    e.seq = seq_source_();
    e.ts_ms = clock_.now_ms();
    e.source = source_;
    e.target = std::move(target);
    e.payload = std::move(payload);
    e.modifiers = normalize_modifiers(std::move(modifiers));
    e.phase = phase;
    e.validate();
    return e;
}

} // namespace avui
