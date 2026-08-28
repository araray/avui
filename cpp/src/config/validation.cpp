// Declarative registry/reference validation — Table 8.8 stages 6-7.
#include <avui/config/validation.hpp>

#include <algorithm>
#include <functional>
#include <iterator>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/data/registry.hpp>
#include <avui/data/transforms.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::config {
namespace {

constexpr std::string_view kRegistryTypeCode = "AVC-REGISTRY-TYPE";
constexpr std::string_view kRegistryProfileCode = "AVC-REGISTRY-PROFILE";
constexpr std::string_view kRegistryProfileDeniedCode =
    "AVC-REGISTRY-PROFILE-DENIED";
constexpr std::string_view kRegistryPluginCode = "AVC-REGISTRY-PLUGIN";
constexpr std::string_view kRegistryTransformCode = "AVC-REGISTRY-TRANSFORM";
constexpr std::string_view kReferenceDanglingCode = "AVC-REFERENCE-DANGLING";
constexpr std::string_view kReferenceDuplicateCode = "AVC-REFERENCE-DUPLICATE";
constexpr std::string_view kReferenceChildrenCode = "AVC-REFERENCE-CHILDREN";
constexpr std::string_view kReferenceSlotCode = "AVC-REFERENCE-SLOT";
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
        if (!limit_reported_) {
            diagnostics_.push_back(Diagnostic{
                std::string(kDiagnosticLimitCode), DiagnosticSeverity::Error,
                "registry/reference diagnostics exceed the configured "
                "ceiling of " +
                    std::to_string(maximum_),
                document_.location_for(""), "", std::nullopt,
                document_.import_chain_for("")});
            limit_reported_ = true;
        }
    }

    std::vector<Diagnostic> take() { return std::move(diagnostics_); }

  private:
    const SourceDocument& document_;
    std::size_t maximum_;
    std::vector<Diagnostic> diagnostics_;
    bool limit_reported_ = false;
};

std::set<std::string> strings_at(const nlohmann::json& value) {
    std::set<std::string> result;
    if (!value.is_array()) {
        return result;
    }
    for (const auto& item : value) {
        if (item.is_string()) {
            result.insert(item.get<std::string>());
        }
    }
    return result;
}

bool contains(const std::set<std::string>& values, std::string_view value) {
    return values.find(std::string(value)) != values.end();
}

std::string choices(const std::set<std::string>& values) {
    std::string result;
    for (const std::string& value : values) {
        if (!result.empty()) {
            result += ", ";
        }
        result += value;
    }
    return result;
}

void validate_registered_name(DiagnosticSink& sink,
                              const std::set<std::string>& catalog,
                              const nlohmann::json& declaration,
                              const std::string& path, std::string_view kind,
                              std::string_view field = "type") {
    const auto type = declaration.find(std::string(field));
    if (type == declaration.end() || !type->is_string()) {
        return; // Stage 5 owns missing/type diagnostics.
    }
    const std::string name = type->get<std::string>();
    if (!contains(catalog, name)) {
        sink.add(kRegistryTypeCode,
                 "unregistered " + std::string(kind) + " type '" + name + "'",
                 child_path(path, field),
                 catalog.empty()
                     ? std::nullopt
                     : std::optional<std::string>{"registered types: " +
                                                  choices(catalog)});
    }
}

void walk_widgets(const nlohmann::json& widget, const std::string& path,
                  const std::function<void(const nlohmann::json&,
                                           const std::string&)>& visitor) {
    if (!widget.is_object()) {
        return;
    }
    visitor(widget, path);
    if (const auto children = widget.find("children");
        children != widget.end() && children->is_array()) {
        for (std::size_t index = 0; index < children->size(); ++index) {
            walk_widgets((*children)[index],
                         index_path(child_path(path, "children"), index),
                         visitor);
        }
    }
    if (const auto slots = widget.find("slots");
        slots != widget.end() && slots->is_object()) {
        for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
            walk_widgets(slot.value(),
                         child_path(child_path(path, "slots"), slot.key()),
                         visitor);
        }
    }
}

void for_each_widget(const nlohmann::json& document,
                     const std::function<void(const nlohmann::json&,
                                              const std::string&)>& visitor) {
    const auto views = document.find("views");
    if (views == document.end() || !views->is_object()) {
        return;
    }
    for (auto view = views->begin(); view != views->end(); ++view) {
        const std::string view_path = child_path("/views", view.key());
        if (!view->is_object()) {
            continue;
        }
        if (const auto children = view->find("children");
            children != view->end() && children->is_array()) {
            for (std::size_t index = 0; index < children->size(); ++index) {
                walk_widgets(
                    (*children)[index],
                    index_path(child_path(view_path, "children"), index),
                    visitor);
            }
        }
        if (const auto slots = view->find("slots");
            slots != view->end() && slots->is_object()) {
            for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
                walk_widgets(
                    slot.value(),
                    child_path(child_path(view_path, "slots"), slot.key()),
                    visitor);
            }
        }
    }
}

const nlohmann::json* active_profile(const SourceDocument& document,
                                     const RegistryValidationOptions& options,
                                     std::string& name) {
    if (options.profile_override.has_value()) {
        name = *options.profile_override;
    } else {
        const auto application = document.value.find("application");
        if (application != document.value.end() && application->is_object()) {
            const auto profile = application->find("profile");
            if (profile != application->end() && profile->is_string()) {
                name = profile->get<std::string>();
            }
        }
    }
    const auto& profiles = profile_matrix_document().at("profiles");
    const auto found = profiles.find(name);
    return found == profiles.end() ? nullptr : &*found;
}

void validate_transform_entry(DiagnosticSink& sink,
                              const DeclarativeCatalog& catalog,
                              const std::set<std::string>& declarations,
                              const nlohmann::json& entry,
                              const std::string& path) {
    if (!entry.is_string()) {
        return;
    }
    const std::string spelling = entry.get<std::string>();
    if (contains(catalog.transform_types, spelling) ||
        contains(declarations, spelling)) {
        return;
    }
    data::TransformExpression expression;
    data::TransformCompileError error;
    if (!data::compile_transform(spelling, expression, error)) {
        sink.add(kRegistryTransformCode,
                 "transform '" + spelling +
                     "' is neither registered nor a valid restricted "
                     "expression: " +
                     error.message,
                 path);
    }
}

std::set<std::string> declaration_names(const nlohmann::json& document,
                                        std::string_view section) {
    std::set<std::string> result;
    const auto declarations = document.find(std::string(section));
    if (declarations == document.end() || !declarations->is_object()) {
        return result;
    }
    for (auto item = declarations->begin(); item != declarations->end();
         ++item) {
        result.insert(item.key());
    }
    return result;
}

std::set<std::string> widget_names(const nlohmann::json& document,
                                   DiagnosticSink& sink) {
    std::set<std::string> result;
    for_each_widget(document, [&result, &sink](const nlohmann::json& widget,
                                               const std::string& path) {
        const auto id = widget.find("id");
        if (id == widget.end() || !id->is_string()) {
            return;
        }
        const std::string name = id->get<std::string>();
        if (!result.insert(name).second) {
            sink.add(kReferenceDuplicateCode,
                     "duplicate widget id '" + name + "'",
                     child_path(path, "id"));
        }
    });
    return result;
}

std::set<std::string> theme_names(const nlohmann::json& document,
                                  DiagnosticSink& sink) {
    std::set<std::string> result;
    const auto themes = document.find("themes");
    if (themes == document.end() || !themes->is_array()) {
        return result;
    }
    for (std::size_t index = 0; index < themes->size(); ++index) {
        const auto& theme = (*themes)[index];
        if (!theme.is_object()) {
            continue;
        }
        const auto name = theme.find("name");
        if (name == theme.end() || !name->is_string()) {
            continue;
        }
        const std::string spelling = name->get<std::string>();
        if (!result.insert(spelling).second) {
            sink.add(kReferenceDuplicateCode,
                     "duplicate theme name '" + spelling + "'",
                     child_path(index_path("/themes", index), "name"));
        }
    }
    return result;
}

bool resolves(std::string_view body, const std::set<std::string>& symbols) {
    for (const std::string& symbol : symbols) {
        if (body == symbol ||
            (body.size() > symbol.size() &&
             body.substr(0, symbol.size()) == symbol &&
             (body[symbol.size()] == '.' || body[symbol.size()] == '/'))) {
            return true;
        }
    }
    return false;
}

void validate_reference(
    const nlohmann::json& value, const std::string& path,
    const std::set<std::string>& allowed_prefixes,
    const std::map<std::string, std::set<std::string>>& symbols,
    DiagnosticSink& sink) {
    if (!value.is_string()) {
        return;
    }
    const std::string spelling = value.get<std::string>();
    for (const std::string& prefix : allowed_prefixes) {
        const std::string marker = prefix + ":";
        if (spelling.rfind(marker, 0) != 0) {
            continue;
        }
        const auto names = symbols.find(prefix);
        if (names == symbols.end()) {
            return;
        }
        const std::string_view body(spelling.data() + marker.size(),
                                    spelling.size() - marker.size());
        if (!resolves(body, names->second)) {
            sink.add(kReferenceDanglingCode,
                     "dangling " + prefix + " reference '" + spelling + "'",
                     path,
                     names->second.empty()
                         ? std::nullopt
                         : std::optional<std::string>{
                               "available " + prefix +
                               " names: " + choices(names->second)});
        }
        return;
    }
    sink.add(kReferenceDanglingCode,
             "reference '" + spelling +
                 "' has an invalid namespace for this "
                 "field",
             path, "allowed namespaces: " + choices(allowed_prefixes));
}

void validate_reference_array(
    const nlohmann::json& value, const std::string& path,
    const std::set<std::string>& allowed_prefixes,
    const std::map<std::string, std::set<std::string>>& symbols,
    DiagnosticSink& sink) {
    if (!value.is_array()) {
        return;
    }
    for (std::size_t index = 0; index < value.size(); ++index) {
        validate_reference(value[index], index_path(path, index),
                           allowed_prefixes, symbols, sink);
    }
}

} // namespace

DeclarativeCatalog core_declarative_catalog() {
    DeclarativeCatalog catalog;
    const auto& widgets = widgets::builtin_widget_names();
    catalog.widget_types.insert(widgets.begin(), widgets.end());
    const data::ProviderRegistry providers =
        data::make_core_provider_registry();
    const std::vector<std::string> provider_names = providers.names();
    catalog.provider_types.insert(provider_names.begin(), provider_names.end());
    catalog.model_types = {"scalar", "object", "keyed-list", "selection",
                           "tree",   "table",  "validation", "stream"};
    catalog.parser_types = {"raw", "lines", "columns",    "csv",
                            "tsv", "json",  "jsonl",      "regex",
                            "kv",  "proc",  "passthrough"};
    const auto transforms = data::TransformRegistry::with_builtins();
    const std::vector<std::string> transform_names = transforms->names();
    catalog.transform_types.insert(transform_names.begin(),
                                   transform_names.end());
    catalog.command_names = {"list.cursor_edge",
                             "list.cursor_move",
                             "list.cursor_page",
                             "list.filter",
                             "list.filter_clear",
                             "list.select_all",
                             "list.select_clear",
                             "list.select_toggle",
                             "list.sort_cycle",
                             "model.export",
                             "table.autowidth",
                             "table.cursor_edge",
                             "table.cursor_move",
                             "table.cursor_page",
                             "table.filter",
                             "table.resize_column",
                             "table.select_all",
                             "table.select_clear",
                             "table.select_toggle",
                             "table.sort",
                             "text.copy",
                             "text.cut",
                             "text.delete",
                             "text.insert",
                             "text.move_boundary",
                             "text.move_cursor",
                             "text.move_line",
                             "text.move_page",
                             "text.paste",
                             "text.select",
                             "text.submit",
                             "view.follow_toggle",
                             "view.scroll_document",
                             "view.scroll_horizontal",
                             "view.scroll_line",
                             "view.scroll_page",
                             "view.search",
                             "view.search_next",
                             "view.search_prev",
                             "view.toggle_wrap",
                             "widget.activate"};
    catalog.child_container_types = {"dock", "overlay", "scroll-view", "stack"};
    return catalog;
}

SourceResult validate_app_registry(SourceDocument document,
                                   RegistryValidationOptions options) {
    DiagnosticSink sink(document, options.max_diagnostics);
    std::string profile_name;
    const nlohmann::json* profile =
        active_profile(document, options, profile_name);
    if (profile == nullptr) {
        sink.add(kRegistryProfileCode,
                 "unknown declarative profile '" + profile_name + "'",
                 "/application/profile");
    }
    const std::set<std::string> allowed_widgets =
        profile == nullptr ? std::set<std::string>{}
                           : strings_at(profile->at("widgets").at("allow"));
    const std::set<std::string> allowed_providers =
        profile == nullptr ? std::set<std::string>{}
                           : strings_at(profile->at("providers").at("allow"));

    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto declaration = providers->begin();
             declaration != providers->end(); ++declaration) {
            const std::string path =
                child_path("/providers", declaration.key());
            if (!declaration->is_object()) {
                continue;
            }
            validate_registered_name(sink, options.catalog.provider_types,
                                     *declaration, path, "provider");
            const auto type = declaration->find("type");
            if (type != declaration->end() && type->is_string()) {
                const std::string name = type->get<std::string>();
                if (name == "callable") {
                    sink.add(kRegistryTypeCode,
                             "provider type 'callable' is code-only and cannot "
                             "be serialized",
                             child_path(path, "type"));
                } else if (profile != nullptr &&
                           contains(options.catalog.provider_types, name) &&
                           !contains(allowed_providers, name)) {
                    sink.add(kRegistryProfileDeniedCode,
                             "provider type '" + name +
                                 "' is unavailable in "
                                 "profile '" +
                                 profile_name + "'",
                             child_path(path, "type"));
                }
            }
            const auto parser = declaration->find("parser");
            if (parser != declaration->end() && parser->is_object()) {
                validate_registered_name(sink, options.catalog.parser_types,
                                         *parser, child_path(path, "parser"),
                                         "parser", "kind");
            }
        }
    }

    const auto models = document.value.find("models");
    if (models != document.value.end() && models->is_object()) {
        for (auto declaration = models->begin(); declaration != models->end();
             ++declaration) {
            if (declaration->is_object()) {
                validate_registered_name(
                    sink, options.catalog.model_types, *declaration,
                    child_path("/models", declaration.key()), "model");
            }
        }
    }

    for_each_widget(document.value, [&sink, &options, profile, &allowed_widgets,
                                     &profile_name](
                                        const nlohmann::json& widget,
                                        const std::string& path) {
        validate_registered_name(sink, options.catalog.widget_types, widget,
                                 path, "widget");
        const auto type = widget.find("type");
        if (profile != nullptr && type != widget.end() && type->is_string() &&
            contains(options.catalog.widget_types, type->get<std::string>()) &&
            !contains(allowed_widgets, type->get<std::string>())) {
            sink.add(kRegistryProfileDeniedCode,
                     "widget type '" + type->get<std::string>() +
                         "' is unavailable in profile '" + profile_name + "'",
                     child_path(path, "type"));
        }
    });

    const std::set<std::string> declared_transforms =
        declaration_names(document.value, "transforms");
    const auto transforms = document.value.find("transforms");
    if (transforms != document.value.end() && transforms->is_object()) {
        for (auto declaration = transforms->begin();
             declaration != transforms->end(); ++declaration) {
            validate_transform_entry(
                sink, options.catalog, declared_transforms, declaration.value(),
                child_path("/transforms", declaration.key()));
        }
    }
    const auto bindings = document.value.find("bindings");
    if (bindings != document.value.end() && bindings->is_array()) {
        for (std::size_t binding_index = 0; binding_index < bindings->size();
             ++binding_index) {
            const auto& binding = (*bindings)[binding_index];
            if (!binding.is_object()) {
                continue;
            }
            const auto chain = binding.find("transform");
            if (chain == binding.end() || !chain->is_array()) {
                continue;
            }
            const std::string chain_path =
                child_path(index_path("/bindings", binding_index), "transform");
            for (std::size_t index = 0; index < chain->size(); ++index) {
                validate_transform_entry(sink, options.catalog,
                                         declared_transforms, (*chain)[index],
                                         index_path(chain_path, index));
            }
        }
    }

    const auto plugins = document.value.find("plugins");
    if (plugins != document.value.end() && plugins->is_array()) {
        for (std::size_t index = 0; index < plugins->size(); ++index) {
            const auto& plugin = (*plugins)[index];
            if (!plugin.is_object()) {
                continue;
            }
            const auto name = plugin.find("name");
            if (name != plugin.end() && name->is_string() &&
                !contains(options.catalog.plugin_names,
                          name->get<std::string>())) {
                sink.add(kRegistryPluginCode,
                         "unregistered plugin metadata '" +
                             name->get<std::string>() + "'",
                         child_path(index_path("/plugins", index), "name"));
            }
        }
    }

    SourceResult result;
    result.document = std::move(document);
    result.diagnostics = sink.take();
    return result;
}

SourceResult validate_app_references(SourceDocument document,
                                     RegistryValidationOptions options) {
    DiagnosticSink sink(document, options.max_diagnostics);
    std::map<std::string, std::set<std::string>> symbols;
    symbols["provider"] = declaration_names(document.value, "providers");
    symbols["model"] = declaration_names(document.value, "models");
    symbols["transform"] = declaration_names(document.value, "transforms");
    symbols["transform"].insert(options.catalog.transform_types.begin(),
                                options.catalog.transform_types.end());
    symbols["command"] = declaration_names(document.value, "commands");
    symbols["command"].insert(options.catalog.command_names.begin(),
                              options.catalog.command_names.end());
    symbols["widget"] = widget_names(document.value, sink);
    symbols["theme"] = theme_names(document.value, sink);

    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            if (!provider->is_object()) {
                continue;
            }
            const auto sources = provider->find("sources");
            if (sources != provider->end()) {
                validate_reference_array(
                    *sources,
                    child_path(child_path("/providers", provider.key()),
                               "sources"),
                    {"provider"}, symbols, sink);
            }
        }
    }

    const auto models = document.value.find("models");
    if (models != document.value.end() && models->is_object()) {
        for (auto model = models->begin(); model != models->end(); ++model) {
            if (!model->is_object()) {
                continue;
            }
            const auto host = model->find("host");
            if (host != model->end()) {
                validate_reference(
                    *host,
                    child_path(child_path("/models", model.key()), "host"),
                    {"model"}, symbols, sink);
            }
        }
    }

    const auto bindings = document.value.find("bindings");
    if (bindings != document.value.end() && bindings->is_array()) {
        for (std::size_t index = 0; index < bindings->size(); ++index) {
            const auto& binding = (*bindings)[index];
            if (!binding.is_object()) {
                continue;
            }
            const std::string path = index_path("/bindings", index);
            if (const auto source = binding.find("source");
                source != binding.end()) {
                validate_reference(*source, child_path(path, "source"),
                                   {"model", "provider", "widget"}, symbols,
                                   sink);
            }
            if (const auto target = binding.find("target");
                target != binding.end()) {
                validate_reference(*target, child_path(path, "target"),
                                   {"model", "provider", "widget"}, symbols,
                                   sink);
            }
        }
    }

    const auto commands = document.value.find("commands");
    if (commands != document.value.end() && commands->is_object()) {
        for (auto command = commands->begin(); command != commands->end();
             ++command) {
            if (!command->is_object()) {
                continue;
            }
            const auto reference = command->find("command");
            if (reference != command->end()) {
                validate_reference(
                    *reference,
                    child_path(child_path("/commands", command.key()),
                               "command"),
                    {"command"}, symbols, sink);
            }
        }
    }

    const auto keymaps = document.value.find("keymaps");
    if (keymaps != document.value.end() && keymaps->is_array()) {
        for (std::size_t index = 0; index < keymaps->size(); ++index) {
            const auto& keymap = (*keymaps)[index];
            if (!keymap.is_object()) {
                continue;
            }
            const auto command = keymap.find("command");
            if (command != keymap.end()) {
                validate_reference(
                    *command,
                    child_path(index_path("/keymaps", index), "command"),
                    {"command"}, symbols, sink);
            }
        }
    }

    for_each_widget(document.value, [&sink, &options,
                                     &symbols](const nlohmann::json& widget,
                                               const std::string& path) {
        const auto type = widget.find("type");
        if (type == widget.end() || !type->is_string()) {
            return;
        }
        const std::string name = type->get<std::string>();
        if (const auto model = widget.find("model"); model != widget.end()) {
            validate_reference(*model, child_path(path, "model"), {"model"},
                               symbols, sink);
        }
        if (const auto command = widget.find("command");
            command != widget.end()) {
            validate_reference(*command, child_path(path, "command"),
                               {"command"}, symbols, sink);
        }
        if (const auto theme = widget.find("theme"); theme != widget.end()) {
            validate_reference(*theme, child_path(path, "theme"), {"theme"},
                               symbols, sink);
        }
        if (widget.contains("children") &&
            !contains(options.catalog.child_container_types, name)) {
            sink.add(kReferenceChildrenCode,
                     "widget type '" + name +
                         "' does not declare ordered children",
                     child_path(path, "children"));
        }
        const auto slots = widget.find("slots");
        if (slots == widget.end() || !slots->is_object()) {
            return;
        }
        const auto declared = options.catalog.widget_slots.find(name);
        for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
            if (declared == options.catalog.widget_slots.end() ||
                !contains(declared->second, slot.key())) {
                sink.add(kReferenceSlotCode,
                         "widget type '" + name + "' has no declared slot '" +
                             slot.key() + "'",
                         child_path(child_path(path, "slots"), slot.key()));
            }
        }
    });

    SourceResult result;
    result.document = std::move(document);
    result.diagnostics = sink.take();
    return result;
}

SourceResult load_resolved_app(const std::filesystem::path& root_path,
                               CompositionOptions composition_options,
                               StructuralValidationOptions structural_options,
                               RegistryValidationOptions registry_options) {
    SourceResult result = load_structurally_validated_app(
        root_path, std::move(composition_options),
        std::move(structural_options));
    if (!result.document.has_value()) {
        return result;
    }
    SourceResult registry =
        validate_app_registry(std::move(*result.document), registry_options);
    result.document = std::move(registry.document);
    result.diagnostics.insert(
        result.diagnostics.end(),
        std::make_move_iterator(registry.diagnostics.begin()),
        std::make_move_iterator(registry.diagnostics.end()));
    SourceResult references = validate_app_references(
        std::move(*result.document), std::move(registry_options));
    result.document = std::move(references.document);
    result.diagnostics.insert(
        result.diagnostics.end(),
        std::make_move_iterator(references.diagnostics.begin()),
        std::make_move_iterator(references.diagnostics.end()));
    return result;
}

} // namespace avui::config
