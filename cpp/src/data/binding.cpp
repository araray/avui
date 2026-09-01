// Binding engine implementation — Schema 7.2 (AVUI-DAT-032/033/034/037),
// §7.6.4 failure policies, and the Table 7.20 freshness path
// (AVUI-DAT-038/039).
#include <avui/data/binding.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <functional>
#include <limits>
#include <set>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/data/freshness.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/provider.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget.hpp>

namespace avui::data {

// --- enum spellings (Schema 7.2) ---

bool binding_direction_from_string(std::string_view s,
                                   BindingDirection& out) noexcept {
    if (s == "one-way") { out = BindingDirection::OneWay; return true; }
    if (s == "one-way-to-source") {
        out = BindingDirection::OneWayToSource; return true;
    }
    if (s == "two-way") { out = BindingDirection::TwoWay; return true; }
    return false;
}

bool null_policy_from_string(std::string_view s, NullPolicy& out) noexcept {
    if (s == "skip") { out = NullPolicy::Skip; return true; }
    if (s == "fallback") { out = NullPolicy::Fallback; return true; }
    if (s == "error") { out = NullPolicy::Error; return true; }
    return false;
}

bool error_policy_from_string(std::string_view s, ErrorPolicy& out) noexcept {
    if (s == "keep-last-good") { out = ErrorPolicy::KeepLastGood; return true; }
    if (s == "assign-fallback") {
        out = ErrorPolicy::AssignFallback; return true;
    }
    if (s == "mark-target-error") {
        out = ErrorPolicy::MarkTargetError; return true;
    }
    if (s == "disable-binding") {
        out = ErrorPolicy::DisableBinding; return true;
    }
    if (s == "fail-application") {
        out = ErrorPolicy::FailApplication; return true;
    }
    // AVUI-DAT-034: "silent drop" is not a valid value — anything unknown
    // (including such a spelling) fails validation here.
    return false;
}

const char* to_string(BindingDirection d) noexcept {
    switch (d) {
    case BindingDirection::OneWay: return "one-way";
    case BindingDirection::OneWayToSource: return "one-way-to-source";
    case BindingDirection::TwoWay: return "two-way";
    }
    return "?";
}

const char* to_string(NullPolicy p) noexcept {
    switch (p) {
    case NullPolicy::Skip: return "skip";
    case NullPolicy::Fallback: return "fallback";
    case NullPolicy::Error: return "error";
    }
    return "?";
}

const char* to_string(ErrorPolicy p) noexcept {
    switch (p) {
    case ErrorPolicy::KeepLastGood: return "keep-last-good";
    case ErrorPolicy::AssignFallback: return "assign-fallback";
    case ErrorPolicy::MarkTargetError: return "mark-target-error";
    case ErrorPolicy::DisableBinding: return "disable-binding";
    case ErrorPolicy::FailApplication: return "fail-application";
    }
    return "?";
}

// --- BindingDeclaration JSON (Schema 7.2) ---

namespace {

std::string require_string(const nlohmann::json& j, std::string_view field) {
    const auto it = j.find(std::string(field));
    if (it == j.end() || !it->is_string()) {
        throw BindingError("binding declaration: '" + std::string(field) +
                           "' (string) is required");
    }
    return it->get<std::string>();
}

std::uint64_t positive_integer(const nlohmann::json& j,
                               std::string_view field,
                               std::uint64_t fallback) {
    const auto it = j.find(std::string(field));
    if (it == j.end()) {
        return fallback;
    }
    std::uint64_t value = 0;
    if (it->is_number_unsigned()) {
        value = it->get<std::uint64_t>();
    } else if (it->is_number_integer()) {
        const std::int64_t signed_value = it->get<std::int64_t>();
        if (signed_value > 0) {
            value = static_cast<std::uint64_t>(signed_value);
        }
    } else {
        throw BindingError("binding declaration: '" + std::string(field) +
                           "' must be a positive integer");
    }
    if (value == 0) {
        throw BindingError("binding declaration: '" + std::string(field) +
                           "' must be a positive integer");
    }
    return value;
}

std::uint64_t nonnegative_integer(const nlohmann::json& j,
                                  std::string_view field,
                                  std::uint64_t fallback) {
    const auto it = j.find(std::string(field));
    if (it == j.end()) {
        return fallback;
    }
    if (it->is_number_unsigned()) {
        return it->get<std::uint64_t>();
    }
    if (it->is_number_integer()) {
        const std::int64_t value = it->get<std::int64_t>();
        if (value >= 0) {
            return static_cast<std::uint64_t>(value);
        }
    }
    throw BindingError("binding declaration: '" + std::string(field) +
                       "' must be a non-negative integer");
}

double positive_number(const nlohmann::json& j, std::string_view field,
                       double fallback) {
    const auto it = j.find(std::string(field));
    if (it == j.end()) {
        return fallback;
    }
    if (!it->is_number()) {
        throw BindingError("binding declaration: '" + std::string(field) +
                           "' must be a positive finite number");
    }
    const double value = it->get<double>();
    if (!std::isfinite(value) || value <= 0.0) {
        throw BindingError("binding declaration: '" + std::string(field) +
                           "' must be a positive finite number");
    }
    return value;
}

void require_finite_json(const nlohmann::json& value,
                         std::string_view context, std::size_t depth,
                         std::size_t& nodes) {
    constexpr std::size_t kMaxDepth = 64;
    constexpr std::size_t kMaxNodes = 100000;
    ++nodes;
    if (depth > kMaxDepth || nodes > kMaxNodes) {
        throw BindingError(std::string(context) +
                           " exceeds the bounded JSON complexity limit");
    }
    if (value.is_number_float() && !std::isfinite(value.get<double>())) {
        throw BindingError(std::string(context) +
                           " must contain only finite JSON numbers");
    }
    if (value.is_binary() || value.is_discarded()) {
        throw BindingError(std::string(context) +
                           " contains a non-JSON value");
    }
    if (value.is_array() || value.is_object()) {
        for (const auto& child : value) {
            require_finite_json(child, context, depth + 1, nodes);
        }
    }
}

void require_finite_json(const nlohmann::json& value,
                         std::string_view context) {
    std::size_t nodes = 0;
    require_finite_json(value, context, 0, nodes);
}

} // namespace

nlohmann::json BindingDeclaration::to_json() const {
    nlohmann::json j;
    j["$schema"] = kSchema;
    j["id"] = id;
    j["source"] = source;
    j["target"] = target;
    if (!type.empty()) {
        j["type"] = type;
    }
    j["direction"] = to_string(direction);
    j["transform"] = transform;
    j["on_null"] = to_string(on_null);
    if (fallback.has_value()) {
        j["fallback"] = *fallback;
    }
    j["on_error"] = to_string(on_error);
    j["disable_after"] = disable_after;
    if (merge.has_value()) {
        j["merge"] = to_string(*merge);
    }
    if (stale_after.has_value()) {
        j["stale_after"] = *stale_after;
    }
    const char* mode = "?";
    switch (update_mode) {
    case UpdateMode::LatestValue: mode = "latest-value"; break;
    case UpdateMode::EverySample: mode = "every-sample"; break;
    // The canonical spelling of Table 7.16 (update_mode_from_string).
    case UpdateMode::SampleEveryN: mode = "sample-every-N"; break;
    case UpdateMode::Window: mode = "window"; break;
    }
    j["update"] = {{"mode", mode}};
    if (update_mode == UpdateMode::SampleEveryN) {
        j["update"]["n"] = sample_n;
    } else if (update_mode == UpdateMode::Window) {
        j["update"]["window"] = update_window_seconds;
    }
    const char* overflow = "?";
    switch (queue_overflow) {
    case BindingOverflow::CoalesceLatest: overflow = "coalesce-latest"; break;
    case BindingOverflow::DropOldest: overflow = "drop-oldest"; break;
    case BindingOverflow::PauseUpstream: overflow = "pause-upstream"; break;
    }
    j["queue"] = {{"depth", queue_depth}, {"overflow", overflow}};
    if (!validate.is_null()) {
        j["validate"] = validate;
    }
    if (location.has_value()) {
        j["location"] = {{"file", location->file},
                         {"line", location->line},
                         {"column", location->column}};
    }
    return j;
}

BindingDeclaration BindingDeclaration::from_json(const nlohmann::json& j) {
    if (!j.is_object()) {
        throw BindingError("binding declaration: must be an object");
    }
    if (const auto schema = j.find("$schema"); schema != j.end()) {
        if (!schema->is_string()) {
            throw BindingError(
                "binding declaration: '$schema' must be a string");
        }
        const std::string name = schema->get<std::string>();
        if (name != kSchema) {
            throw BindingError("binding declaration: unsupported schema '" +
                               name + "' (expected '" + kSchema + "')");
        }
    }
    BindingDeclaration d;
    d.id = require_string(j, "id");
    d.source = require_string(j, "source");
    d.target = require_string(j, "target");
    if (const auto type = j.find("type"); type != j.end()) {
        if (!type->is_string()) {
            throw BindingError(
                "binding declaration: 'type' must be a string");
        }
        d.type = type->get<std::string>();
        if (d.type.empty()) {
            throw BindingError(
                "binding declaration: 'type' must not be empty");
        }
    }
    if (const auto it = j.find("direction"); it != j.end()) {
        if (!it->is_string() ||
            !binding_direction_from_string(it->get<std::string>(),
                                           d.direction)) {
            throw BindingError("binding declaration: invalid direction");
        }
    }
    if (const auto it = j.find("transform"); it != j.end()) {
        if (!it->is_array()) {
            throw BindingError("binding declaration: 'transform' must be an "
                               "array of names/expressions");
        }
        for (const auto& t : *it) {
            if (!t.is_string()) {
                throw BindingError("binding declaration: transform entries "
                                   "must be strings");
            }
            d.transform.push_back(t.get<std::string>());
        }
    }
    if (const auto it = j.find("on_null"); it != j.end()) {
        if (!it->is_string() ||
            !null_policy_from_string(it->get<std::string>(), d.on_null)) {
            throw BindingError("binding declaration: invalid on_null policy");
        }
    }
    if (const auto it = j.find("fallback"); it != j.end()) {
        require_finite_json(*it, "binding fallback");
        d.fallback = *it;
    }
    if (const auto it = j.find("on_error"); it != j.end()) {
        if (!it->is_string() ||
            !error_policy_from_string(it->get<std::string>(), d.on_error)) {
            throw BindingError("binding declaration: invalid on_error policy "
                               "(silent drop is not a valid value, "
                               "AVUI-DAT-034)");
        }
    }
    if (const auto it = j.find("disable_after"); it != j.end()) {
        const std::uint64_t count = positive_integer(j, "disable_after", 1);
        if (count > std::numeric_limits<std::uint32_t>::max()) {
            throw BindingError(
                "binding declaration: 'disable_after' exceeds uint32 range");
        }
        d.disable_after = static_cast<std::uint32_t>(count);
    }
    if (const auto it = j.find("merge"); it != j.end()) {
        MergePolicy m;
        if (!it->is_string() ||
            !merge_policy_from_string(it->get<std::string>(), m)) {
            throw BindingError("binding declaration: invalid merge policy");
        }
        d.merge = m;
    }
    if (const auto it = j.find("stale_after"); it != j.end()) {
        d.stale_after = positive_number(j, "stale_after", 1.0);
    }
    if (const auto it = j.find("update"); it != j.end()) {
        if (!it->is_object()) {
            throw BindingError(
                "binding declaration: 'update' must be an object");
        }
        const auto mode_value = it->find("mode");
        if (mode_value == it->end() || !mode_value->is_string()) {
            throw BindingError(
                "binding declaration: update 'mode' (string) is required");
        }
        const std::string mode = mode_value->get<std::string>();
        if (!update_mode_from_string(mode, d.update_mode)) {
            throw BindingError("binding declaration: invalid update mode '" +
                               mode + "'");
        }
        if (d.update_mode == UpdateMode::SampleEveryN && !it->contains("n")) {
            throw BindingError("binding declaration: sample-every-N update "
                               "mode requires 'n'");
        }
        if (d.update_mode == UpdateMode::Window &&
            !it->contains("window")) {
            throw BindingError("binding declaration: window update mode "
                               "requires 'window'");
        }
        const std::uint64_t sample_n = positive_integer(*it, "n", 1);
        if (sample_n > std::numeric_limits<std::uint32_t>::max()) {
            throw BindingError(
                "binding declaration: update 'n' exceeds uint32 range");
        }
        d.sample_n = static_cast<std::uint32_t>(sample_n);
        d.update_window_seconds = positive_number(
            *it, "window", BindingDeclaration::kDefaultWindowSeconds);
        if (d.update_window_seconds * 1000.0 >
            static_cast<double>(std::numeric_limits<std::int64_t>::max())) {
            throw BindingError(
                "binding declaration: update 'window' is too large");
        }
    }
    if (const auto it = j.find("queue"); it != j.end()) {
        if (!it->is_object()) {
            throw BindingError(
                "binding declaration: 'queue' must be an object");
        }
        const std::uint64_t depth = positive_integer(*it, "depth", 64);
        if (depth > std::numeric_limits<std::size_t>::max()) {
            throw BindingError(
                "binding declaration: queue depth exceeds size_t range");
        }
        d.queue_depth = static_cast<std::size_t>(depth);
        std::string overflow = "coalesce-latest";
        if (const auto value = it->find("overflow"); value != it->end()) {
            if (!value->is_string()) {
                throw BindingError("binding declaration: queue 'overflow' "
                                   "must be a string");
            }
            overflow = value->get<std::string>();
        }
        if (!binding_overflow_from_string(overflow, d.queue_overflow)) {
            throw BindingError("binding declaration: invalid queue overflow '"
                               + overflow + "'");
        }
    }
    if (const auto it = j.find("validate"); it != j.end()) {
        if (!it->is_object()) {
            throw BindingError("binding declaration: 'validate' must be an "
                               "object");
        }
        require_finite_json(*it, "binding validate");
        d.validate = *it;
    }
    if (const auto it = j.find("location"); it != j.end()) {
        if (!it->is_object()) {
            throw BindingError(
                "binding declaration: 'location' must be an object");
        }
        SourceLocation loc;
        if (const auto file = it->find("file"); file != it->end()) {
            if (!file->is_string()) {
                throw BindingError("binding declaration: location file must "
                                   "be a string");
            }
            loc.file = file->get<std::string>();
        }
        const std::uint64_t line = nonnegative_integer(*it, "line", 0);
        const std::uint64_t column = nonnegative_integer(*it, "column", 0);
        if (line > std::numeric_limits<std::uint32_t>::max() ||
            column > std::numeric_limits<std::uint32_t>::max()) {
            throw BindingError("binding declaration: location line/column "
                               "exceeds uint32 range");
        }
        loc.line = static_cast<std::uint32_t>(line);
        loc.column = static_cast<std::uint32_t>(column);
        d.location = loc;
    }
    if (d.id.empty()) {
        throw BindingError("binding declaration: 'id' must not be empty");
    }
    (void)parse_binding_ref(d.source);
    (void)parse_binding_ref(d.target);
    if (d.on_null == NullPolicy::Fallback && !d.fallback.has_value()) {
        throw BindingError("binding declaration: on_null fallback requires a "
                           "declared 'fallback' value");
    }
    if (d.on_error == ErrorPolicy::AssignFallback && !d.fallback.has_value()) {
        throw BindingError("binding declaration: on_error assign-fallback "
                           "requires a declared 'fallback' value");
    }
    return d;
}

// --- references ---

std::string BindingRef::node() const {
    std::string ns;
    switch (kind) {
    case Kind::Provider: ns = "provider"; break;
    case Kind::Model: ns = "model"; break;
    case Kind::Widget: ns = "widget"; break;
    }
    return ns + ":" + id + (path.empty() ? "" : "." + path);
}

BindingRef parse_binding_ref(std::string_view text) {
    const auto colon = text.find(':');
    if (colon == std::string_view::npos) {
        throw BindingError("binding reference '" + std::string(text) +
                           "': missing namespace (provider:/model:/widget:)");
    }
    BindingRef ref;
    const std::string_view ns = text.substr(0, colon);
    if (ns == "provider") {
        ref.kind = BindingRef::Kind::Provider;
    } else if (ns == "model") {
        ref.kind = BindingRef::Kind::Model;
    } else if (ns == "widget") {
        ref.kind = BindingRef::Kind::Widget;
    } else {
        throw BindingError("binding reference '" + std::string(text) +
                           "': unknown namespace '" + std::string(ns) + "'");
    }
    const std::string_view rest = text.substr(colon + 1);
    const auto dot = rest.find('.');
    ref.id = std::string(rest.substr(0, dot));
    if (ref.id.empty()) {
        throw BindingError("binding reference '" + std::string(text) +
                           "': empty object id");
    }
    if (dot != std::string_view::npos) {
        ref.path = std::string(rest.substr(dot + 1));
        if (ref.path.empty()) {
            throw BindingError("binding reference '" + std::string(text) +
                               "': empty property path");
        }
    }
    return ref;
}

// --- error records (AVUI-DAT-037) ---

nlohmann::json BindingErrorRecord::to_json() const {
    nlohmann::json j;
    j["binding_id"] = binding_id;
    if (location.has_value()) {
        j["location"] = {{"file", location->file},
                         {"line", location->line},
                         {"column", location->column}};
    }
    j["source"] = source;
    j["target"] = target;
    j["received_type"] = received_type;
    j["expected_type"] = expected_type;
    if (transform_name.has_value()) {
        j["transform"] = *transform_name;
    }
    if (transform_index.has_value()) {
        j["transform_index"] = *transform_index;
    }
    if (sample_sequence.has_value()) {
        j["sample_sequence"] = *sample_sequence;
    }
    j["policy"] = to_string(policy);
    j["message"] = message;
    return j;
}

// --- JSON converters ---

bool json_to_string(const nlohmann::json& j, std::string& out) {
    if (!j.is_string()) {
        return false;
    }
    out = j.get<std::string>();
    return true;
}

bool json_to_double(const nlohmann::json& j, double& out) {
    if (!j.is_number()) {
        return false;
    }
    out = j.is_number_unsigned() ? static_cast<double>(j.get<std::uint64_t>())
                                 : j.get<double>();
    return true;
}

bool json_to_int64(const nlohmann::json& j, std::int64_t& out) {
    if (!j.is_number_integer() && !j.is_number_unsigned()) {
        return false;
    }
    out = j.get<std::int64_t>();
    return true;
}

bool json_to_bool(const nlohmann::json& j, bool& out) {
    if (!j.is_boolean()) {
        return false;
    }
    out = j.get<bool>();
    return true;
}

nlohmann::json identity_to_json(const nlohmann::json& v) { return v; }

PropertyAdapter make_property_adapter(PropertyBase& property) {
    PropertyAdapter adapter;
    const nlohmann::json initial = property.value_json();
    adapter.type = json_type_name(initial);
    if (adapter.type == "null") {
        adapter.type = "any";
    }
    adapter.assign = [&property](const nlohmann::json& value,
                                 std::string& error) {
        try {
            property.assign_config(value);
            return true;
        } catch (const std::exception& failure) {
            error = failure.what();
            return false;
        }
    };
    adapter.current = [&property] { return property.value_json(); };
    adapter.observe = [&property](std::function<void()> observer) {
        return property.add_erased_observer(std::move(observer));
    };
    adapter.unobserve = [&property](std::uint64_t id) {
        property.remove_erased_observer(id);
    };
    return adapter;
}

// --- WidgetBindingRegistry ---

void WidgetBindingRegistry::register_widget(std::string id, Widget* widget) {
    if (id.empty()) {
        throw BindingError("widget binding registry: id must be non-empty");
    }
    if (widget == nullptr) {
        throw BindingError("widget binding registry: null widget");
    }
    if (id != widget->id()) {
        throw BindingError("widget binding registry: id '" + id +
                           "' does not match widget id '" +
                           std::string(widget->id()) + "'");
    }
    if (widgets_.find(id) != widgets_.end()) {
        throw BindingError("widget binding registry: duplicate widget '" + id +
                           "'");
    }
    widgets_.emplace(std::move(id), Entry{widget, {}});
}

void WidgetBindingRegistry::unregister_widget(std::string_view id) {
    widgets_.erase(std::string(id));
}

void WidgetBindingRegistry::expose(std::string widget_id, std::string property,
                                   PropertyAdapter adapter) {
    if (property.empty()) {
        throw BindingError(
            "widget binding registry: property name must be non-empty");
    }
    if (adapter.type.empty()) {
        throw BindingError("widget binding registry: property adapter type "
                           "must be non-empty");
    }
    if (adapter.assign == nullptr || adapter.current == nullptr) {
        throw BindingError("widget binding registry: property adapter requires "
                           "assign and current callbacks");
    }
    if ((adapter.observe == nullptr) != (adapter.unobserve == nullptr)) {
        throw BindingError("widget binding registry: property adapter observe "
                           "and unobserve callbacks must be paired");
    }
    auto it = widgets_.find(widget_id);
    if (it == widgets_.end()) {
        throw BindingError("widget binding registry: unknown widget '" +
                           widget_id + "'");
    }
    it->second.properties[std::move(property)] = std::move(adapter);
}

Widget* WidgetBindingRegistry::widget(std::string_view id) const {
    const auto it = widgets_.find(std::string(id));
    return it != widgets_.end() ? it->second.widget : nullptr;
}

DataWidget* WidgetBindingRegistry::data_widget(std::string_view id) const {
    Widget* w = widget(id);
    return dynamic_cast<DataWidget*>(w);
}

std::vector<std::string> WidgetBindingRegistry::widget_ids() const {
    std::vector<std::string> ids;
    ids.reserve(widgets_.size());
    for (const auto& [id, entry] : widgets_) {
        (void)entry;
        ids.push_back(id);
    }
    return ids;
}

const PropertyAdapter*
WidgetBindingRegistry::property(std::string_view widget_id,
                                std::string_view property) const {
    const auto it = widgets_.find(std::string(widget_id));
    if (it == widgets_.end()) {
        return nullptr;
    }
    const auto pit = it->second.properties.find(std::string(property));
    return pit != it->second.properties.end() ? &pit->second : nullptr;
}

// --- resolution + validation (shared by Binding and BindingEngine) ---

namespace {

BindingRef resolve_declared_id(BindingRef ref, std::string_view spelling,
                               const std::vector<std::string>& ids) {
    const std::size_t colon = spelling.find(':');
    const std::string_view body = spelling.substr(colon + 1);
    const std::string* best = nullptr;
    for (const std::string& id : ids) {
        if (body == id ||
            (body.size() > id.size() && body.substr(0, id.size()) == id &&
             body[id.size()] == '.')) {
            if (best == nullptr || id.size() > best->size()) {
                best = &id;
            }
        }
    }
    if (best != nullptr) {
        ref.id = *best;
        ref.path = body.size() == best->size()
                       ? std::string()
                       : std::string(body.substr(best->size() + 1));
    }
    return ref;
}

} // namespace

ResolvedBinding resolve_binding(const BindingDeclaration& decl,
                                const BindingContext& context,
                                const TransformRegistry* transforms) {
    ResolvedBinding r;
    r.source = parse_binding_ref(decl.source);
    r.target = parse_binding_ref(decl.target);
    if (r.source.kind == BindingRef::Kind::Provider &&
        context.providers != nullptr) {
        r.source = resolve_declared_id(
            std::move(r.source), decl.source,
            context.providers->provider_ids());
    } else if (r.source.kind == BindingRef::Kind::Model &&
               context.models != nullptr) {
        r.source = resolve_declared_id(std::move(r.source), decl.source,
                                       context.models->model_ids());
    } else if (r.source.kind == BindingRef::Kind::Widget &&
               context.widgets != nullptr) {
        r.source = resolve_declared_id(std::move(r.source), decl.source,
                                       context.widgets->widget_ids());
    }
    if (r.target.kind == BindingRef::Kind::Model && context.models != nullptr) {
        r.target = resolve_declared_id(std::move(r.target), decl.target,
                                       context.models->model_ids());
    } else if (r.target.kind == BindingRef::Kind::Widget &&
               context.widgets != nullptr) {
        r.target = resolve_declared_id(std::move(r.target), decl.target,
                                       context.widgets->widget_ids());
    }
    // The expected type defaults from the target property's declared type
    // (Table 7.19 `target`); "any" when neither declares one.
    r.effective_type = decl.type.empty() ? "any" : decl.type;

    // --- resolve the source ---
    switch (r.source.kind) {
    case BindingRef::Kind::Provider: {
        if (context.providers == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': no provider manager in the context");
        }
        r.provider = context.providers->lookup(r.source.id);
        if (r.provider == nullptr) {
            throw BindingError("binding '" + decl.id + "': unknown provider '" +
                               r.source.id + "' (source: " + decl.source + ")");
        }
        break;
    }
    case BindingRef::Kind::Model: {
        if (context.models == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': no model registry in the context");
        }
        r.source_model = context.models->lookup(r.source.id);
        if (r.source_model == nullptr) {
            throw BindingError("binding '" + decl.id + "': unknown model '" +
                               r.source.id + "' (source: " + decl.source + ")");
        }
        break;
    }
    case BindingRef::Kind::Widget: {
        if (context.widgets == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': no widget registry in the context");
        }
        if (r.source.path.empty()) {
            throw BindingError("binding '" + decl.id +
                               "': widget sources require a property path");
        }
        r.source_adapter = context.widgets->property(r.source.id, r.source.path);
        if (r.source_adapter == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': unknown widget source property '" +
                               r.source.id + "." + r.source.path + "'");
        }
        break;
    }
    }
    try {
        r.source_path = split_path(r.source.path);
    } catch (const ModelError& e) {
        throw BindingError("binding '" + decl.id + "': bad source path: " +
                           e.what());
    }

    // --- resolve the target ---
    switch (r.target.kind) {
    case BindingRef::Kind::Widget: {
        if (context.widgets == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': no widget registry in the context");
        }
        if (r.target.path.empty()) {
            throw BindingError("binding '" + decl.id +
                               "': widget targets require a property path");
        }
        r.target_adapter = context.widgets->property(r.target.id, r.target.path);
        if (r.target_adapter == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': unknown widget target property '" +
                               r.target.id + "." + r.target.path + "'");
        }
        r.target_data_widget = context.widgets->data_widget(r.target.id);
        if (decl.type.empty() && !r.target_adapter->type.empty()) {
            r.effective_type = r.target_adapter->type;
        }
        break;
    }
    case BindingRef::Kind::Model: {
        if (context.models == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': no model registry in the context");
        }
        r.target_model = context.models->lookup(r.target.id);
        if (r.target_model == nullptr) {
            throw BindingError("binding '" + decl.id + "': unknown model '" +
                               r.target.id + "' (target: " + decl.target + ")");
        }
        r.target_records = dynamic_cast<RecordModel*>(r.target_model);
        break;
    }
    case BindingRef::Kind::Provider:
        // Providers accept no value writes (parameter rebinding is the
        // provider's own §7.3.3 surface, not a binding target).
        throw BindingError("binding '" + decl.id +
                           "': providers are not writable binding targets");
    }

    // --- merge rules (Table 7.13 config-time half, AVUI-DAT-024) ---
    if (decl.merge.has_value()) {
        if (r.target_records == nullptr) {
            throw BindingError("binding '" + decl.id +
                               "': merge applies to record-batch model "
                               "targets only (inapplicable to scalar "
                               "bindings, Table 7.19)");
        }
        if (*decl.merge == MergePolicy::Upsert &&
            r.target_records->declared_key().empty()) {
            throw BindingError("binding '" + decl.id +
                               "': upsert requires the target model's "
                               "declared key (Table 7.13)");
        }
        if (*decl.merge == MergePolicy::Append &&
            r.target_model->kind() == ModelKind::KeyedList) {
            throw BindingError("binding '" + decl.id +
                               "': append merge is inapplicable to keyed "
                               "lists (unique keys)");
        }
    }

    // --- direction rules (AVUI-DAT-033) ---
    if (decl.direction != BindingDirection::OneWay) {
        // The source must accept writes...
        const bool source_writable =
            r.source.kind == BindingRef::Kind::Model ||
            (r.source.kind == BindingRef::Kind::Widget &&
             r.source_adapter != nullptr && r.source_adapter->assign != nullptr);
        if (!source_writable) {
            throw BindingError("binding '" + decl.id +
                               "': to-source directions require a source "
                               "that accepts writes");
        }
        // ...and the target must be a writable, observable property.
        if (r.target.kind == BindingRef::Kind::Widget) {
            if (r.target_adapter->assign == nullptr) {
                throw BindingError("binding '" + decl.id +
                                   "': to-source directions require a "
                                   "writable target property");
            }
            if (r.target_adapter->observe == nullptr) {
                throw BindingError("binding '" + decl.id +
                                   "': to-source directions require an "
                                   "observable target property");
            }
        }
        // Model targets are always writable (set_value_at may still reject)
        // and observable (Model::subscribe).
    }

    // --- compile the transform chain (§7.6.3, AVUI-DAT-035) ---
    if (transforms == nullptr) {
        throw BindingError("binding '" + decl.id +
                           "': no transform registry in the context");
    }
    for (const std::string& entry : decl.transform) {
        CompiledTransform ct;
        ct.spelling = entry;
        if (auto fn = transforms->checked_function(entry)) {
            ct.fn = std::move(*fn);
            ct.placement = transforms->placement(entry).value_or(
                TransformPlacement::Inline);
        } else {
            // Registered names are bare identifiers; anything else must be
            // a valid restricted-grammar expression (D-15).
            TransformCompileError error;
            auto expression = std::make_shared<TransformExpression>();
            if (!compile_transform(entry, *expression, error)) {
                throw BindingError("binding '" + decl.id + "': transform '" +
                                   entry +
                                   "' is neither a registered transform nor "
                                   "a valid expression: " + error.message);
            }
            ct.expression = std::move(expression);
        }
        r.chain.push_back(std::move(ct));
    }
    return r;
}

// --- Binding ---

namespace {

// The effective merge policy for a provider-sourced batch binding: the
// declared value, else the provider kind default (Table 7.13).
MergePolicy effective_merge(const BindingDeclaration& decl,
                            const Provider* provider) {
    if (decl.merge.has_value()) {
        return *decl.merge;
    }
    MergePolicy m = MergePolicy::Replace;
    if (provider != nullptr) {
        (void)merge_policy_from_string(provider->config().default_merge, m);
    }
    return m;
}

} // namespace

Binding::Binding(BindingDeclaration declaration, BindingContext context,
                 BindingServices services, const TransformRegistry* transforms)
    : decl_(std::move(declaration)), context_(context), services_(services),
      resolved_(resolve_binding(decl_, context_, transforms)),
      queue_(BindingQueueConfig{
          decl_.queue_depth, decl_.queue_overflow,
          // Append-merge bindings must not rely on the scalar latest-value
          // default — coalescing would silently collapse record batches
          // (AVUI-DAT-028 stream/log rule, applied at runtime).
          (decl_.update_mode == UpdateMode::LatestValue &&
           decl_.merge.has_value() && *decl_.merge == MergePolicy::Append)
              ? UpdateMode::EverySample
              : decl_.update_mode,
          decl_.sample_n}) {
    if (decl_.queue_overflow == BindingOverflow::PauseUpstream) {
        if (resolved_.source.kind != BindingRef::Kind::Provider ||
            resolved_.provider == nullptr) {
            throw BindingError("binding '" + decl_.id +
                               "': pause-upstream requires a provider source");
        }
        if (!resolved_.provider->supports_flow_control()) {
            throw BindingError(
                "binding '" + decl_.id + "': provider '" +
                resolved_.provider->id() +
                "' does not support pause-upstream flow control");
        }
    }
    const bool needs_worker =
        std::any_of(resolved_.chain.begin(), resolved_.chain.end(),
                    [](const CompiledTransform& transform) {
                        return transform.placement ==
                               TransformPlacement::ManagedWorker;
                    });
    if (needs_worker && services_.transform_executor == nullptr) {
        throw BindingError("binding '" + decl_.id +
                           "': managed-worker transform requires a bounded "
                           "transform executor");
    }
    if (needs_worker && services_.scheduler == nullptr) {
        throw BindingError("binding '" + decl_.id +
                           "': managed-worker transform requires a runtime "
                           "scheduler for completion recovery");
    }
    if (needs_worker && services_.transform_timeout_ms <= 0) {
        throw BindingError("binding '" + decl_.id +
                           "': managed-worker transform timeout must be "
                           "positive");
    }
    if (queue_.config().mode == UpdateMode::Window) {
        if (!std::isfinite(decl_.update_window_seconds) ||
            decl_.update_window_seconds <= 0.0 ||
            decl_.update_window_seconds * 1000.0 >
                static_cast<double>(
                    std::numeric_limits<std::int64_t>::max())) {
            throw BindingError("binding '" + decl_.id +
                               "': update window must be positive, finite, "
                               "and schedulable");
        }
        if (services_.scheduler == nullptr) {
            throw BindingError("binding '" + decl_.id +
                               "': window update mode requires a runtime "
                               "scheduler");
        }
    }
    if (decl_.type.empty()) {
        decl_.type = resolved_.effective_type;
    }
    if (resolved_.source_adapter != nullptr) {
        source_adapter_ = *resolved_.source_adapter;
        resolved_.source_adapter = &source_adapter_;
    }
    if (resolved_.target_adapter != nullptr) {
        target_adapter_ = *resolved_.target_adapter;
        resolved_.target_adapter = &target_adapter_;
    }
    try {
        subscribe_source();
    } catch (...) {
        const std::exception_ptr construction_failure =
            std::current_exception();
        // A later subscription can fail after an earlier source observer or
        // provider/model subscription was accepted. Constructor failure does
        // not run ~Binding(), so unwind the partial lifecycle explicitly.
        try {
            detach();
        } catch (...) {
            // Preserve the construction failure. detach() marks the lifetime
            // token dead before invoking extension cleanup, so even a hostile
            // unobserve callback cannot retain a live delivery target.
        }
        std::rethrow_exception(construction_failure);
    }
}

Binding::~Binding() noexcept {
    try {
        detach();
    } catch (...) {
        // Destructors cannot surface extension cleanup failures. detach()
        // invalidates the shared lifetime token before calling extensions,
        // so any retained callback is inert.
    }
}

Binding::Counters Binding::counters() const {
    Counters selected = counters_;
    selected.worker_queue_rejected = worker_queue_rejected_->load();
    return selected;
}

const BindingQueue::Counters& Binding::queue_counters() const {
    return queue_.counters();
}

void Binding::subscribe_source() {
    std::weak_ptr<bool> alive(alive_);
    switch (resolved_.source.kind) {
    case BindingRef::Kind::Provider:
        if (queue_.config().overflow == BindingOverflow::PauseUpstream) {
            sample_sub_ = context_.providers->subscribe_flow(
                resolved_.source.id, [this, alive](const Sample& sample) {
                    if (auto keep = alive.lock(); keep && *keep) {
                        return on_sample(sample) ? SampleDisposition::Accepted
                                                 : SampleDisposition::Pause;
                    }
                    return SampleDisposition::Accepted;
                });
        } else {
            sample_sub_ = context_.providers->subscribe(
                resolved_.source.id, [this, alive](const Sample& sample) {
                    if (auto keep = alive.lock(); keep && *keep) {
                        (void)on_sample(sample);
                    }
                });
        }
        state_sub_ = context_.providers->subscribe_state(
            resolved_.source.id, [this, alive](const Event& event) {
                if (auto keep = alive.lock(); keep && *keep) {
                    on_state_event(event);
                }
            });
        refresh_freshness();
        break;
    case BindingRef::Kind::Model:
        model_sub_ = resolved_.source_model->subscribe([this, alive](Model&) {
            if (auto keep = alive.lock(); keep && *keep) {
                on_model_change();
            }
        });
        break;
    case BindingRef::Kind::Widget:
        if (source_adapter_.observe != nullptr &&
            decl_.direction != BindingDirection::OneWayToSource) {
            const PropertyAdapter* adapter = &source_adapter_;
            source_widget_observer_ = adapter->observe([this, alive, adapter] {
                if (auto keep = alive.lock(); keep && *keep) {
                    push_value(adapter->current(), 0);
                }
            });
        }
        break;
    }
    // The to-source flow observes the TARGET and writes changes back to the
    // source (Table 7.19 `direction`, AVUI-DAT-033).
    if (decl_.direction != BindingDirection::OneWay) {
        if (resolved_.target.kind == BindingRef::Kind::Widget &&
            target_adapter_.observe != nullptr) {
            target_observer_ = target_adapter_.observe([this, alive] {
                if (auto keep = alive.lock(); keep && *keep) {
                    on_target_property_change();
                }
            });
        } else if (resolved_.target.kind == BindingRef::Kind::Model) {
            target_model_sub_ =
                resolved_.target_model->subscribe([this, alive](Model&) {
                    if (auto keep = alive.lock(); keep && *keep) {
                        on_target_property_change();
                    }
                });
        }
    }
}

void Binding::detach() {
    if (!enabled_ && sample_sub_ == 0 && state_sub_ == 0 && model_sub_ == 0 &&
        target_observer_ == 0 && target_model_sub_ == 0 &&
        source_widget_observer_ == 0 && stale_timer_ == 0 &&
        window_timer_ == 0 && pump_recovery_timer_ == 0) {
        *alive_ = false;
        return; // idempotent
    }
    if (worker_run_.has_value()) {
        if (worker_run_->timeout_timer != 0 && services_.scheduler != nullptr) {
            services_.scheduler->cancel(worker_run_->timeout_timer);
        }
        ++counters_.worker_late_discarded;
        worker_run_.reset();
        worker_in_flight_ = false;
    }
    *alive_ = false;
    enabled_ = false;
    pump_posted_ = false;
    if (stale_timer_ != 0 && services_.scheduler != nullptr) {
        services_.scheduler->cancel(stale_timer_);
        stale_timer_ = 0;
    }
    if (window_timer_ != 0 && services_.scheduler != nullptr) {
        services_.scheduler->cancel(window_timer_);
        window_timer_ = 0;
    }
    if (pump_recovery_timer_ != 0 && services_.scheduler != nullptr) {
        services_.scheduler->cancel(pump_recovery_timer_);
        pump_recovery_timer_ = 0;
    }
    if (sample_sub_ != 0 && context_.providers != nullptr) {
        context_.providers->unsubscribe(sample_sub_);
        sample_sub_ = 0;
    }
    if (state_sub_ != 0 && context_.providers != nullptr) {
        context_.providers->unsubscribe(state_sub_);
        state_sub_ = 0;
    }
    if (model_sub_ != 0 && resolved_.source_model != nullptr) {
        resolved_.source_model->unsubscribe(model_sub_);
        model_sub_ = 0;
    }
    if (target_model_sub_ != 0 && resolved_.target_model != nullptr) {
        resolved_.target_model->unsubscribe(target_model_sub_);
        target_model_sub_ = 0;
    }
    if (target_observer_ != 0 && target_adapter_.unobserve != nullptr) {
        target_adapter_.unobserve(target_observer_);
        target_observer_ = 0;
    }
    if (source_widget_observer_ != 0 && source_adapter_.unobserve != nullptr) {
        source_adapter_.unobserve(source_widget_observer_);
        source_widget_observer_ = 0;
    }
}

void Binding::synchronize() {
    if (!enabled_ || decl_.direction == BindingDirection::OneWayToSource) {
        return;
    }
    if (resolved_.source.kind == BindingRef::Kind::Model) {
        on_model_change();
    } else if (resolved_.source.kind == BindingRef::Kind::Widget &&
               source_adapter_.current != nullptr) {
        push_value(source_adapter_.current(), 0);
    }
    // Providers are normally started after declarative graph construction.
    // Their first good Sample flows through the existing subscription path.
}

Binding::Reevaluation Binding::reevaluate() {
  if (reevaluation_revision_ == std::numeric_limits<std::uint64_t>::max()) {
    throw BindingError("binding '" + id() +
                       "': re-evaluation revision exhausted");
  }
  const auto complete = [this](ReevaluationOutcome outcome) {
    ++reevaluation_revision_;
    last_reevaluation_outcome_ = outcome;
    return Reevaluation{reevaluation_revision_, outcome};
  };
  if (!enabled_) {
    return complete(ReevaluationOutcome::Disabled);
  }

  if (decl_.direction == BindingDirection::OneWayToSource) {
    const std::uint64_t errors_before = counters_.errors;
    on_target_property_change();
    return complete(counters_.errors == errors_before
                        ? ReevaluationOutcome::Applied
                        : ReevaluationOutcome::Failed);
  }

  Sample sample;
  sample.timestamp_ms =
      services_.clock != nullptr ? services_.clock->now_ms() : 0;
  sample.source_id = "avui://app/binding/provider/runtime";
  sample.quality = SampleQuality::Good;
  if (resolved_.source.kind == BindingRef::Kind::Provider) {
    refresh_freshness();
    if (resolved_.provider == nullptr ||
        !resolved_.provider->has_good_sample()) {
      return complete(ReevaluationOutcome::NoSourceValue);
    }
    sample.value = resolved_.provider->last_good_value();
    sample.timestamp_ms = resolved_.provider->last_good_timestamp_ms();
    sample.sequence = resolved_.provider->counters().samples;
    sample.source_id = resolved_.provider->address();
  } else if (resolved_.source.kind == BindingRef::Kind::Model) {
    if (resolved_.source_model == nullptr) {
      return complete(ReevaluationOutcome::Failed);
    }
    sample.value = resolved_.source_model->value_at(resolved_.source.path);
    sample.sequence = resolved_.source_model->version();
  } else {
    if (source_adapter_.current == nullptr) {
      return complete(ReevaluationOutcome::Failed);
    }
    sample.value = source_adapter_.current();
    sample.sequence = 0;
  }

  if (queue_.push(std::move(sample)) == BindingPush::PauseRequested) {
    return complete(ReevaluationOutcome::Backpressured);
  }
  request_pump();
  return complete(ReevaluationOutcome::Queued);
}

// --- source events ---

bool Binding::on_sample(const Sample& sample) {
    // Sample quality participates in freshness (Table 7.20); track the
    // display-safe error summary for the error marker.
    if (sample.quality == SampleQuality::Error &&
        sample.metadata.contains("error") &&
        sample.metadata["error"].is_string()) {
        last_error_ = sample.metadata["error"].get<std::string>();
    } else if (sample.quality == SampleQuality::Good) {
        last_error_.clear();
    }
    refresh_freshness();
    if (!enabled_ || decl_.direction == BindingDirection::OneWayToSource) {
        return true;
    }
    if (sample.quality != SampleQuality::Good) {
        // Degraded/stale/error envelopes are presentation territory
        // (Table 7.20), never assigned over the last-good value.
        ++counters_.error_samples;
        return true;
    }
    const BindingPush pushed = queue_.push(sample);
    if (pushed == BindingPush::PauseRequested) {
        return false;
    }
    request_pump();
    return true;
}

void Binding::on_state_event(const Event& event) {
    const auto& p = event.payload;
    if (p.contains("error") && p["error"].is_string()) {
        last_error_ = p["error"].get<std::string>();
    }
    refresh_freshness();
}

void Binding::on_model_change() {
    if (!enabled_ || decl_.direction == BindingDirection::OneWayToSource) {
        return;
    }
    push_value(resolved_.source_model->value_at(resolved_.source.path),
               resolved_.source_model->version());
}

void Binding::push_value(nlohmann::json value, std::uint64_t sequence) {
    Sample sample;
    sample.value = std::move(value);
    sample.timestamp_ms =
        services_.clock != nullptr ? services_.clock->now_ms() : 0;
    sample.sequence = sequence;
    sample.source_id = resolved_.source.node();
    sample.quality = SampleQuality::Good;
    if (queue_.push(std::move(sample)) != BindingPush::PauseRequested) {
        request_pump();
    }
}

void Binding::request_pump() {
    if (queue_.config().mode != UpdateMode::Window) {
        post_pump();
        return;
    }
    if (window_timer_ != 0 || !enabled_) {
        return;
    }
    if (services_.scheduler == nullptr) {
        throw std::logic_error("window binding lost its required scheduler");
    }
    const std::int64_t delay_ms = std::max<std::int64_t>(
        1, static_cast<std::int64_t>(
               std::ceil(decl_.update_window_seconds * 1000.0)));
    std::weak_ptr<bool> alive(alive_);
    window_timer_ = services_.scheduler->call_later(
        delay_ms,
        [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                window_timer_ = 0;
                post_pump();
            }
        },
        services_.scope);
}

void Binding::post_pump() {
    if (pump_posted_ || services_.queue == nullptr || !enabled_) {
        return;
    }
    pump_posted_ = true;
    std::weak_ptr<bool> alive(alive_);
    Message msg;
    msg.lane = Lane::Provider; // lane 2: binding updates (Table 4.7)
    msg.coalesce_key = "binding-drain:" + decl_.id;
    msg.fn = [this, alive] {
        if (auto keep = alive.lock(); keep && *keep) {
            deliver_pump(false);
        }
    };
    if (services_.queue->post(std::move(msg)) == PostResult::Rejected) {
        pump_posted_ = false;
        ++counters_.pump_queue_rejected;
    }
    arm_pump_recovery();
}

void Binding::deliver_pump(bool recovered) {
    pump_posted_ = false;
    if (!enabled_ || queue_.size() == 0 || worker_in_flight_) {
        maybe_cancel_pump_recovery();
        return;
    }
    if (recovered) {
        ++counters_.pump_recovered;
    }
    pump();
    maybe_cancel_pump_recovery();
}

void Binding::arm_pump_recovery() {
    if (services_.scheduler == nullptr || pump_recovery_timer_ != 0 ||
        !enabled_ || queue_.size() == 0 || worker_in_flight_) {
        return;
    }
    std::weak_ptr<bool> alive(alive_);
    pump_recovery_timer_ = services_.scheduler->call_later(
        kBindingPumpRecoveryMs, [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                recover_pump();
            }
        }, services_.scope);
}

void Binding::maybe_cancel_pump_recovery() {
    if (services_.scheduler == nullptr || pump_recovery_timer_ == 0 ||
        (enabled_ && queue_.size() != 0 && !worker_in_flight_)) {
        return;
    }
    if (services_.scheduler->cancel(pump_recovery_timer_)) {
        pump_recovery_timer_ = 0;
    }
}

void Binding::recover_pump() {
    pump_recovery_timer_ = 0;
    if (enabled_ && queue_.size() != 0 && !worker_in_flight_) {
        deliver_pump(true);
    }
}

void Binding::pump() {
    if (worker_in_flight_) {
        return;
    }
    const bool window = queue_.config().mode == UpdateMode::Window;
    const auto resume_upstream = [this] {
        if (sample_sub_ != 0 &&
            queue_.config().overflow == BindingOverflow::PauseUpstream &&
            context_.providers != nullptr) {
            (void)context_.providers->resume(sample_sub_);
        }
    };
    Sample sample;
    while (queue_.pop(sample)) {
        resume_upstream();
        if (deliver(sample)) {
            return; // preserve per-binding ordering until worker completion
        }
        if (!enabled_) {
            return; // disable-binding fired mid-pump
        }
        if (window) {
            // A deferred sample starts a fresh declared window; it must not
            // be pulled into the window that just closed.
            return;
        }
    }
}

bool Binding::deliver(const Sample& sample) {
    if (!enabled_) {
        return false;
    }
    // --- path extraction (Table 7.19 `source`) ---
    // Provider envelopes carry the raw sample; the path extracts here.
    // Model/widget sources push their values ALREADY extracted at
    // notification time (on_model_change / the property observer), so
    // extracting again would double-apply the path and land on null.
    nlohmann::json value = sample.value;
    if (resolved_.source.kind == BindingRef::Kind::Provider &&
        !resolved_.source_path.empty()) {
        if (queue_.config().mode == UpdateMode::Window && value.is_array()) {
            nlohmann::json selected = nlohmann::json::array();
            for (const auto& item : value) {
                const nlohmann::json* hit =
                    json_path_get(item, resolved_.source_path);
                selected.push_back(hit != nullptr ? *hit : nlohmann::json());
            }
            value = std::move(selected);
        } else {
            const nlohmann::json* hit =
                json_path_get(value, resolved_.source_path);
            value = hit != nullptr ? *hit : nlohmann::json();
        }
    }

    // --- null policy (Table 7.19 `on_null`) ---
    if (value.is_null()) {
        switch (decl_.on_null) {
        case NullPolicy::Skip:
            ++counters_.null_skips;
            return false;
        case NullPolicy::Fallback:
            value = *decl_.fallback; // presence validated by from_json
            break;
        case NullPolicy::Error:
            apply_failure("null or missing source value", "null",
                          sample.sequence);
            return false;
        }
    }

    return continue_transforms(std::move(value), sample.sequence, 0);
}

bool Binding::continue_transforms(nlohmann::json value,
                                  std::uint64_t sequence,
                                  std::size_t next_index) {
    // Honor placement per registration. Inline transforms stay on the
    // writer; reaching a managed transform pauses this chain until its lane-2
    // completion resumes at the following index (AVUI-DAT-036).
    for (std::size_t i = next_index; i < resolved_.chain.size(); ++i) {
        const CompiledTransform& transform = resolved_.chain[i];
        if (transform.placement == TransformPlacement::ManagedWorker) {
            return submit_transform(std::move(value), sequence, i);
        }
        TransformResult result = transform.apply(value);
        if (!result.ok) {
            apply_failure(std::move(result.error), json_type_name(value),
                          sequence, transform.spelling, i);
            return false;
        }
        value = std::move(result.value);
    }

    finish_delivery(std::move(value), sequence);
    return false;
}

bool Binding::submit_transform(nlohmann::json value,
                               std::uint64_t sequence,
                               std::size_t index) {
    const CompiledTransform& selected = resolved_.chain[index];
    const std::string input_type = json_type_name(value);
    ThreadExecutor* executor = services_.transform_executor;
    if (executor == nullptr || services_.queue == nullptr) {
        apply_failure("transform.worker_unavailable: managed transform "
                      "executor is unavailable",
                      input_type, sequence, selected.spelling, index);
        ++counters_.worker_rejected;
        return false;
    }

    const CompiledTransform transform = selected;
    const std::uint64_t generation = next_worker_generation_++;
    Queue* completion_queue = services_.queue;
    Binding* owner = this;
    std::weak_ptr<bool> alive(alive_);
    const auto queue_rejected = worker_queue_rejected_;
    const bool accepted = executor->try_submit(
        [transform, value = std::move(value), sequence, index,
         completion_queue, owner, alive, queue_rejected,
         generation]() mutable {
            TransformOutcome outcome;
            outcome.sequence = sequence;
            outcome.transform_name = transform.spelling;
            outcome.transform_index = index;
            outcome.received_type = json_type_name(value);
            TransformResult result = transform.apply(value);
            outcome.ok = result.ok;
            if (result.ok) {
                outcome.value = std::move(result.value);
            } else {
                outcome.error = std::move(result.error);
            }

            Message completion;
            completion.lane = Lane::Provider;
            completion.fn =
                [owner, alive, generation,
                 outcome = std::move(outcome)]() mutable {
                if (auto keep = alive.lock(); keep && *keep) {
                    owner->finish_worker_transform(generation,
                                                   std::move(outcome));
                }
            };
            if (completion_queue->post(std::move(completion)) ==
                PostResult::Rejected) {
                ++*queue_rejected;
            }
        });
    if (!accepted) {
        ++counters_.worker_rejected;
        apply_failure(
            "transform.worker_busy: managed transform executor rejected the "
            "binding update",
            input_type, sequence, selected.spelling, index);
        return false;
    }
    worker_in_flight_ = true;
    WorkerRun run;
    run.generation = generation;
    run.sequence = sequence;
    run.input_type = input_type;
    run.transform_name = selected.spelling;
    run.transform_index = index;
    worker_run_ = std::move(run);
    std::weak_ptr<bool> timeout_alive(alive_);
    worker_run_->timeout_timer = services_.scheduler->call_later(
        services_.transform_timeout_ms,
        [this, timeout_alive, generation] {
            if (auto keep = timeout_alive.lock(); keep && *keep) {
                on_worker_timeout(generation);
            }
        }, services_.scope);
    ++counters_.worker_submitted;
    return true;
}

void Binding::finish_worker_transform(std::uint64_t generation,
                                      TransformOutcome outcome) {
    if (!worker_run_.has_value() ||
        worker_run_->generation != generation) {
        return;
    }
    if (worker_run_->timeout_timer != 0 && services_.scheduler != nullptr) {
        services_.scheduler->cancel(worker_run_->timeout_timer);
    }
    worker_run_.reset();
    worker_in_flight_ = false;
    ++counters_.worker_completed;
    bool continued_async = false;
    if (!outcome.ok) {
        apply_failure(std::move(outcome.error),
                      std::move(outcome.received_type), outcome.sequence,
                      std::move(outcome.transform_name),
                      outcome.transform_index);
    } else {
        const std::size_t next_index =
            outcome.transform_index.value_or(resolved_.chain.size()) + 1;
        continued_async = continue_transforms(std::move(outcome.value),
                                              outcome.sequence, next_index);
    }
    if (enabled_ && !continued_async &&
        (queue_.config().mode != UpdateMode::Window || window_timer_ == 0)) {
        pump();
    }
}

void Binding::on_worker_timeout(std::uint64_t generation) {
    if (!worker_run_.has_value() ||
        worker_run_->generation != generation || !worker_in_flight_) {
        return;
    }
    WorkerRun run = std::move(*worker_run_);
    worker_run_.reset();
    worker_in_flight_ = false;
    ++counters_.worker_timed_out;
    ++counters_.worker_late_discarded;

    apply_failure(
        "transform.worker_timeout: managed transform exceeded " +
            std::to_string(services_.transform_timeout_ms) + " ms",
        std::move(run.input_type), run.sequence,
        std::move(run.transform_name), run.transform_index);
    if (enabled_ &&
        (queue_.config().mode != UpdateMode::Window || window_timer_ == 0)) {
        pump();
    }
}

/*
 * Kept deliberately separate from transform execution: type/target
 * validation and assignment always run on the UI-writer context.
 */
void Binding::finish_delivery(nlohmann::json value,
                              std::uint64_t sequence) {
    // --- expected-type check (Table 7.19 `type`) ---
    if (!json_type_matches(value, decl_.type)) {
        apply_failure("type mismatch (expected '" + decl_.type + "', got " +
                          json_type_name(value) + ")",
                      json_type_name(value), sequence);
        return;
    }

    // --- target-side validation (Table 7.19 `validate`) ---
    if (!decl_.validate.is_null()) {
        std::string why;
        const auto numeric = [](const nlohmann::json& j) {
            return j.is_number_unsigned()
                       ? static_cast<double>(j.get<std::uint64_t>())
                       : j.get<double>();
        };
        if (decl_.validate.contains("min") && value.is_number() &&
            decl_.validate["min"].is_number() &&
            numeric(value) < numeric(decl_.validate["min"])) {
            why = "below validate.min";
        }
        if (why.empty() && decl_.validate.contains("max") &&
            value.is_number() && decl_.validate["max"].is_number() &&
            numeric(value) > numeric(decl_.validate["max"])) {
            why = "above validate.max";
        }
        if (why.empty() && decl_.validate.contains("enum") &&
            decl_.validate["enum"].is_array()) {
            bool found = false;
            for (const auto& allowed : decl_.validate["enum"]) {
                if (allowed == value) {
                    found = true;
                    break;
                }
            }
            if (!found) {
                why = "not in validate.enum";
            }
        }
        if (!why.empty()) {
            // Validation failures route to on_error (Table 7.19 `validate`).
            apply_failure("target-side validation failed: " + why,
                          json_type_name(value), sequence);
            return;
        }
    }

    assign(std::move(value), sequence);
}

void Binding::assign(nlohmann::json value, std::optional<std::uint64_t> seq) {
    // --- record-batch merge (Table 7.13); the batch IS the value ---
    if (resolved_.target_records != nullptr && decl_.merge.has_value()) {
        const MergeOutcome outcome = resolved_.target_records->apply_merge(
            value, effective_merge(decl_, resolved_.provider));
        if (!outcome.ok()) {
            apply_failure(outcome.error, json_type_name(value), seq);
            return;
        }
        ++counters_.updates;
        counters_.consecutive_failures = 0;
        return;
    }

    // --- scalar/object assignment ---
    std::string error;
    bool ok = false;
    applying_ = true; // echo guard for two-way flows (AVUI-DAT-033)
    if (resolved_.target.kind == BindingRef::Kind::Widget) {
        // Through the M3a Property machinery: the property's declared
        // invalidation class is marked like any other assignment.
        ok = target_adapter_.assign(value, error);
    } else if (resolved_.target_model != nullptr) {
        ok = resolved_.target_model->set_value_at(resolved_.target.path, value,
                                                  error);
    }
    applying_ = false;
    if (!ok) {
        apply_failure(std::move(error), json_type_name(value), seq);
        return;
    }
    ++counters_.updates;
    counters_.consecutive_failures = 0;
}

void Binding::apply_failure(std::string message, std::string received_type,
                            std::optional<std::uint64_t> seq,
                            std::optional<std::string> transform_name,
                            std::optional<std::size_t> transform_index) {
    // AVUI-DAT-034: silent dropping is forbidden — every failed update
    // increments the counter and records a diagnostic (§7.6.4).
    ++counters_.errors;
    ++counters_.consecutive_failures;
    BindingErrorRecord record;
    record.binding_id = decl_.id;
    record.location = decl_.location;
    record.source = decl_.source;
    record.target = decl_.target;
    record.received_type = std::move(received_type);
    record.expected_type = decl_.type;
    record.transform_name = std::move(transform_name);
    record.transform_index = transform_index;
    record.sample_sequence = seq;
    record.policy = decl_.on_error;
    record.message = message;
    errors_.push_back(record);
    if (errors_.size() > 32) { // bounded inspector log (P-7)
        errors_.pop_front();
    }
    if (services_.error_sink != nullptr) {
        services_.error_sink(record);
    }

    switch (decl_.on_error) {
    case ErrorPolicy::KeepLastGood:
        // Retain the previous value; mark the target stale (§7.6.4).
        if (resolved_.target_data_widget != nullptr) {
            resolved_.target_data_widget->set_presentation_state(
                PresentationState::Stale, {message});
        }
        break;
    case ErrorPolicy::AssignFallback: {
        std::string fallback_error;
        applying_ = true;
        if (resolved_.target.kind == BindingRef::Kind::Widget) {
            (void)target_adapter_.assign(*decl_.fallback, fallback_error);
        } else if (resolved_.target_model != nullptr) {
            (void)resolved_.target_model->set_value_at(resolved_.target.path,
                                                       *decl_.fallback,
                                                       fallback_error);
        }
        applying_ = false;
        break; // the failure itself is already recorded above
    }
    case ErrorPolicy::MarkTargetError:
        if (resolved_.target_data_widget != nullptr) {
            resolved_.target_data_widget->set_presentation_state(
                PresentationState::Error, {message});
        }
        break;
    case ErrorPolicy::DisableBinding:
        if (counters_.consecutive_failures >= decl_.disable_after) {
            detach(); // with the diagnostic recorded above (§7.6.4)
        }
        break;
    case ErrorPolicy::FailApplication:
        if (services_.error_boundary != nullptr) {
            services_.error_boundary(record);
        }
        break;
    }
}

void Binding::on_target_property_change() {
    if (!enabled_ || applying_ || decl_.direction == BindingDirection::OneWay) {
        return; // echo guard: our own writes never loop (AVUI-DAT-033)
    }
    nlohmann::json value;
    if (resolved_.target.kind == BindingRef::Kind::Widget) {
        value = target_adapter_.current();
    } else if (resolved_.target_model != nullptr) {
        value = resolved_.target_model->value_at(resolved_.target.path);
    }
    write_back(value);
}

void Binding::write_back(const nlohmann::json& value) {
    std::string error;
    bool ok = false;
    applying_ = true;
    if (resolved_.source.kind == BindingRef::Kind::Model) {
        ok = resolved_.source_model->set_value_at(resolved_.source.path, value,
                                                  error);
    } else if (resolved_.source.kind == BindingRef::Kind::Widget &&
               source_adapter_.assign != nullptr) {
        ok = source_adapter_.assign(value, error);
    }
    applying_ = false;
    if (!ok) {
        apply_failure("write-back failed: " + error, json_type_name(value),
                      std::nullopt);
    }
}

// --- freshness (Table 7.20, AVUI-DAT-038/039) ---

void Binding::refresh_freshness() {
    // Freshness is the projection of provider lifecycle + sample quality
    // onto widget presentation; only provider sources with a DataWidget
    // target participate (§7.6.5).
    if (resolved_.provider == nullptr || resolved_.target_data_widget == nullptr) {
        return;
    }
    const std::int64_t now =
        services_.clock != nullptr ? services_.clock->now_ms() : 0;
    std::optional<std::int64_t> binding_window_ms;
    if (decl_.stale_after.has_value()) {
        binding_window_ms = static_cast<std::int64_t>(
            std::llround(*decl_.stale_after * 1000.0));
    }
    const FreshnessEvaluation eval =
        evaluate_freshness(*resolved_.provider, now, binding_window_ms);
    PresentationStateMachine::Context context;
    context.message = last_error_;
    resolved_.target_data_widget->set_presentation_state(
        presentation_for_evaluation(eval), std::move(context));
    arm_stale_timer();
}

void Binding::arm_stale_timer() {
    if (stale_timer_ != 0 && services_.scheduler != nullptr) {
        services_.scheduler->cancel(stale_timer_);
        stale_timer_ = 0;
    }
    if (resolved_.provider == nullptr || resolved_.target_data_widget == nullptr ||
        services_.scheduler == nullptr ||
        !resolved_.provider->has_good_sample()) {
        return;
    }
    std::optional<std::int64_t> binding_window_ms;
    if (decl_.stale_after.has_value()) {
        binding_window_ms = static_cast<std::int64_t>(
            std::llround(*decl_.stale_after * 1000.0));
    }
    const std::int64_t now =
        services_.clock != nullptr ? services_.clock->now_ms() : 0;
    const FreshnessEvaluation eval =
        evaluate_freshness(*resolved_.provider, now, binding_window_ms);
    if (!eval.effective_stale_after_ms.has_value() ||
        eval.freshness == Freshness::Stale) {
        return;
    }
    // Scheduler-driven staleness crossing (AVUI-DAT-039): re-evaluate at
    // last-good + effective window — the binding-level override stales the
    // widget even while the provider itself stays READY.
    const std::int64_t deadline = resolved_.provider->last_good_timestamp_ms() +
                                  *eval.effective_stale_after_ms;
    std::weak_ptr<bool> alive(alive_);
    stale_timer_ = services_.scheduler->call_at(
        deadline,
        [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                stale_timer_ = 0;
                refresh_freshness();
            }
        },
        services_.scope);
}

// --- BindingEngine ---

BindingEngine::BindingEngine(Application& app, BindingContext context,
                             std::shared_ptr<const TransformRegistry> transforms,
                             std::shared_ptr<ThreadExecutor> transform_executor)
    : app_(app), context_(context), transforms_(std::move(transforms)),
      transform_executor_(std::move(transform_executor)) {
    // Default fail-application boundary: escalate to the application
    // lifecycle (§7.6.4; the file-14 error boundary is the real owner).
    error_boundary_ = [this](const BindingErrorRecord& record) {
        if (app_.can_transition(AppState::FAILED)) {
            app_.transition(AppState::FAILED,
                            "binding " + record.binding_id +
                                " failed: " + record.message);
        }
    };
}

BindingEngine::~BindingEngine() {
    // Application shutdown tears down and destroys every child Scope before
    // an embedding necessarily destroys the engine. In that state scopes_
    // contains intentionally non-owning, expired pointers; the root marker is
    // the only safe predicate to consult (AVUI-RUN-035/036). Before root
    // teardown the children are still owned and may be torn down here.
    if (!app_.root_scope().torn_down()) {
        for (auto& entry : scopes_) {
            if (entry.second != nullptr && !entry.second->torn_down()) {
                entry.second->teardown();
            }
        }
    }
    if (owns_transform_executor_ && transform_executor_ != nullptr) {
        // Bindings are detached first, then accepted work is drained before
        // their weak completion targets are destroyed.
        transform_executor_->shutdown();
    }
    scopes_.clear();
    bindings_.clear();
}

Binding& BindingEngine::add(BindingDeclaration declaration) {
    validate(declaration);
    if (const auto cycle = detect_cycle(declaration); cycle.has_value()) {
        throw BindingError(*cycle);
    }
    const ResolvedBinding resolved =
        resolve_binding(declaration, context_, transforms_.get());
    const bool needs_worker =
        std::any_of(resolved.chain.begin(), resolved.chain.end(),
                    [](const CompiledTransform& transform) {
                        return transform.placement ==
                               TransformPlacement::ManagedWorker;
                    });
    if (needs_worker && transform_executor_ == nullptr) {
        transform_executor_ = std::make_shared<ThreadExecutor>();
        owns_transform_executor_ = true;
    }
    // Address assignment (file 02 §3.5).
    const std::string address = "avui://app/" + app_.app_id() + "/binding/" +
                                encode_segment(declaration.id);
    try {
        (void)parse(address);
    } catch (const AddressError& e) {
        throw BindingError("binding '" + declaration.id +
                           "': id cannot form an address: " + e.what());
    }
    // Create the lifecycle scope before construction so any freshness or
    // delivery-recovery timer armed by initial source subscription is owned
    // by this binding from its first observable action.
    Scope& scope =
        app_.root_scope().create_child(ScopeKind::Binding,
                                       "binding:" + declaration.id);
    BindingServices binding_services = services();
    binding_services.scope = &scope;
    std::unique_ptr<Binding> binding;
    try {
        binding = std::make_unique<Binding>(
            declaration, context_, std::move(binding_services),
            transforms_.get());
    } catch (...) {
        try {
            scope.teardown();
        } catch (...) {
            // Preserve the construction failure. The inert child remains
            // closed under the application root and owns no live artifact.
        }
        throw;
    }
    binding->set_address(address);
    Binding& ref = *binding;
    const std::string id = declaration.id;
    bindings_.emplace(id, std::move(binding));
    // Per-binding scope: deterministic teardown (§7.6.2).
    Binding* raw = &ref;
    scope.on_cleanup([raw] { raw->detach(); });
    scopes_.emplace_back(id, &scope);
    return ref;
}

bool BindingEngine::remove(std::string_view id) {
    const std::string owned_id(id);
    const auto it = bindings_.find(owned_id);
    if (it == bindings_.end()) {
        return false;
    }
    it->second->detach();

    const auto scope =
        std::find_if(scopes_.begin(), scopes_.end(),
                     [&owned_id](const auto& entry) {
                         return entry.first == owned_id;
                     });
    if (scope != scopes_.end()) {
        // Retire the cleanup callback while the Binding is still alive. The
        // callback captures it non-owningly and would otherwise fire from a
        // later root/engine teardown after bindings_.erase() (AVUI-RUN-035,
        // file 06 §7.6.2).
        if (!app_.root_scope().torn_down() && scope->second != nullptr &&
            !scope->second->torn_down()) {
            scope->second->teardown();
        }
        scopes_.erase(scope);
    }
    bindings_.erase(it);
    return true;
}

Binding* BindingEngine::lookup(std::string_view id) const {
    const auto it = bindings_.find(std::string(id));
    return it != bindings_.end() ? it->second.get() : nullptr;
}

std::string BindingEngine::address_of(std::string_view id) const {
    const Binding* binding = lookup(id);
    if (binding == nullptr) {
        throw BindingError("binding engine: unknown binding '" +
                           std::string(id) + "'");
    }
    return binding->address();
}

std::vector<std::string> BindingEngine::binding_ids() const {
    std::vector<std::string> ids;
    ids.reserve(bindings_.size());
    for (const auto& entry : bindings_) {
        ids.push_back(entry.first);
    }
    return ids;
}

std::vector<std::string> BindingEngine::provider_ids_bound_to_widget(
    std::string_view widget_id) const {
    const auto path_prefix = [](std::string_view prefix,
                                std::string_view path) {
        if (prefix.empty() || prefix == path) {
            return true;
        }
        return path.size() > prefix.size() &&
               path.substr(0, prefix.size()) == prefix &&
               (path[prefix.size()] == '.' || path[prefix.size()] == '[');
    };
    const auto overlaps = [&path_prefix](const BindingRef& left,
                                         const BindingRef& right) {
        return left.kind == right.kind && left.id == right.id &&
               (path_prefix(left.path, right.path) ||
                path_prefix(right.path, left.path));
    };

    BindingRef root;
    root.kind = BindingRef::Kind::Widget;
    root.id = std::string(widget_id);
    std::vector<BindingRef> pending{std::move(root)};
    std::set<std::string> visited{pending.front().node()};
    std::set<std::string> providers;

    for (std::size_t next = 0; next < pending.size(); ++next) {
        const BindingRef demand = pending[next];
        for (const auto& [id, binding] : bindings_) {
            (void)id;
            if (!binding->enabled_) {
                continue;
            }
            const auto add_upstream = [&](const BindingRef& endpoint,
                                          const BindingRef& upstream) {
                if (!overlaps(endpoint, demand)) {
                    return;
                }
                if (upstream.kind == BindingRef::Kind::Provider) {
                    providers.insert(upstream.id);
                    return;
                }
                if (visited.insert(upstream.node()).second) {
                    pending.push_back(upstream);
                }
            };
            if (binding->decl_.direction !=
                BindingDirection::OneWayToSource) {
                add_upstream(binding->resolved_.target,
                             binding->resolved_.source);
            }
            if (binding->decl_.direction != BindingDirection::OneWay) {
                add_upstream(binding->resolved_.source,
                             binding->resolved_.target);
            }
        }
    }
    return std::vector<std::string>(providers.begin(), providers.end());
}

void BindingEngine::validate(const BindingDeclaration& declaration) const {
    if (bindings_.count(declaration.id) != 0) {
        throw BindingError("binding engine: duplicate binding id '" +
                           declaration.id + "'");
    }
    // Full resolution checks, side-effect free (the pre-terminal pipeline
    // seam, AVUI-DAT-032: invalid targets or incompatible types fail
    // validation with source-path diagnostics before terminal mode).
    (void)resolve_binding(declaration, context_, transforms_.get());
}

void BindingEngine::set_error_sink(
    std::function<void(const BindingErrorRecord&)> sink) {
    error_sink_ = std::move(sink);
}

void BindingEngine::set_error_boundary(
    std::function<void(const BindingErrorRecord&)> boundary) {
    error_boundary_ = std::move(boundary);
}

std::optional<std::string>
BindingEngine::detect_cycle(const BindingDeclaration& candidate) const {
    // The (object, path) dependency graph: each binding contributes an edge
    // source-node → target-node; two-way and to-source bindings
    // additionally contribute the reverse edge (the write-back flow,
    // AVUI-DAT-033).
    std::map<std::string, std::vector<std::pair<std::string, std::string>>>
        edges; // node → [(node, via binding id)]
    auto add_edges = [&edges](const BindingDeclaration& d) {
        const std::string from = parse_binding_ref(d.source).node();
        const std::string to = parse_binding_ref(d.target).node();
        edges[from].emplace_back(to, d.id);
        if (d.direction != BindingDirection::OneWay) {
            edges[to].emplace_back(from, d.id);
        }
    };
    for (const auto& entry : bindings_) {
        add_edges(entry.second->declaration());
    }
    add_edges(candidate);

    // DFS with an explicit color map; on a back edge report the dependency
    // path for an actionable diagnostic (AVUI-DAT-033). A cycle counts only
    // when it involves at least TWO distinct bindings: a single two-way
    // binding's forward + reverse edge pair is its own legitimate flow
    // (guarded against echoes at runtime), not a dependency cycle.
    std::map<std::string, int> color; // 0=unvisited 1=in-stack 2=done
    std::vector<std::string> stack;
    std::vector<std::string> edge_stack; // binding id used to arrive at node
    std::optional<std::string> cycle;
    std::function<void(const std::string&)> dfs = [&](const std::string& node) {
        if (cycle.has_value()) {
            return;
        }
        color[node] = 1;
        stack.push_back(node);
        for (const auto& edge : edges[node]) {
            const std::string& next = edge.first;
            if (color[next] == 1) {
                // The cycle's edges: the back edge (edge.second) plus the
                // tree edges from `next` down to the current node.
                std::vector<std::string> ids{edge.second};
                std::string path;
                bool recording = false;
                std::size_t edge_at = 0; // edge_stack index of stack front
                for (std::size_t i = 0; i < stack.size(); ++i) {
                    if (stack[i] == next && !recording) {
                        recording = true;
                        edge_at = i;
                    }
                    if (recording) {
                        if (!path.empty()) {
                            path += " -> ";
                        }
                        path += stack[i];
                        if (i > edge_at && i - 1 < edge_stack.size()) {
                            ids.push_back(edge_stack[i - 1]);
                        }
                    }
                }
                const bool single_binding =
                    std::all_of(ids.begin(), ids.end(), [&](const std::string& b) {
                        return b == ids.front();
                    });
                if (single_binding) {
                    continue; // one two-way binding's own two flows
                }
                if (!path.empty()) {
                    path += " -> ";
                }
                path += next;
                cycle = "binding.cycle: dependency cycle via binding '" +
                        edge.second + "': " + path +
                        " (AVUI-DAT-033: cycles are rejected at graph build)";
                return;
            }
            if (color[next] == 0) {
                edge_stack.push_back(edge.second);
                dfs(next);
                edge_stack.pop_back();
                if (cycle.has_value()) {
                    return;
                }
            }
        }
        stack.pop_back();
        color[node] = 2;
    };
    for (const auto& entry : edges) {
        if (color[entry.first] == 0) {
            dfs(entry.first);
            if (cycle.has_value()) {
                break;
            }
        }
    }
    return cycle;
}

BindingServices BindingEngine::services() {
    BindingServices s;
    s.queue = &app_.queue();
    s.scheduler = &app_.scheduler();
    s.clock = &app_.clock();
    s.transform_executor = transform_executor_.get();
    s.error_sink = error_sink_;
    s.error_boundary = error_boundary_;
    return s;
}

} // namespace avui::data
