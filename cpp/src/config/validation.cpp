// Declarative registry/reference validation — Table 8.8 stages 6-7.
#include <avui/config/validation.hpp>

#include <algorithm>
#include <functional>
#include <iterator>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/data/exec.hpp>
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
constexpr std::string_view kSemanticDuplicateCode = "AVC-SEMANTIC-DUPLICATE";
constexpr std::string_view kSemanticExecutionCode = "AVC-SEMANTIC-EXECUTION";
constexpr std::string_view kSemanticBindingCode = "AVC-SEMANTIC-BINDING";
constexpr std::string_view kSemanticLintCode = "AVC-SEMANTIC-LINT";
constexpr std::string_view kSemanticTreeCode = "AVC-SEMANTIC-TREE";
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
             std::optional<std::string> suggestion = std::nullopt,
             DiagnosticSeverity severity = DiagnosticSeverity::Error) {
        if (diagnostics_.size() < maximum_) {
            diagnostics_.push_back(Diagnostic{
                std::string(code), severity, std::move(message),
                document_.location_for(path), path, std::move(suggestion),
                document_.import_chain_for(path)});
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
    if (const auto body = widget.find("body");
        body != widget.end() && body->is_object() &&
        widget.value("type", "") == "dialog") {
        walk_widgets(*body, child_path(path, "body"), visitor);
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

bool resolves(std::string_view body, const std::set<std::string>& symbols) {
    return resolved_symbol(body, symbols).has_value();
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
    if (spelling.empty()) {
        return;
    }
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

std::optional<std::string>
reference_symbol(const nlohmann::json& value, std::string_view prefix,
                 const std::set<std::string>& symbols) {
    if (!value.is_string()) {
        return std::nullopt;
    }
    const std::string spelling = value.get<std::string>();
    const std::string marker = std::string(prefix) + ":";
    if (spelling.rfind(marker, 0) != 0) {
        return std::nullopt;
    }
    return resolved_symbol(std::string_view(spelling).substr(marker.size()),
                           symbols);
}

std::set<std::string> lint_suppressions(const nlohmann::json& document) {
    std::set<std::string> result;
    const auto settings = document.find("settings");
    if (settings == document.end() || !settings->is_object()) {
        return result;
    }
    const auto lint = settings->find("lint");
    if (lint == settings->end() || !lint->is_object()) {
        return result;
    }
    const auto disabled = lint->find("disable");
    if (disabled == lint->end() || !disabled->is_array()) {
        return result;
    }
    for (const auto& id : *disabled) {
        if (id.is_string()) {
            result.insert(id.get<std::string>());
        }
    }
    return result;
}

const nlohmann::json* lint_definition(std::string_view id) {
    const auto& lints = lint_catalog_document().at("lints");
    for (const auto& lint : lints) {
        if (lint.at("id").get<std::string>() == id) {
            return &lint;
        }
    }
    return nullptr;
}

std::string
interpolate_message(std::string message,
                    const std::map<std::string, std::string>& replacements) {
    for (const auto& [name, value] : replacements) {
        const std::string marker = "{" + name + "}";
        std::size_t offset = 0;
        while ((offset = message.find(marker, offset)) != std::string::npos) {
            message.replace(offset, marker.size(), value);
            offset += value.size();
        }
    }
    return message;
}

void emit_lint(DiagnosticSink& sink, const std::set<std::string>& suppressed,
               bool strict, std::string_view id, const std::string& path,
               const std::map<std::string, std::string>& replacements) {
    if (contains(suppressed, id)) {
        return;
    }
    const nlohmann::json* definition = lint_definition(id);
    if (definition == nullptr) {
        return;
    }
    const std::string declared_severity =
        definition->at("severity").get<std::string>();
    DiagnosticSeverity severity = DiagnosticSeverity::Warning;
    if (declared_severity == "info") {
        severity = DiagnosticSeverity::Info;
    } else if (declared_severity == "error-leaning" && strict) {
        severity = DiagnosticSeverity::Error;
    }
    sink.add(id,
             interpolate_message(definition->at("message").get<std::string>(),
                                 replacements),
             path, definition->at("remediation").get<std::string>(), severity);
}

bool overlapping_keymap_scope(const nlohmann::json& left,
                              const nlohmann::json& right) {
    const std::string left_when =
        left.contains("when") && left.at("when").is_string()
            ? left.at("when").get<std::string>()
            : "";
    const std::string right_when =
        right.contains("when") && right.at("when").is_string()
            ? right.at("when").get<std::string>()
            : "";
    if (left_when.empty() || right_when.empty() || left_when == right_when) {
        return true;
    }
    const auto state_dimension = [](const std::string& predicate) {
        static const std::map<std::string, std::string> dimensions = {
            {"state:available", "availability"},
            {"state:unavailable", "availability"},
            {"state:loading", "availability"},
            {"state:error", "availability"},
            {"state:enabled", "enablement"},
            {"state:disabled", "enablement"},
            {"state:visible", "visibility"},
            {"state:hidden", "visibility"},
            {"state:collapsed", "visibility"},
        };
        const auto found = dimensions.find(predicate);
        return found == dimensions.end() ? std::string() : found->second;
    };
    const std::string left_dimension = state_dimension(left_when);
    const std::string right_dimension = state_dimension(right_when);
    // Two different values of one orthogonal state dimension cannot hold at
    // once. All other distinct selectors are conservatively considered
    // potentially overlapping; avoiding a warning requires a provable split.
    return left_dimension.empty() || left_dimension != right_dimension;
}

bool tree_has_focusable(const nlohmann::json& widget,
                        const DeclarativeCatalog& catalog) {
    bool found = false;
    walk_widgets(
        widget, "",
        [&found, &catalog](const nlohmann::json& node, const std::string&) {
            const auto type = node.find("type");
            if (type != node.end() && type->is_string() &&
                contains(catalog.focusable_widget_types,
                         type->get<std::string>())) {
                found = true;
            }
        });
    return found;
}

bool command_has_handler(const std::string& name,
                         const nlohmann::json& commands,
                         const DeclarativeCatalog& catalog,
                         std::set<std::string>& visiting) {
    if (contains(catalog.command_names, name)) {
        return true;
    }
    if (!commands.is_object() || !commands.contains(name) ||
        !commands.at(name).is_object() || !visiting.insert(name).second) {
        return false;
    }
    const auto reference = commands.at(name).find("command");
    if (reference == commands.at(name).end()) {
        visiting.erase(name);
        return false;
    }
    std::set<std::string> names;
    for (auto command = commands.begin(); command != commands.end();
         ++command) {
        names.insert(command.key());
    }
    names.insert(catalog.command_names.begin(), catalog.command_names.end());
    const std::optional<std::string> target =
        reference_symbol(*reference, "command", names);
    const bool result =
        target.has_value() &&
        command_has_handler(*target, commands, catalog, visiting);
    visiting.erase(name);
    return result;
}

std::string ascii_lower(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](char byte) {
        return byte >= 'A' && byte <= 'Z' ? static_cast<char>(byte + 32) : byte;
    });
    return value;
}

bool looks_sensitive_key(std::string_view key) {
    const std::string lowered = ascii_lower(std::string(key));
    for (const std::string_view marker :
         {"password", "passwd", "token", "secret", "credential", "api_key",
          "api-key", "authorization"}) {
        if (lowered.find(marker) != std::string::npos) {
            return true;
        }
    }
    return false;
}

void lint_inline_secrets(const nlohmann::json& value, const std::string& path,
                         const std::set<std::string>& suppressed, bool strict,
                         const std::set<std::string>& secret_paths,
                         DiagnosticSink& sink) {
    if (value.is_array()) {
        for (std::size_t index = 0; index < value.size(); ++index) {
            lint_inline_secrets(value[index], index_path(path, index),
                                suppressed, strict, secret_paths, sink);
        }
        return;
    }
    if (!value.is_object()) {
        return;
    }
    for (auto member = value.begin(); member != value.end(); ++member) {
        if (member.key().rfind("x-", 0) == 0) {
            continue;
        }
        const std::string member_path = child_path(path, member.key());
        if (looks_sensitive_key(member.key()) && member->is_string() &&
            !contains(secret_paths, member_path)) {
            const std::string text = member->get<std::string>();
            if (!text.empty() && text.rfind("${secret:", 0) != 0) {
                emit_lint(sink, suppressed, strict, "AVL-SECRET-INLINE",
                          member_path, {{"path", member_path}});
            }
        }
        lint_inline_secrets(*member, member_path, suppressed, strict,
                            secret_paths, sink);
    }
}

} // namespace

DeclarativeCatalog core_declarative_catalog() {
    DeclarativeCatalog catalog;
    const auto& widget_names = widgets::builtin_widget_names();
    catalog.widget_types.insert(widget_names.begin(), widget_names.end());
    WidgetRegistry widget_registry;
    const RegistrationResult widget_result =
        widgets::register_builtin_widgets(widget_registry);
    if (widget_result.ok) {
        for (const std::string& name : widget_registry.names()) {
            const WidgetRegistration* registration =
                widget_registry.lookup(name);
            if (registration != nullptr &&
                !registration->config_schema_document.is_null()) {
                catalog.widget_config_schemas.emplace(
                    name, registration->config_schema_document);
            }
        }
    }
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
    catalog.command_names = {"app.diagnostics_dump",
                             "app.force_quit_confirmation",
                             "app.interrupt",
                             "app.print_above",
                             "app.quit",
                             "app.suspend",
                             "approval.allow",
                             "approval.cycle_scope",
                             "approval.deny",
                             "approval.toggle_details",
                             "dialog.accept",
                             "dialog.cancel",
                             "dialog.dismiss",
                             "form.select_option",
                             "form.toggle",
                             "list.cursor_end",
                             "list.cursor_edge",
                             "list.cursor_home",
                             "list.cursor_move",
                             "list.cursor_next",
                             "list.cursor_page",
                             "list.cursor_prev",
                             "list.filter",
                             "list.filter_clear",
                             "list.select_all",
                             "list.select_clear",
                             "list.select_toggle",
                             "list.sort_cycle",
                             "model.export",
                             "menu.invoke",
                             "notifications.dismiss",
                             "notifications.dismiss_all",
                             "notifications.open_history",
                             "overlay.dismiss",
                             "palette.open",
                             "select.open",
                             "session.new",
                             "status.refresh",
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
                             "tree.collapse",
                             "tree.cursor_child",
                             "tree.cursor_edge",
                             "tree.cursor_move",
                             "tree.cursor_page",
                             "tree.cursor_parent",
                             "tree.expand",
                             "tree.select_clear",
                             "tree.select_toggle",
                             "tree.toggle",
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
                             "composer.cancel",
                             "composer.complete",
                             "composer.completion.apply",
                             "composer.external_editor",
                             "composer.history.next",
                             "composer.history.previous",
                             "composer.redo",
                             "composer.submit",
                             "composer.template.expand",
                             "composer.undo",
                             "diff.apply",
                             "diff.hunk.next",
                             "diff.hunk.previous",
                             "diff.mode.toggle",
                             "diff.reject",
                             "diff.scroll.line",
                             "diff.scroll.page",
                             "transcript.block.toggle",
                             "transcript.timestamps.toggle",
                             "tool.cancel",
                             "tool.cursor.down",
                             "tool.cursor.up",
                             "tool.detail.toggle",
                             "tool.retry",
                             "task.approval.open",
                             "task.branch.toggle",
                             "task.cancel",
                             "task.cursor.child",
                             "task.cursor.move",
                             "task.cursor.page",
                             "task.cursor.parent",
                             "task.detail.close",
                             "task.detail.open",
                             "task.log.open",
                             "task.retry",
                             "task.selection.clear",
                             "task.selection.toggle",
                             "view.follow_toggle",
                             "view.scroll_document",
                             "view.scroll_horizontal",
                             "view.scroll_line",
                             "view.scroll_page",
                             "view.scroll_to",
                             "view.search",
                             "view.search_next",
                             "view.search_prev",
                             "view.toggle_wrap",
                             "view.next",
                             "view.previous",
                             "widget.activate"};
    catalog.child_container_types = {"dock", "flex", "frame", "grid",
                                     "overlay", "scroll-view", "split",
                                     "stack", "tabs"};
    catalog.focusable_widget_types = {
        "button",          "checkbox",     "command-palette",
        "list-view",       "menu",         "radio-group",
        "select",          "table",        "text-area",
        "text-input",      "text-view",    "toggle",
        "tree-view",       "agent-composer", "agent-diff-view",
        "agent-graph",
        "agent-tool-inspector",
        "agent-transcript", "markdown-view"};
    return catalog;
}

DeclarativeCatalog declarative_catalog(const WidgetRegistry& registry) {
    const data::ProviderRegistry providers =
        data::make_core_provider_registry();
    return declarative_catalog(registry, providers);
}

DeclarativeCatalog declarative_catalog(
    const WidgetRegistry& registry,
    const data::ProviderRegistry& providers) {
    DeclarativeCatalog catalog = core_declarative_catalog();
    const std::set<std::string> core_widget_types = catalog.widget_types;
    catalog.widget_types.clear();
    catalog.child_container_types.clear();
    catalog.focusable_widget_types.clear();
    catalog.widget_slots.clear();
    catalog.profile_independent_widget_types.clear();
    catalog.widget_config_schemas.clear();
    catalog.provider_types.clear();
    const std::vector<std::string> provider_names = providers.names();
    catalog.provider_types.insert(provider_names.begin(), provider_names.end());

    for (const std::string& name : registry.names()) {
        const WidgetRegistration* registration = registry.lookup(name);
        if (registration == nullptr) {
            continue;
        }
        catalog.widget_types.insert(name);
        if (registration->child_container) {
            catalog.child_container_types.insert(name);
        }
        if (registration->focusable) {
            catalog.focusable_widget_types.insert(name);
        }
        if (!registration->slots.empty()) {
            catalog.widget_slots.emplace(name, registration->slots);
        }
        if (!contains(core_widget_types, name)) {
            catalog.profile_independent_widget_types.insert(name);
        }
        if (!registration->config_schema_document.is_null()) {
            catalog.widget_config_schemas.emplace(
                name, registration->config_schema_document);
        }
    }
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
            !contains(options.catalog.profile_independent_widget_types,
                      type->get<std::string>()) &&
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
                !options.allow_optional_plugin_declarations &&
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

    const auto declared_settings = document.value.find("settings");
    if (declared_settings != document.value.end() &&
        declared_settings->is_object()) {
        const auto agent_model = declared_settings->find("agent_model");
        if (agent_model != declared_settings->end() &&
            agent_model->is_object()) {
            const auto provider = agent_model->find("provider");
            if (provider != agent_model->end()) {
                validate_reference(*provider,
                                   "/settings/agent_model/provider",
                                   {"provider"}, symbols, sink);
            }
        }
    }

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

    const auto views = document.value.find("views");
    if (views != document.value.end() && views->is_object()) {
        for (auto view = views->begin(); view != views->end(); ++view) {
            if (!view->is_object()) {
                continue;
            }
            const auto focus = view->find("focus");
            if (focus != view->end() && focus->is_string() &&
                !contains(symbols["widget"], focus->get<std::string>())) {
                sink.add(kReferenceDanglingCode,
                         "view focus target '" + focus->get<std::string>() +
                             "' does not name a widget",
                         child_path(child_path("/views", view.key()), "focus"));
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
        if (name == "dialog") {
            const auto actions = widget.find("actions");
            if (actions != widget.end() && actions->is_array()) {
                for (std::size_t index = 0; index < actions->size(); ++index) {
                    const nlohmann::json& action = (*actions)[index];
                    if (!action.is_object()) {
                        continue;
                    }
                    const auto command = action.find("command");
                    if (command != action.end() && command->is_string() &&
                        !command->get_ref<const std::string&>().empty()) {
                        validate_reference(
                            *command,
                            child_path(index_path(child_path(path, "actions"),
                                                  index),
                                       "command"),
                            {"command"}, symbols, sink);
                    }
                }
            }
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

SourceResult validate_app_semantics(SourceDocument document,
                                    SemanticValidationOptions options) {
    DiagnosticSink sink(document, options.max_diagnostics);
    const std::set<std::string> suppressed = lint_suppressions(document.value);
    for (const std::string& id : suppressed) {
        if (lint_definition(id) == nullptr) {
            sink.add(kSemanticLintCode,
                     "lint suppression '" + id +
                         "' is not present in avui.lints/v1",
                     "/settings/lint/disable");
        }
    }
    const std::set<std::string> provider_names =
        declaration_names(document.value, "providers");
    const std::set<std::string> model_names =
        declaration_names(document.value, "models");
    std::map<std::string, std::vector<std::size_t>> provider_bindings;
    std::set<std::string> used_providers;

    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            if (!provider->is_object()) {
                continue;
            }
            const std::string path = child_path("/providers", provider.key());
            const std::string type =
                provider->contains("type") && provider->at("type").is_string()
                    ? provider->at("type").get<std::string>()
                    : "";
            if (type == "command" || type == "command-stream") {
                const bool shell = bool_value(*provider, "shell");
                const bool argv = provider->contains("argv");
                const bool cmd = provider->contains("cmd");
                const bool command = provider->contains("command");
                const std::size_t forms = static_cast<std::size_t>(argv) +
                                          static_cast<std::size_t>(cmd) +
                                          static_cast<std::size_t>(command);
                const bool valid_form =
                    shell ? (!argv && forms == 1 && (cmd || command))
                          : (!command && forms == 1 && (argv || cmd));
                if (!valid_form || (argv && provider->at("argv").is_array() &&
                                    provider->at("argv").empty())) {
                    sink.add(kSemanticExecutionCode,
                             shell ? "shell command provider requires exactly "
                                     "one cmd/command string and no argv"
                                   : "command provider requires exactly one "
                                     "non-empty argv or cmd form",
                             path);
                }
                if (!shell && cmd && provider->at("cmd").is_string()) {
                    std::vector<std::string> tokens;
                    data::TokenizeError error;
                    if (!data::shlex_split(
                            provider->at("cmd").get<std::string>(), tokens,
                            error)) {
                        sink.add(kSemanticExecutionCode,
                                 "cmd tokenization failed at byte " +
                                     std::to_string(error.position) + ": " +
                                     error.message,
                                 child_path(path, "cmd"));
                    }
                }
                if (shell) {
                    emit_lint(sink, suppressed, options.strict,
                              "AVL-COMMAND-SHELL", child_path(path, "shell"),
                              {{"name", provider.key()}});
                }
            }
            if (string_value(*provider, "overlap") == "parallel" &&
                !provider->contains("max_parallel")) {
                sink.add(kSemanticExecutionCode,
                         "overlap: parallel requires max_parallel", path,
                         "add a positive max_parallel bound");
            }
            if (type == "combined") {
                const auto sources = provider->find("sources");
                if (sources == provider->end() || !sources->is_array() ||
                    sources->size() < 2) {
                    sink.add(kSemanticExecutionCode,
                             "combined provider requires at least two sources",
                             child_path(path, "sources"));
                } else {
                    for (const auto& source : *sources) {
                        const auto symbol = reference_symbol(source, "provider",
                                                             provider_names);
                        if (symbol.has_value()) {
                            used_providers.insert(*symbol);
                        }
                    }
                }
            }
        }
    }

    const auto bindings = document.value.find("bindings");
    const auto models = document.value.find("models");
    std::set<std::string> binding_ids;
    if (bindings != document.value.end() && bindings->is_array()) {
        for (std::size_t index = 0; index < bindings->size(); ++index) {
            const auto& binding = (*bindings)[index];
            if (!binding.is_object()) {
                continue;
            }
            const std::string path = index_path("/bindings", index);
            if (const auto id = binding.find("id");
                id != binding.end() && id->is_string() &&
                !binding_ids.insert(id->get<std::string>()).second) {
                sink.add(kSemanticDuplicateCode,
                         "duplicate binding id '" + id->get<std::string>() +
                             "'",
                         child_path(path, "id"));
            }
            if (const auto source = binding.find("source");
                source != binding.end()) {
                const auto symbol =
                    reference_symbol(*source, "provider", provider_names);
                if (symbol.has_value()) {
                    used_providers.insert(*symbol);
                    provider_bindings[*symbol].push_back(index);
                }
            }
            const std::string on_null =
                string_value(binding, "on_null", "skip");
            const std::string on_error =
                string_value(binding, "on_error", "keep-last-good");
            if ((on_null == "fallback" || on_error == "assign-fallback") &&
                !binding.contains("fallback")) {
                sink.add(kSemanticBindingCode,
                         "fallback policy requires a fallback value", path,
                         "add fallback or choose a different policy");
            }
            if (const auto update = binding.find("update");
                update != binding.end() && update->is_object()) {
                const std::string mode = string_value(*update, "mode");
                if (mode == "sample-every-N" && !update->contains("n")) {
                    sink.add(kSemanticBindingCode,
                             "sample-every-N update mode requires n",
                             child_path(path, "update"));
                }
                if (mode == "window" && !update->contains("window")) {
                    sink.add(kSemanticBindingCode,
                             "window update mode requires window",
                             child_path(path, "update"));
                }
            }
            if (string_value(binding, "merge", "replace") == "upsert") {
                const auto target = binding.find("target");
                const auto symbol =
                    target == binding.end()
                        ? std::optional<std::string>{}
                        : reference_symbol(*target, "model", model_names);
                bool keyed = false;
                if (symbol.has_value() && models != document.value.end() &&
                    models->is_object()) {
                    const auto model = models->find(*symbol);
                    keyed = model != models->end() && model->is_object() &&
                            model->contains("key") &&
                            model->at("key").is_string() &&
                            !model->at("key").get<std::string>().empty();
                }
                if (!keyed) {
                    sink.add(kSemanticBindingCode,
                             "upsert binding target requires a model with a "
                             "declared key",
                             child_path(path, "merge"));
                }
            }
        }
    }

    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            const std::string path = child_path("/providers", provider.key());
            if (!contains(used_providers, provider.key())) {
                emit_lint(sink, suppressed, options.strict,
                          "AVL-PROVIDER-UNUSED", path,
                          {{"name", provider.key()}});
                continue;
            }
            bool binding_has_stale = false;
            for (const std::size_t index : provider_bindings[provider.key()]) {
                binding_has_stale = binding_has_stale ||
                                    (*bindings)[index].contains("stale_after");
            }
            if (provider->is_object() && !provider->contains("stale_after") &&
                !binding_has_stale) {
                emit_lint(sink, suppressed, options.strict,
                          "AVL-PROVIDER-NO-STALE-POLICY", path,
                          {{"name", provider.key()}});
            }
        }
    }

    const auto keymaps = document.value.find("keymaps");
    if (keymaps != document.value.end() && keymaps->is_array()) {
        for (std::size_t right = 0; right < keymaps->size(); ++right) {
            if (!(*keymaps)[right].is_object() ||
                !(*keymaps)[right].contains("key") ||
                !(*keymaps)[right].at("key").is_string()) {
                continue;
            }
            for (std::size_t left = 0; left < right; ++left) {
                if (!(*keymaps)[left].is_object() ||
                    string_value((*keymaps)[left], "key") !=
                        (*keymaps)[right].at("key").get<std::string>() ||
                    !overlapping_keymap_scope((*keymaps)[left],
                                              (*keymaps)[right])) {
                    continue;
                }
                emit_lint(
                    sink, suppressed, options.strict, "AVL-HOTKEY-DUPLICATE",
                    child_path(index_path("/keymaps", right), "key"),
                    {{"chord", (*keymaps)[right].at("key").get<std::string>()},
                     {"a", string_value((*keymaps)[left], "command")},
                     {"b", string_value((*keymaps)[right], "command")}});
                break;
            }
        }
    }

    const auto commands = document.value.find("commands");
    if (commands != document.value.end() && commands->is_object()) {
        for (auto command = commands->begin(); command != commands->end();
             ++command) {
            std::set<std::string> visiting;
            if (!command_has_handler(command.key(), *commands, options.catalog,
                                     visiting)) {
                emit_lint(sink, suppressed, options.strict,
                          "AVL-COMMAND-NO-HANDLER",
                          child_path("/commands", command.key()),
                          {{"name", command.key()}});
            }
        }
    }

    const auto views = document.value.find("views");
    if (views != document.value.end() && views->is_object()) {
        for (auto view = views->begin(); view != views->end(); ++view) {
            if (!view->is_object()) {
                continue;
            }
            const std::string path = child_path("/views", view.key());
            if (view->contains("children") && view->contains("slots")) {
                sink.add(kSemanticTreeCode,
                         "view must compose its root by children or slots, not "
                         "both",
                         path);
            }
            bool focusable = view->contains("focus");
            const auto test_roots = [&focusable, &options](const auto& roots) {
                if (roots.is_array()) {
                    for (const auto& root : roots) {
                        focusable = focusable ||
                                    tree_has_focusable(root, options.catalog);
                    }
                } else if (roots.is_object()) {
                    for (const auto& root : roots) {
                        focusable = focusable ||
                                    tree_has_focusable(root, options.catalog);
                    }
                }
            };
            if (view->contains("children")) {
                test_roots(view->at("children"));
            }
            if (view->contains("slots")) {
                test_roots(view->at("slots"));
            }
            if (!focusable) {
                emit_lint(sink, suppressed, options.strict, "AVL-FOCUS-NONE",
                          path, {{"view", view.key()}});
            }
        }
    }

    if (models != document.value.end() && models->is_object()) {
        for_each_widget(
            document.value,
            [&sink, &suppressed, &options, &model_names,
             &models](const nlohmann::json& widget, const std::string& path) {
                if (string_value(widget, "type") != "table" ||
                    !widget.contains("model")) {
                    return;
                }
                const auto symbol =
                    reference_symbol(widget.at("model"), "model", model_names);
                if (!symbol.has_value()) {
                    return;
                }
                const auto model = models->find(*symbol);
                if (model != models->end() && model->is_object() &&
                    !model->contains("key")) {
                    emit_lint(sink, suppressed, options.strict,
                              "AVL-TABLE-NO-KEY", child_path(path, "model"),
                              {{"id", string_value(widget, "id")}});
                }
            });
    }

    for_each_widget(document.value, [&sink](const nlohmann::json& widget,
                                            const std::string& path) {
        if (string_value(widget, "type") != "scroll-view") {
            return;
        }
        const auto children = widget.find("children");
        if (children != widget.end() && children->is_array() &&
            children->size() > 1) {
            sink.add(kSemanticTreeCode, "scroll-view accepts at most one child",
                     child_path(path, "children"));
        }
    });

    lint_inline_secrets(document.value, "", suppressed, options.strict,
                        document.secret_paths, sink);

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

SourceResult
load_semantically_validated_app(const std::filesystem::path& root_path,
                                CompositionOptions composition_options,
                                StructuralValidationOptions structural_options,
                                RegistryValidationOptions registry_options,
                                SemanticValidationOptions semantic_options) {
    SourceResult result = load_resolved_app(
        root_path, std::move(composition_options),
        std::move(structural_options), std::move(registry_options));
    if (!result.document.has_value()) {
        return result;
    }
    SourceResult semantics = validate_app_semantics(
        std::move(*result.document), std::move(semantic_options));
    result.document = std::move(semantics.document);
    result.diagnostics.insert(
        result.diagnostics.end(),
        std::make_move_iterator(semantics.diagnostics.begin()),
        std::make_move_iterator(semantics.diagnostics.end()));
    return result;
}

} // namespace avui::config
