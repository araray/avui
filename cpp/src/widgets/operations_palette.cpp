// Composed operations catalog for CommandPalette — AVUI-AGT-023.
#include <avui/widgets/operations_palette.hpp>

#include <algorithm>
#include <optional>
#include <set>
#include <stdexcept>
#include <utility>

#include <avui/data/manager.hpp>
#include <avui/data/provider.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/choice_surfaces.hpp>

namespace avui::widgets {
namespace {

class CatalogNode final : public tags::TaggableNode {
  public:
    CatalogNode(std::string id, std::string type,
                std::vector<tags::TagAssignment> assignments,
                const Widget* widget = nullptr)
        : id_(std::move(id)),
          type_(std::move(type)),
          assignments_(std::move(assignments)),
          widget_(widget) {}

    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_; }
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return assignments_;
    }
    bool pseudo_state(std::string_view name) const override {
        if (widget_ != nullptr) {
            return widget_->pseudo_state(name);
        }
        return states_.count(std::string(name)) != 0;
    }
    const tags::TaggableNode* parent() const override { return nullptr; }
    std::size_t child_count() const override { return 0; }
    const tags::TaggableNode* child(std::size_t) const override {
        return nullptr;
    }

    void add_state(std::string state) { states_.insert(std::move(state)); }

  private:
    std::string id_;
    std::string type_;
    std::vector<tags::TagAssignment> assignments_;
    const Widget* widget_ = nullptr;
    std::set<std::string> states_;
};

void add_tag(std::vector<tags::TagAssignment>& output, std::string text,
             tags::Provenance provenance) {
    const tags::Tag tag = tags::Tag::parse(text, "operations-palette");
    const auto duplicate =
        std::find_if(output.begin(), output.end(), [&](const auto& item) {
            return item.tag == tag && item.provenance == provenance;
        });
    if (duplicate == output.end()) {
        output.push_back({tag, provenance});
    }
}

void add_search_words(std::vector<tags::TagAssignment>& output,
                      std::string_view value, tags::Provenance provenance) {
    std::string word;
    const auto flush = [&] {
        if (!word.empty() && word.size() <= tags::kMaxSegmentLength) {
            add_tag(output, word, provenance);
        }
        word.clear();
    };
    for (char character : value) {
        const bool allowed = (character >= 'a' && character <= 'z') ||
                             (character >= 'A' && character <= 'Z') ||
                             (character >= '0' && character <= '9') ||
                             character == '-' || character == '_' ||
                             character == '.';
        if (!allowed) {
            flush();
            continue;
        }
        if (word.size() < tags::kMaxSegmentLength) {
            word.push_back(character);
        }
    }
    flush();
}

const char* arg_kind(commands::ArgKind kind) noexcept {
    switch (kind) {
    case commands::ArgKind::String: return "string";
    case commands::ArgKind::Integer: return "integer";
    case commands::ArgKind::Number: return "number";
    case commands::ArgKind::Boolean: return "boolean";
    case commands::ArgKind::Object: return "object";
    case commands::ArgKind::Array: return "array";
    case commands::ArgKind::Any: return "any";
    }
    return "any";
}

nlohmann::json argument_schema(const std::vector<commands::ArgField>& fields) {
    nlohmann::json output = nlohmann::json::array();
    for (const commands::ArgField& field : fields) {
        output.push_back({{"name", field.name},
                          {"kind", arg_kind(field.kind)},
                          {"required", field.required},
                          {"sensitive", field.sensitive}});
    }
    return output;
}

std::string provider_reason(data::ProviderState state) {
    switch (state) {
    case data::ProviderState::FAILED: return "provider failed";
    case data::ProviderState::STOPPED: return "provider stopped";
    case data::ProviderState::STOPPING: return "provider is stopping";
    default: return {};
    }
}

std::string widget_reason(const Widget& widget) {
    if (widget.visibility() != Visibility::VISIBLE) {
        return "widget is not visible";
    }
    if (widget.enablement() == Enablement::DISABLED) {
        return "widget is disabled";
    }
    switch (widget.availability()) {
    case Availability::UNAVAILABLE: return "widget is unavailable";
    case Availability::ERROR: return "widget is in error";
    case Availability::LOADING: return "widget is loading";
    case Availability::AVAILABLE: return {};
    }
    return {};
}

struct Candidate {
    std::string public_id;
    CatalogNode node;
    nlohmann::json record;
};

bool append_if_matching(OperationsPaletteProjection& projection,
                        Candidate candidate,
                        const std::optional<tags::Matcher>& matcher,
                        std::size_t maximum) {
    if (matcher.has_value() && !matcher->matches(candidate.node)) {
        return false;
    }
    if (projection.records.size() >= maximum) {
        projection.truncated = true;
        return false;
    }
    projection.records.push_back(std::move(candidate.record));
    return true;
}

} // namespace

const char* to_string(OperationObjectKind kind) noexcept {
    switch (kind) {
    case OperationObjectKind::Command: return "command";
    case OperationObjectKind::Provider: return "provider";
    case OperationObjectKind::Widget: return "widget";
    }
    return "command";
}

OperationsPaletteCatalog::OperationsPaletteCatalog(
    commands::CommandRegistry& commands, const data::ProviderManager* providers,
    const WidgetTree* widgets, OperationsPaletteOptions options)
    : commands_(commands),
      providers_(providers),
      widgets_(widgets),
      options_(options) {
    if (options_.recent_capacity > kMaxOperationsRecentCapacity) {
        throw std::invalid_argument(
            "operations palette recent capacity exceeds 256");
    }
    if (options_.max_items == 0 ||
        options_.max_items > kMaxOperationsCatalogItems) {
        throw std::invalid_argument(
            "operations palette item bound must be in [1,65536]");
    }
    observer_id_ =
        commands_.add_observer([this](const Event& event) { observe(event); });
}

OperationsPaletteCatalog::~OperationsPaletteCatalog() {
    if (observer_id_ != 0) {
        commands_.remove_observer(observer_id_);
    }
}

void OperationsPaletteCatalog::observe(const Event& event) {
    if (event.type != "command.invoked" || options_.recent_capacity == 0 ||
        !event.payload.is_object()) {
        return;
    }
    const auto member = event.payload.find("command");
    if (member == event.payload.end() || !member->is_string()) {
        return;
    }
    const std::string command = member->get<std::string>();
    recent_commands_.erase(
        std::remove(recent_commands_.begin(), recent_commands_.end(), command),
        recent_commands_.end());
    recent_commands_.insert(recent_commands_.begin(), command);
    if (recent_commands_.size() > options_.recent_capacity) {
        recent_commands_.resize(options_.recent_capacity);
    }
}

OperationsPaletteProjection OperationsPaletteCatalog::project(
    std::string_view query, const commands::CommandContext& context) const {
    OperationsPaletteProjection projection;
    tags::TypeRegistry types;
    types.register_type("Command");
    types.register_type("Provider");
    types.register_type("Widget");
    if (widgets_ != nullptr) {
        for (const Widget* widget : widgets_->preorder()) {
            types.register_type(std::string(widget->type_name()));
        }
    }

    std::optional<tags::Matcher> matcher;
    if (!query.empty()) {
        tags::CompileResult compiled =
            tags::compile_widget_targeting(query, &types);
        projection.diagnostics = std::move(compiled.diagnostics);
        projection.query_valid = compiled.ok();
        if (!compiled.ok()) {
            return projection;
        }
        matcher = std::move(compiled.matcher);
    }

    std::vector<Candidate> command_candidates;
    const auto make_command =
        [&](std::string id, std::string title, std::string description,
            const std::vector<commands::ArgField>& fields,
            nlohmann::json initial_args, tags::Provenance provenance) {
            std::vector<tags::TagAssignment> assignments;
            add_tag(assignments, "operation:command", provenance);
            add_search_words(assignments, id, provenance);
            add_search_words(assignments, title, provenance);
            add_search_words(assignments, description, provenance);
            const commands::EnablementResult enabled =
                commands_.query_enablement(id, context);
            CatalogNode node(id, "Command", assignments);
            if (!enabled.enabled) {
                node.add_state("disabled");
            }
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            nlohmann::json record = {
                {"id", "command:" + id},
                {"kind", "command"},
                {"object_id", id},
                {"name", title.empty() ? id : title},
                {"label",
                 "Command · " + (title.empty() ? id : title) + " [" + id + "]"},
                {"command", id},
                {"command_args", std::move(initial_args)},
                {"argument_schema", argument_schema(fields)},
                {"disabled", !enabled.enabled},
                {"disabled_reason",
                 enabled.enabled ? std::string{} : enabled.reason},
                {"tags", std::move(tags_json)},
                {"provenance", tags::to_string(provenance)},
                {"recent", false},
            };
            command_candidates.push_back(
                Candidate{std::move(id), std::move(node), std::move(record)});
        };

    for (const commands::CommandRegistry::Metadata& metadata :
         commands_.metadata()) {
        make_command(metadata.id, metadata.title, {}, metadata.arg_schema,
                     nlohmann::json::object(), tags::Provenance::Code);
    }
    const std::vector<commands::CommandRegistry::AliasMetadata> aliases =
        commands_.alias_metadata();
    for (const commands::CommandRegistry::AliasMetadata& alias : aliases) {
        std::vector<const commands::CommandRegistry::AliasMetadata*> chain;
        std::set<std::string> visited;
        std::string target_id = alias.id;
        bool cycle = false;
        while (true) {
            if (!visited.insert(target_id).second) {
                cycle = true;
                break;
            }
            const auto found = std::find_if(
                aliases.begin(), aliases.end(), [&](const auto& candidate) {
                    return candidate.id == target_id;
                });
            if (found == aliases.end()) {
                break;
            }
            chain.push_back(&*found);
            target_id = found->target;
        }
        const commands::CommandRegistry::Metadata* target =
            cycle ? nullptr : commands_.lookup(target_id);
        nlohmann::json initial_args = nlohmann::json::object();
        for (auto item = chain.rbegin(); item != chain.rend(); ++item) {
            initial_args.update((*item)->fixed_args);
        }
        static const std::vector<commands::ArgField> empty_fields;
        make_command(alias.id, alias.title, alias.description,
                     target == nullptr ? empty_fields : target->arg_schema,
                     std::move(initial_args), tags::Provenance::Config);
    }
    projection.command_count = command_candidates.size();

    std::set<std::string> emitted_commands;
    if (query.empty()) {
        for (const std::string& recent : recent_commands_) {
            const auto found = std::find_if(command_candidates.begin(),
                                            command_candidates.end(),
                                            [&](const Candidate& item) {
                                                return item.public_id == recent;
                                            });
            if (found == command_candidates.end()) {
                continue;
            }
            Candidate copy = *found;
            copy.record["recent"] = true;
            if (append_if_matching(projection, std::move(copy), matcher,
                                   options_.max_items)) {
                emitted_commands.insert(recent);
            }
        }
    }
    for (Candidate& candidate : command_candidates) {
        if (emitted_commands.count(candidate.public_id) != 0) {
            continue;
        }
        append_if_matching(projection, std::move(candidate), matcher,
                           options_.max_items);
    }

    if (providers_ != nullptr) {
        const std::vector<std::string> ids = providers_->provider_ids();
        projection.provider_count = ids.size();
        for (const std::string& id : ids) {
            const data::Provider* provider = providers_->lookup(id);
            if (provider == nullptr) {
                continue;
            }
            std::vector<tags::TagAssignment> assignments;
            add_tag(assignments, "operation:provider", tags::Provenance::Code);
            add_search_words(assignments, id, tags::Provenance::Code);
            add_tag(assignments,
                    "provider-state:" +
                        std::string(data::json_spelling(provider->state())),
                    tags::Provenance::Code);
            CatalogNode node(id, "Provider", assignments);
            if (provider->state() == data::ProviderState::FAILED) {
                node.add_state("error");
            } else if (provider->state() == data::ProviderState::CREATED ||
                       provider->state() == data::ProviderState::STARTING) {
                node.add_state("loading");
            } else if (provider->state() == data::ProviderState::STOPPED ||
                       provider->state() == data::ProviderState::STOPPING) {
                node.add_state("unavailable");
            }
            const std::string reason = provider_reason(provider->state());
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            Candidate candidate{
                id,
                std::move(node),
                {{"id", "provider:" + id},
                 {"kind", "provider"},
                 {"object_id", id},
                 {"name", id},
                 {"label", "Provider · " + id + " [" +
                               data::json_spelling(provider->state()) + "]"},
                 {"disabled", !reason.empty()},
                 {"disabled_reason", reason},
                 {"tags", std::move(tags_json)},
                 {"provenance", "code"},
                 {"recent", false}}};
            append_if_matching(projection, std::move(candidate), matcher,
                               options_.max_items);
        }
    }

    if (widgets_ != nullptr) {
        const std::vector<Widget*> widgets = widgets_->preorder();
        projection.widget_count = widgets.size();
        for (const Widget* widget : widgets) {
            std::vector<tags::TagAssignment> assignments =
                widget->tag_assignments();
            add_tag(assignments, "operation:widget", tags::Provenance::Code);
            add_search_words(assignments, widget->id(),
                             widget->id_provenance());
            add_search_words(assignments, widget->type_name(),
                             tags::Provenance::Code);
            CatalogNode node(std::string(widget->id()),
                             std::string(widget->type_name()), assignments,
                             widget);
            const std::string reason = widget_reason(*widget);
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            const std::string id(widget->id());
            Candidate candidate{
                id,
                std::move(node),
                {{"id", "widget:" + id},
                 {"kind", "widget"},
                 {"object_id", id},
                 {"name", std::string(widget->type_name())},
                 {"label", "Widget · " + id + " [" +
                               std::string(widget->type_name()) + "]"},
                 {"disabled", !reason.empty()},
                 {"disabled_reason", reason},
                 {"tags", std::move(tags_json)},
                 {"provenance", tags::to_string(widget->id_provenance())},
                 {"recent", false}}};
            append_if_matching(projection, std::move(candidate), matcher,
                               options_.max_items);
        }
    }
    return projection;
}

OperationsPaletteProjection OperationsPaletteCatalog::populate(
    data::KeyedListModel& model, std::string_view query,
    const commands::CommandContext& context) const {
    OperationsPaletteProjection projection = project(query, context);
    model.replace_all(projection.records);
    return projection;
}

OperationsPaletteBinding::OperationsPaletteBinding(
    OperationsPaletteCatalog& catalog, CommandPalette& palette,
    ContextProvider context)
    : catalog_(catalog), palette_(palette), context_(std::move(context)) {
    if (palette_.model_pre_filtered()) {
        throw std::invalid_argument("command palette already has a projector");
    }
    palette_.set_model_pre_filtered(true);
    try {
        palette_.set_model_refresh([this] { refresh(); });
        filter_observer_ = palette_.filter_property().add_observer(
            [this](const std::string&, const std::string&) { refresh(); });
        refresh();
    } catch (...) {
        if (filter_observer_ != 0) {
            palette_.filter_property().remove_observer(filter_observer_);
            filter_observer_ = 0;
        }
        palette_.set_model_refresh({});
        palette_.set_model_pre_filtered(false);
        throw;
    }
}

OperationsPaletteBinding::~OperationsPaletteBinding() {
    if (filter_observer_ != 0) {
        palette_.filter_property().remove_observer(filter_observer_);
    }
    palette_.set_model_pre_filtered(false);
    palette_.set_model_refresh({});
}

const OperationsPaletteProjection& OperationsPaletteBinding::refresh() {
    commands::CommandContext context;
    if (context_) {
        context = context_();
    }
    last_projection_ =
        catalog_.populate(palette_.model(), palette_.filter(), context);
    return last_projection_;
}

} // namespace avui::widgets
