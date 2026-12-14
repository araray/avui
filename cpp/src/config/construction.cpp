// Off-terminal declarative construction planning — Table 8.8 stage 10.
#include <avui/config/validation.hpp>

#include <algorithm>
#include <cstdint>
#include <functional>
#include <iterator>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace avui::config {
namespace {

constexpr std::string_view kWidgetSchemaCode = "AVC-PLAN-WIDGET-SCHEMA";
constexpr std::string_view kWidgetConfigCode = "AVC-PLAN-WIDGET-CONFIG";
constexpr std::string_view kFocusCode = "AVC-PLAN-FOCUS";
constexpr std::string_view kProviderCycleCode = "AVC-PLAN-PROVIDER-CYCLE";
constexpr std::string_view kModelCycleCode = "AVC-PLAN-MODEL-CYCLE";
constexpr std::string_view kBindingCode = "AVC-PLAN-BINDING";
constexpr std::string_view kBindingCycleCode = "AVC-PLAN-BINDING-CYCLE";
constexpr std::string_view kDiagnosticLimitCode = "AVC-DIAGNOSTIC-LIMIT";

std::string pointer_escape(std::string_view key) {
    std::string out;
    for (const char value : key) {
        if (value == '~') {
            out += "~0";
        } else if (value == '/') {
            out += "~1";
        } else {
            out.push_back(value);
        }
    }
    return out;
}

std::string child_path(std::string_view parent, std::string_view key) {
    return std::string(parent) + "/" + pointer_escape(key);
}

std::string index_path(std::string_view parent, std::size_t index) {
    return std::string(parent) + "/" + std::to_string(index);
}

class DiagnosticSink {
  public:
    DiagnosticSink(const SourceDocument& document, std::size_t maximum)
        : document_(document), maximum_(maximum) {}

    void add(std::string_view code, std::string message,
             const std::string& path,
             std::optional<std::string> suggestion = std::nullopt) {
        if (diagnostics_.size() < maximum_) {
            diagnostics_.push_back(Diagnostic{
                std::string(code), DiagnosticSeverity::Error,
                std::move(message), document_.location_for(path), path,
                std::move(suggestion), document_.import_chain_for(path)});
            return;
        }
        report_limit();
    }

    void append(std::vector<Diagnostic> diagnostics) {
        for (Diagnostic& diagnostic : diagnostics) {
            if (diagnostics_.size() >= maximum_) {
                report_limit();
                return;
            }
            diagnostics_.push_back(std::move(diagnostic));
        }
    }

    std::size_t remaining() const noexcept {
        return diagnostics_.size() < maximum_ ? maximum_ - diagnostics_.size()
                                              : 0;
    }

    std::vector<Diagnostic> take() { return std::move(diagnostics_); }

  private:
    void report_limit() {
        if (limit_reported_) {
            return;
        }
        diagnostics_.push_back(Diagnostic{
            std::string(kDiagnosticLimitCode), DiagnosticSeverity::Error,
            "construction-plan diagnostics exceed the configured ceiling of " +
                std::to_string(maximum_),
            document_.location_for(""), "", std::nullopt,
            document_.import_chain_for("")});
        limit_reported_ = true;
    }

    const SourceDocument& document_;
    std::size_t maximum_;
    std::vector<Diagnostic> diagnostics_;
    bool limit_reported_ = false;
};

std::string string_value(const nlohmann::json& object, std::string_view key,
                         std::string fallback = {}) {
    if (!object.is_object()) {
        return fallback;
    }
    const auto found = object.find(std::string(key));
    return found != object.end() && found->is_string()
               ? found->get<std::string>()
               : fallback;
}

bool bool_value(const nlohmann::json& object, std::string_view key,
                bool fallback = false) {
    if (!object.is_object()) {
        return fallback;
    }
    const auto found = object.find(std::string(key));
    return found != object.end() && found->is_boolean() ? found->get<bool>()
                                                        : fallback;
}

bool contains(const std::set<std::string>& values, std::string_view value) {
    return values.find(std::string(value)) != values.end();
}

std::set<std::string> declaration_names(const nlohmann::json& document,
                                        std::string_view section) {
    std::set<std::string> names;
    const auto declarations = document.find(std::string(section));
    if (declarations == document.end() || !declarations->is_object()) {
        return names;
    }
    for (auto declaration = declarations->begin();
         declaration != declarations->end(); ++declaration) {
        names.insert(declaration.key());
    }
    return names;
}

std::optional<std::string>
resolved_symbol(std::string_view body, const std::set<std::string>& symbols) {
    std::optional<std::string> best;
    for (const std::string& symbol : symbols) {
        if (body == symbol ||
            (body.size() > symbol.size() &&
             body.substr(0, symbol.size()) == symbol &&
             (body[symbol.size()] == '.' || body[symbol.size()] == '/'))) {
            if (!best.has_value() || symbol.size() > best->size()) {
                best = symbol;
            }
        }
    }
    return best;
}

struct ResolvedReference {
    std::string prefix;
    std::string id;
    std::string property_path;
    std::string node;
};

std::optional<ResolvedReference>
resolve_reference(const nlohmann::json& value,
                  const std::map<std::string, std::set<std::string>>& symbols) {
    if (!value.is_string()) {
        return std::nullopt;
    }
    const std::string spelling = value.get<std::string>();
    const std::size_t colon = spelling.find(':');
    if (colon == std::string::npos) {
        return std::nullopt;
    }
    const std::string prefix = spelling.substr(0, colon);
    const auto names = symbols.find(prefix);
    if (names == symbols.end()) {
        return std::nullopt;
    }
    const std::string body = spelling.substr(colon + 1);
    const auto id = resolved_symbol(body, names->second);
    if (!id.has_value()) {
        return std::nullopt;
    }
    std::string property_path = body.substr(id->size());
    if (!property_path.empty() &&
        (property_path.front() == '.' || property_path.front() == '/')) {
        property_path.erase(property_path.begin());
    }
    return ResolvedReference{prefix, *id, std::move(property_path), spelling};
}

nlohmann::json materialize_defaults(const nlohmann::json& value,
                                    const nlohmann::json& schema) {
    nlohmann::json result = value;
    if (result.is_object()) {
        const auto properties = schema.find("properties");
        if (properties == schema.end() || !properties->is_object()) {
            return result;
        }
        for (auto property = properties->begin(); property != properties->end();
             ++property) {
            const auto found = result.find(property.key());
            if (found == result.end()) {
                const auto initial = property->find("default");
                if (initial != property->end()) {
                    result[property.key()] = *initial;
                }
                continue;
            }
            found.value() = materialize_defaults(*found, *property);
        }
    } else if (result.is_array()) {
        const auto items = schema.find("items");
        if (items != schema.end()) {
            for (auto& item : result) {
                item = materialize_defaults(item, *items);
            }
        }
    }
    return result;
}

nlohmann::json source_json(const SourceDocument& document,
                           const std::string& path) {
    const SourceLocation source = document.location_for(path);
    nlohmann::json import_chain = nlohmann::json::array();
    for (const SourceLocation& site : document.import_chain_for(path)) {
        import_chain.push_back({{"file", site.file},
                                {"line", site.line},
                                {"column", site.column}});
    }
    return {{"file", source.file},
            {"line", source.line},
            {"column", source.column},
            {"import_chain", std::move(import_chain)}};
}

struct GraphDependency {
    std::string target;
    std::string path;
};

std::vector<std::string> topological_order(
    const std::map<std::string, std::vector<GraphDependency>>& dependencies,
    DiagnosticSink& sink, std::string_view code, std::string_view kind) {
    std::map<std::string, int> color;
    std::vector<std::string> stack;
    std::vector<std::string> order;
    std::set<std::string> reported;
    std::function<void(const std::string&)> visit =
        [&](const std::string& node) {
            if (color[node] == 2) {
                return;
            }
            if (color[node] == 1) {
                return;
            }
            color[node] = 1;
            stack.push_back(node);
            const auto found = dependencies.find(node);
            if (found != dependencies.end()) {
                for (const GraphDependency& dependency : found->second) {
                    if (color[dependency.target] == 1) {
                        const auto beginning = std::find(
                            stack.begin(), stack.end(), dependency.target);
                        std::string cycle;
                        for (auto item = beginning; item != stack.end();
                             ++item) {
                            if (!cycle.empty()) {
                                cycle += " -> ";
                            }
                            cycle += *item;
                        }
                        cycle += " -> " + dependency.target;
                        if (reported.insert(cycle).second) {
                            sink.add(code,
                                     std::string(kind) +
                                         " dependency cycle: " + cycle,
                                     dependency.path);
                        }
                        continue;
                    }
                    visit(dependency.target);
                }
            }
            stack.pop_back();
            color[node] = 2;
            order.push_back(node);
        };
    for (const auto& [node, unused] : dependencies) {
        (void)unused;
        visit(node);
    }
    return order;
}

std::map<std::string, std::vector<GraphDependency>>
provider_dependencies(const SourceDocument& document) {
    std::map<std::string, std::vector<GraphDependency>> graph;
    const std::set<std::string> names =
        declaration_names(document.value, "providers");
    const auto providers = document.value.find("providers");
    if (providers == document.value.end() || !providers->is_object()) {
        return graph;
    }
    for (auto provider = providers->begin(); provider != providers->end();
         ++provider) {
        graph[provider.key()];
        if (!provider->is_object()) {
            continue;
        }
        const auto sources = provider->find("sources");
        if (sources == provider->end() || !sources->is_array()) {
            continue;
        }
        const std::string base =
            child_path(child_path("/providers", provider.key()), "sources");
        for (std::size_t index = 0; index < sources->size(); ++index) {
            if (!(*sources)[index].is_string()) {
                continue;
            }
            const std::string spelling = (*sources)[index].get<std::string>();
            constexpr std::string_view prefix = "provider:";
            if (spelling.rfind(prefix, 0) != 0) {
                continue;
            }
            const auto dependency = resolved_symbol(
                std::string_view(spelling).substr(prefix.size()), names);
            if (dependency.has_value()) {
                graph[provider.key()].push_back(
                    {*dependency, index_path(base, index)});
            }
        }
    }
    return graph;
}

std::map<std::string, std::vector<GraphDependency>>
model_dependencies(const SourceDocument& document) {
    std::map<std::string, std::vector<GraphDependency>> graph;
    const std::set<std::string> names =
        declaration_names(document.value, "models");
    const auto models = document.value.find("models");
    if (models == document.value.end() || !models->is_object()) {
        return graph;
    }
    for (auto model = models->begin(); model != models->end(); ++model) {
        graph[model.key()];
        if (!model->is_object()) {
            continue;
        }
        const auto host = model->find("host");
        if (host == model->end() || !host->is_string()) {
            continue;
        }
        const std::string spelling = host->get<std::string>();
        constexpr std::string_view prefix = "model:";
        if (spelling.rfind(prefix, 0) != 0) {
            continue;
        }
        const auto dependency = resolved_symbol(
            std::string_view(spelling).substr(prefix.size()), names);
        if (dependency.has_value()) {
            graph[model.key()].push_back(
                {*dependency,
                 child_path(child_path("/models", model.key()), "host")});
        }
    }
    return graph;
}

struct PlannedWidget {
    std::string id;
    std::string type;
    std::string view;
    std::string path;
    bool focusable = false;
    nlohmann::json config;
};

const nlohmann::json* widget_property_rule(const PlannedWidget& widget,
                                           std::string_view property,
                                           const DeclarativeCatalog& catalog) {
    const auto schema = catalog.widget_config_schemas.find(widget.type);
    if (schema == catalog.widget_config_schemas.end()) {
        return nullptr;
    }
    const auto properties = schema->second.find("properties");
    if (properties == schema->second.end() || !properties->is_object()) {
        return nullptr;
    }
    const auto found = properties->find(std::string(property));
    return found == properties->end() ? nullptr : &*found;
}

std::string binding_access(const nlohmann::json* rule) {
    if (rule == nullptr || !rule->is_object()) {
        return {};
    }
    return string_value(*rule, "x-avui-binding");
}

bool readable(std::string_view access) {
    return access == "read" || access == "read-write";
}

bool writable(std::string_view access) {
    return access == "write" || access == "read-write";
}

void validate_widget_endpoint(
    DiagnosticSink& sink, const ResolvedReference& reference,
    const std::string& path, bool require_read, bool require_write,
    const std::map<std::string, PlannedWidget>& widgets,
    const DeclarativeCatalog& catalog) {
    const auto widget = widgets.find(reference.id);
    if (widget == widgets.end()) {
        return; // Stage 7 owns dangling references.
    }
    const std::string property = reference.property_path;
    if (property.empty()) {
        sink.add(kBindingCode,
                 "widget binding endpoint '" + reference.node +
                     "' requires a property path",
                 path);
        return;
    }
    const nlohmann::json* rule =
        widget_property_rule(widget->second, property, catalog);
    if (rule == nullptr) {
        sink.add(kBindingCode,
                 "widget '" + reference.id + "' of type '" +
                     widget->second.type + "' has no declared property '" +
                     property + "'",
                 path);
        return;
    }
    const std::string access = binding_access(rule);
    if (require_read && !readable(access)) {
        sink.add(kBindingCode,
                 "widget property '" + reference.id + "." + property +
                     "' is not a readable binding source",
                 path);
    }
    if (require_write && !writable(access)) {
        sink.add(kBindingCode,
                 "widget property '" + reference.id + "." + property +
                     "' is not a writable binding target",
                 path);
    }
}

struct BindingEdge {
    std::string target;
    std::string binding_id;
    std::string path;
};

void validate_binding_cycles(
    DiagnosticSink& sink,
    const std::map<std::string, std::vector<BindingEdge>>& edges) {
    std::map<std::string, int> color;
    std::vector<std::string> stack;
    std::vector<std::string> edge_stack;
    std::set<std::string> reported;
    std::function<void(const std::string&)> visit =
        [&](const std::string& node) {
            color[node] = 1;
            stack.push_back(node);
            const auto found = edges.find(node);
            if (found != edges.end()) {
                for (const BindingEdge& edge : found->second) {
                    if (color[edge.target] == 1) {
                        const auto beginning =
                            std::find(stack.begin(), stack.end(), edge.target);
                        const std::size_t offset = static_cast<std::size_t>(
                            std::distance(stack.begin(), beginning));
                        std::vector<std::string> ids{edge.binding_id};
                        std::string cycle;
                        for (std::size_t index = offset; index < stack.size();
                             ++index) {
                            if (!cycle.empty()) {
                                cycle += " -> ";
                            }
                            cycle += stack[index];
                            if (index > offset &&
                                index - 1 < edge_stack.size()) {
                                ids.push_back(edge_stack[index - 1]);
                            }
                        }
                        cycle += " -> " + edge.target;
                        const bool single_binding =
                            std::all_of(ids.begin(), ids.end(),
                                        [&ids](const std::string& id) {
                                            return id == ids.front();
                                        });
                        if (!single_binding && reported.insert(cycle).second) {
                            sink.add(kBindingCycleCode,
                                     "binding dependency cycle: " + cycle,
                                     edge.path);
                        }
                        continue;
                    }
                    if (color[edge.target] == 0) {
                        edge_stack.push_back(edge.binding_id);
                        visit(edge.target);
                        edge_stack.pop_back();
                    }
                }
            }
            stack.pop_back();
            color[node] = 2;
        };
    for (const auto& [node, unused] : edges) {
        (void)unused;
        if (color[node] == 0) {
            visit(node);
        }
    }
}

std::vector<std::string>
validate_bindings(DiagnosticSink& sink, const SourceDocument& document,
                  const std::map<std::string, PlannedWidget>& widgets,
                  const DeclarativeCatalog& catalog) {
    std::vector<std::string> order;
    std::map<std::string, std::set<std::string>> symbols;
    symbols["provider"] = declaration_names(document.value, "providers");
    symbols["model"] = declaration_names(document.value, "models");
    for (const auto& [id, unused] : widgets) {
        (void)unused;
        symbols["widget"].insert(id);
    }
    std::map<std::string, std::vector<BindingEdge>> edges;
    const auto bindings = document.value.find("bindings");
    if (bindings == document.value.end() || !bindings->is_array()) {
        return order;
    }
    for (std::size_t index = 0; index < bindings->size(); ++index) {
        const auto& binding = (*bindings)[index];
        if (!binding.is_object()) {
            continue;
        }
        const std::string base = index_path("/bindings", index);
        const std::string id = string_value(binding, "id");
        if (!id.empty()) {
            order.push_back(id);
        }
        const auto source_value = binding.find("source");
        const auto target_value = binding.find("target");
        if (source_value == binding.end() || target_value == binding.end()) {
            continue;
        }
        const auto source = resolve_reference(*source_value, symbols);
        const auto target = resolve_reference(*target_value, symbols);
        if (!source.has_value() || !target.has_value()) {
            continue;
        }
        const std::string source_path = child_path(base, "source");
        const std::string target_path = child_path(base, "target");
        const std::string direction =
            string_value(binding, "direction", "one-way");
        if (source->prefix == "widget" && direction != "one-way-to-source") {
            validate_widget_endpoint(sink, *source, source_path, true, false,
                                     widgets, catalog);
        }
        if (target->prefix == "provider") {
            sink.add(kBindingCode,
                     "provider '" + target->id +
                         "' is not a writable binding target",
                     target_path);
        } else if (target->prefix == "widget") {
            validate_widget_endpoint(sink, *target, target_path, false, true,
                                     widgets, catalog);
        }
        if (direction != "one-way") {
            if (source->prefix == "provider") {
                sink.add(kBindingCode,
                         "to-source binding direction requires a writable "
                         "source, but provider '" +
                             source->id + "' is read-only",
                         source_path);
            } else if (source->prefix == "widget") {
                validate_widget_endpoint(sink, *source, source_path, false,
                                         true, widgets, catalog);
            }
            if (target->prefix == "widget") {
                validate_widget_endpoint(sink, *target, target_path, true,
                                         false, widgets, catalog);
            }
        }
        edges[source->node].push_back({target->node, id, base});
        if (direction != "one-way") {
            edges[target->node].push_back({source->node, id, base});
        }
    }
    validate_binding_cycles(sink, edges);
    return order;
}

std::string effective_profile(const SourceDocument& document,
                              const ConstructionPlanOptions& options) {
    if (options.profile_override.has_value()) {
        return *options.profile_override;
    }
    const auto application = document.value.find("application");
    return application != document.value.end()
               ? string_value(*application, "profile")
               : std::string{};
}

nlohmann::json effective_settings(const SourceDocument& document,
                                  std::string_view profile_name) {
    nlohmann::json settings = nlohmann::json::object();
    const auto& profiles = profile_matrix_document().at("profiles");
    const auto profile = profiles.find(std::string(profile_name));
    if (profile != profiles.end() && profile->is_object()) {
        const auto defaults = profile->find("defaults");
        if (defaults != profile->end() && defaults->is_object()) {
            settings = *defaults;
        }
    }
    const auto declared = document.value.find("settings");
    if (declared != document.value.end() && declared->is_object()) {
        for (auto setting = declared->begin(); setting != declared->end();
             ++setting) {
            settings[setting.key()] = setting.value();
        }
    }
    return settings;
}

nlohmann::json construction_declarations(const SourceDocument& document) {
    nlohmann::json declarations = nlohmann::json::object();
    const auto preserve = [&document, &declarations](std::string_view name,
                                                     nlohmann::json fallback) {
        const auto section = document.value.find(std::string(name));
        declarations[std::string(name)] =
            section != document.value.end() ? *section : std::move(fallback);
    };
    preserve("providers", nlohmann::json::object());
    preserve("models", nlohmann::json::object());
    preserve("transforms", nlohmann::json::object());
    preserve("bindings", nlohmann::json::array());
    preserve("commands", nlohmann::json::object());
    preserve("keymaps", nlohmann::json::array());
    preserve("themes", nlohmann::json::array());
    preserve("persistence", nlohmann::json::object());
    preserve("control", nlohmann::json::object());
    preserve("plugins", nlohmann::json::array());

    nlohmann::json extensions = nlohmann::json::object();
    if (document.value.is_object()) {
        for (auto member = document.value.begin();
             member != document.value.end(); ++member) {
            if (member.key().rfind("x-", 0) == 0) {
                extensions[member.key()] = member.value();
            }
        }
    }
    declarations["extensions"] = std::move(extensions);
    return declarations;
}

void validate_progress_config(DiagnosticSink& sink,
                              const PlannedWidget& widget,
                              const std::set<std::string>& transform_names) {
    if (widget.type != "progress-bar") {
        return;
    }
    const auto fields = widget.config.find("detail_fields");
    if (fields != widget.config.end() && fields->is_array()) {
        for (std::size_t index = 0; index < fields->size(); ++index) {
            const auto& name = (*fields)[index];
            if (name.is_string() &&
                transform_names.find(name.get<std::string>()) ==
                    transform_names.end()) {
                sink.add(kWidgetConfigCode,
                         "progress-bar detail_fields names an unregistered "
                         "transform '" + name.get<std::string>() + "'",
                         index_path(child_path(widget.path, "detail_fields"),
                         index));
            }
        }
    }
    if (!widget.config.is_object()) {
        return;
    }
    const auto minimum = widget.config.find("min");
    const auto maximum = widget.config.find("max");
    const auto value = widget.config.find("value");
    if (minimum == widget.config.end() || maximum == widget.config.end() ||
        !minimum->is_number() || !maximum->is_number()) {
        return;
    }
    const double low = minimum->get<double>();
    const double high = maximum->get<double>();
    if (low > high) {
        sink.add(kWidgetConfigCode, "progress-bar min must not exceed max",
                 widget.path);
        return;
    }
    if (string_value(widget.config, "clamp_policy") == "error" &&
        value != widget.config.end() && value->is_number()) {
        const double current = value->get<double>();
        if (current < low || current > high) {
            sink.add(kWidgetConfigCode,
                     "progress-bar value is outside [min,max] under "
                     "clamp_policy: error",
                     child_path(widget.path, "value"));
        }
    }
}

void validate_container_vectors(DiagnosticSink& sink,
                                const PlannedWidget& widget) {
    if (!widget.config.is_object()) {
        return;
    }
    std::size_t children = 0;
    const auto child_nodes = widget.config.find("children");
    if (child_nodes != widget.config.end() && child_nodes->is_array()) {
        children = child_nodes->size();
    }
    for (const std::string field : {"tracks", "items", "edges", "extents",
                                    "placements", "weights", "minima"}) {
        const auto values = widget.config.find(field);
        if (values != widget.config.end() && values->is_array() &&
            values->size() > children) {
            sink.add(kWidgetConfigCode,
                     "container field '" + field + "' has " +
                         std::to_string(values->size()) + " entries for only " +
                         std::to_string(children) + " children",
                     child_path(widget.path, field));
        }
    }
}

void validate_tabs_config(DiagnosticSink& sink, const PlannedWidget& widget) {
    if (widget.type != "tabs" || !widget.config.is_object()) {
        return;
    }
    const auto children = widget.config.find("children");
    const auto active = widget.config.find("active_index");
    if (children == widget.config.end() || !children->is_array() ||
        active == widget.config.end() || !active->is_number_integer()) {
        return;
    }
    const std::int64_t selected = active->get<std::int64_t>();
    if (selected >= 0 &&
        static_cast<std::uint64_t>(selected) >= children->size()) {
        sink.add(kWidgetConfigCode,
                 "tabs active_index must select one of its children",
                 child_path(widget.path, "active_index"));
    }
}

} // namespace

ConstructionResult
build_app_construction_plan(SourceDocument document,
                            ConstructionPlanOptions options) {
    struct PendingFocus {
        std::string view;
        std::string target;
        std::string path;
    };

    DiagnosticSink sink(document, options.max_diagnostics);
    std::map<std::string, PlannedWidget> widgets_by_id;
    std::map<std::string, std::vector<std::string>> widgets_by_view;
    std::vector<PendingFocus> pending_focus;
    nlohmann::json widget_plan = nlohmann::json::array();
    nlohmann::json view_plan = nlohmann::json::array();
    // Registered transforms plus any document-declared transform names, for
    // progress-bar detail_fields registration checks.
    std::set<std::string> transform_names = options.catalog.transform_types;
    const auto declared_transforms = document.value.find("transforms");
    if (declared_transforms != document.value.end() &&
        declared_transforms->is_object()) {
        for (auto entry = declared_transforms->begin();
             entry != declared_transforms->end(); ++entry) {
            transform_names.insert(entry.key());
        }
    }

    std::function<void(const nlohmann::json&, const std::string&,
                       const std::string&, std::optional<std::string>,
                       std::string)>
        plan_widget;
    plan_widget = [&](const nlohmann::json& widget, const std::string& path,
                      const std::string& view,
                      std::optional<std::string> parent, std::string relation) {
        if (!widget.is_object()) {
            return;
        }
        const std::string id = string_value(widget, "id");
        const std::string type = string_value(widget, "type");
        nlohmann::json config = widget;
        const auto schema = options.catalog.widget_config_schemas.find(type);
        if (!type.empty() && contains(options.catalog.widget_types, type) &&
            schema == options.catalog.widget_config_schemas.end()) {
            sink.add(kWidgetSchemaCode,
                     "registered widget type '" + type +
                         "' has no config-schema document",
                     child_path(path, "type"));
        } else if (schema != options.catalog.widget_config_schemas.end()) {
            StructuralValidationOptions fragment_options;
            fragment_options.strict_unknown_keys = options.strict_unknown_keys;
            fragment_options.max_diagnostics = sink.remaining();
            if (fragment_options.max_diagnostics > 0) {
                sink.append(validate_schema_fragment(
                    document, widget, schema->second, path, fragment_options));
            }
            config = materialize_defaults(widget, schema->second);
        }
        bool focusable = contains(options.catalog.focusable_widget_types, type);
        if (type == "label" && bool_value(config, "selectable")) {
            focusable = true;
        }
        if (!id.empty()) {
            PlannedWidget planned{id, type, view, path, focusable, config};
            widgets_by_id.emplace(id, planned);
            widgets_by_view[view].push_back(id);
            validate_progress_config(sink, planned, transform_names);
            validate_container_vectors(sink, planned);
            validate_tabs_config(sink, planned);
        }
        widget_plan.push_back(
            {{"id", id},
             {"type", type},
             {"view", view},
             {"parent", parent.has_value() ? nlohmann::json(*parent)
                                           : nlohmann::json(nullptr)},
             {"relation", std::move(relation)},
             {"focusable", focusable},
             {"config", std::move(config)},
             {"object_path", path},
             {"source", source_json(document, path)}});

        const auto children = widget.find("children");
        if (children != widget.end() && children->is_array()) {
            const std::string base = child_path(path, "children");
            for (std::size_t index = 0; index < children->size(); ++index) {
                plan_widget((*children)[index], index_path(base, index), view,
                            id.empty() ? parent
                                       : std::optional<std::string>{id},
                            "child:" + std::to_string(index));
            }
        }
        const auto slots = widget.find("slots");
        if (slots != widget.end() && slots->is_object()) {
            for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
                plan_widget(
                    slot.value(),
                    child_path(child_path(path, "slots"), slot.key()), view,
                    id.empty() ? parent : std::optional<std::string>{id},
                    "slot:" + slot.key());
            }
        }
        const auto body = widget.find("body");
        if (type == "dialog" && body != widget.end() && body->is_object()) {
            plan_widget(*body, child_path(path, "body"), view,
                        id.empty() ? parent
                                   : std::optional<std::string>{id},
                        "slot:body");
        }
    };

    const auto views = document.value.find("views");
    if (views != document.value.end() && views->is_object()) {
        for (auto view = views->begin(); view != views->end(); ++view) {
            if (!view->is_object()) {
                continue;
            }
            const std::string view_path = child_path("/views", view.key());
            nlohmann::json roots = nlohmann::json::array();
            const auto children = view->find("children");
            if (children != view->end() && children->is_array()) {
                const std::string base = child_path(view_path, "children");
                for (std::size_t index = 0; index < children->size(); ++index) {
                    const std::string id =
                        string_value((*children)[index], "id");
                    if (!id.empty()) {
                        roots.push_back(id);
                    }
                    plan_widget((*children)[index], index_path(base, index),
                                view.key(), std::nullopt,
                                "root:" + std::to_string(index));
                }
            }
            const auto slots = view->find("slots");
            if (slots != view->end() && slots->is_object()) {
                for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
                    const std::string id = string_value(slot.value(), "id");
                    if (!id.empty()) {
                        roots.push_back(id);
                    }
                    plan_widget(
                        slot.value(),
                        child_path(child_path(view_path, "slots"), slot.key()),
                        view.key(), std::nullopt, "root-slot:" + slot.key());
                }
            }
            std::optional<std::string> entry;
            const auto focus = view->find("focus");
            if (focus != view->end() && focus->is_string()) {
                entry = focus->get<std::string>();
                pending_focus.push_back(
                    {view.key(), *entry, child_path(view_path, "focus")});
            } else {
                for (const std::string& id : widgets_by_view[view.key()]) {
                    const auto candidate = widgets_by_id.find(id);
                    if (candidate != widgets_by_id.end() &&
                        candidate->second.focusable) {
                        entry = id;
                        break;
                    }
                }
            }
            view_plan.push_back(
                {{"id", view.key()},
                 {"roots", std::move(roots)},
                 {"focus_entry", entry.has_value() ? nlohmann::json(*entry)
                                                   : nlohmann::json(nullptr)}});
        }
    }

    for (const PendingFocus& focus : pending_focus) {
        const auto target = widgets_by_id.find(focus.target);
        if (target == widgets_by_id.end()) {
            continue; // Stage 7 owns dangling references.
        }
        if (target->second.view != focus.view) {
            sink.add(kFocusCode,
                     "view focus target '" + focus.target +
                         "' belongs to view '" + target->second.view + "'",
                     focus.path);
        } else if (!target->second.focusable) {
            sink.add(kFocusCode,
                     "view focus target '" + focus.target +
                         "' is not focusable",
                     focus.path);
        }
    }

    const std::vector<std::string> providers = topological_order(
        provider_dependencies(document), sink, kProviderCycleCode, "provider");
    const std::vector<std::string> models = topological_order(
        model_dependencies(document), sink, kModelCycleCode, "model");
    const std::vector<std::string> bindings =
        validate_bindings(sink, document, widgets_by_id, options.catalog);

    nlohmann::json commands = nlohmann::json::array();
    for (const std::string& name :
         declaration_names(document.value, "commands")) {
        commands.push_back(name);
    }
    nlohmann::json themes = nlohmann::json::array();
    const auto theme_declarations = document.value.find("themes");
    if (theme_declarations != document.value.end() &&
        theme_declarations->is_array()) {
        for (const auto& theme : *theme_declarations) {
            const std::string name = string_value(theme, "name");
            if (!name.empty()) {
                themes.push_back(name);
            }
        }
    }

    const std::string profile = effective_profile(document, options);
    nlohmann::json application = nlohmann::json::object();
    const auto declared_application = document.value.find("application");
    if (declared_application != document.value.end() &&
        declared_application->is_object()) {
        application = *declared_application;
    }
    application["profile"] = profile;
    ConstructionPlan plan{{
        {"application", std::move(application)},
        {"effective_settings", effective_settings(document, profile)},
        {"declarations", construction_declarations(document)},
        {"provider_order", providers},
        {"model_order", models},
        {"views", std::move(view_plan)},
        {"widgets", std::move(widget_plan)},
        {"binding_order", bindings},
        {"command_order", std::move(commands)},
        {"theme_order", std::move(themes)},
    }};
    const auto declared_persistence = document.value.find("persistence");
    if (declared_persistence != document.value.end()) {
        plan.value["persistence"] = *declared_persistence;
    }

    ConstructionResult result;
    result.source.document = std::move(document);
    result.source.diagnostics = sink.take();
    result.plan = std::move(plan);
    return result;
}

ConstructionResult
load_fully_validated_app(const std::filesystem::path& root_path,
                         CompositionOptions composition_options,
                         StructuralValidationOptions structural_options,
                         RegistryValidationOptions registry_options,
                         SemanticValidationOptions semantic_options,
                         SecurityValidationOptions security_options,
                         ConstructionPlanOptions construction_options) {
    // One immutable metadata snapshot must govern registry, semantic, and
    // construction checks. Registry options are the loader's catalog seam;
    // direct construction-plan callers can still supply their own snapshot.
    semantic_options.catalog = registry_options.catalog;
    construction_options.catalog = registry_options.catalog;

    std::optional<std::string> profile_override;
    if (construction_options.profile_override.has_value()) {
        profile_override = construction_options.profile_override;
    } else if (security_options.profile_override.has_value()) {
        profile_override = security_options.profile_override;
    } else if (registry_options.profile_override.has_value()) {
        profile_override = registry_options.profile_override;
    }
    if (profile_override.has_value()) {
        registry_options.profile_override = profile_override;
        security_options.profile_override = profile_override;
        construction_options.profile_override = profile_override;
    }

    SourceResult source = load_security_validated_app(
        root_path, std::move(composition_options),
        std::move(structural_options), std::move(registry_options),
        std::move(semantic_options), std::move(security_options));
    if (!source.document.has_value()) {
        return ConstructionResult{std::move(source), std::nullopt};
    }
    ConstructionResult construction = build_app_construction_plan(
        std::move(*source.document), std::move(construction_options));
    source.document = std::move(construction.source.document);
    source.diagnostics.insert(
        source.diagnostics.end(),
        std::make_move_iterator(construction.source.diagnostics.begin()),
        std::make_move_iterator(construction.source.diagnostics.end()));
    construction.source = std::move(source);
    return construction;
}

} // namespace avui::config
