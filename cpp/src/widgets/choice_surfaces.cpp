// Shared Select/Menu/CommandPalette implementation — AVUI-WID-024/036.
#include <avui/widgets/choice_surfaces.hpp>

#include <algorithm>
#include <cctype>
#include <functional>
#include <map>
#include <set>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxFilterBytes = 1024;
constexpr std::size_t kMaxTypeaheadBytes = 128;
constexpr std::size_t kMaxSubmenuItems = 4096;
constexpr std::size_t kMaxMenuDepth = 8;
constexpr std::size_t kPopupWidthSample = 1000;
constexpr std::int32_t kMaxPopupRows = 12;
constexpr std::int64_t kTypeaheadResetMs = 1000;

bool usable_key(const nlohmann::json& value) {
    return value.is_string() || value.is_boolean() || value.is_number();
}

std::string canonical_key(const nlohmann::json& value) {
    return value.dump();
}

std::string key_text(const nlohmann::json& value) {
    return value.is_string() ? value.get<std::string>() : value.dump();
}

std::string safe_line(std::string_view value, std::size_t max_bytes) {
    std::string out = text::sanitize(value);
    std::replace(out.begin(), out.end(), '\n', ' ');
    if (out.size() <= max_bytes) {
        return out;
    }
    std::size_t end = 0;
    for (const auto& cluster : text::grapheme_clusters(out)) {
        const std::size_t next = cluster.byte_offset + cluster.byte_length;
        if (next > max_bytes) {
            break;
        }
        end = next;
    }
    out.resize(end);
    return out;
}

std::string ascii_fold(std::string_view value) {
    std::string out(value);
    for (char& c : out) {
        const auto byte = static_cast<unsigned char>(c);
        if (byte < 0x80) {
            c = static_cast<char>(std::tolower(byte));
        }
    }
    return out;
}

bool contains_key(const std::vector<nlohmann::json>& values,
                  const nlohmann::json& key) {
    return std::find(values.begin(), values.end(), key) != values.end();
}

bool accepted(const commands::CommandResult& result) {
    return result.status == commands::CommandStatus::Completed ||
           result.status == commands::CommandStatus::Pending;
}

std::string command_failure(const commands::CommandResult& result) {
    if (!result.error.empty()) {
        return result.error;
    }
    switch (result.status) {
    case commands::CommandStatus::Disabled: return "command is disabled";
    case commands::CommandStatus::Unknown: return "command is unknown";
    case commands::CommandStatus::Cancelled: return "command was cancelled";
    case commands::CommandStatus::Failed: return "command failed";
    case commands::CommandStatus::Completed:
    case commands::CommandStatus::Pending: return {};
    }
    return "command failed";
}

WidgetConfig popup_config(std::string id, std::string type,
                          std::string role, bool focusable) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = std::move(type);
    config.style_role = std::move(role);
    config.focusable = focusable;
    return config;
}

} // namespace

class ChoicePopupPanel final : public Widget {
  public:
    ChoicePopupPanel(std::string id, ChoiceSurface& owner)
        : Widget(popup_config(std::move(id), "ChoicePopupPanel",
                              "choice-popup", true)),
          owner_(owner) {}

    ~ChoicePopupPanel() override {
        alive_.reset();
        detach();
    }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_paint(Painter& painter) const override {
        owner_.paint_popup(painter, content_rect());
    }

    void on_mount() override {
        router_ = tree() != nullptr ? tree()->router() : nullptr;
        if (router_ == nullptr) {
            return;
        }
        std::weak_ptr<int> guard = alive_;
        handlers_.push_back(router_->add_handler(
            *this, "input.key.pressed",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const std::string key =
                    context.event().payload.value("key", "");
                const bool repeat =
                    context.event().payload.value("repeat", false);
                bool handled = true;
                if (key == "Up") {
                    owner_.move_cursor(-1);
                } else if (key == "Down") {
                    owner_.move_cursor(1);
                } else if (key == "Home") {
                    owner_.move_cursor_edge(false);
                } else if (key == "End") {
                    owner_.move_cursor_edge(true);
                } else if (key == "Right" &&
                           owner_.kind() == ChoiceSurfaceKind::Menu) {
                    owner_.open_submenu();
                } else if (key == "Left" &&
                           owner_.kind() == ChoiceSurfaceKind::Menu) {
                    owner_.close_submenu();
                } else if (key == "Enter") {
                    if (!repeat) {
                        owner_.invoker_trace_id_ = context.event().trace_id;
                        owner_.choose_cursor();
                    }
                } else if (key == "Escape") {
                    if (owner_.kind() != ChoiceSurfaceKind::Menu ||
                        !owner_.close_submenu()) {
                        owner_.dismiss_popup();
                    }
                } else if (key == "Backspace" &&
                           owner_.kind() != ChoiceSurfaceKind::Menu) {
                    owner_.erase_filter_cluster();
                } else {
                    handled = false;
                }
                if (handled) {
                    context.mark_handled();
                }
            }));
        handlers_.push_back(router_->add_handler(
            *this, "input.text", [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const std::string value =
                    context.event().payload.value("text", "");
                const bool changed = owner_.kind() == ChoiceSurfaceKind::Menu
                                         ? owner_.menu_typeahead(value)
                                         : (owner_.append_filter(value),
                                            !value.empty());
                if (changed) {
                    context.mark_handled();
                }
            }));
        handlers_.push_back(router_->add_handler(
            *this, "input.mouse.moved",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const Point point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)};
                if (owner_.popup_pointer(point, false, true)) {
                    context.mark_handled();
                }
            }));
        handlers_.push_back(router_->add_handler(
            *this, "input.mouse.pressed",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const Point point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)};
                owner_.invoker_trace_id_ = context.event().trace_id;
                if (owner_.popup_pointer(point, true, false)) {
                    context.mark_handled();
                }
            }));
    }

    void on_unmount() override { detach(); }

  private:
    void detach() {
        if (router_ != nullptr) {
            for (const std::uint64_t id : handlers_) {
                router_->remove_handler(id);
            }
        }
        handlers_.clear();
        router_ = nullptr;
    }

    ChoiceSurface& owner_;
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class ChoicePopupLayer final : public Widget {
  public:
    ChoicePopupLayer(std::string id, ChoiceSurface& owner)
        : Widget(popup_config(std::move(id), "ChoicePopupLayer",
                              "choice-overlay", false)),
          owner_(owner) {
        auto panel = std::make_unique<ChoicePopupPanel>(
            std::string(this->id()) + "/panel", owner);
        panel_ = panel.get();
        add_child(std::move(panel));
    }

    ChoicePopupPanel& panel() const { return *panel_; }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_arrange(layout::LayoutContext& context, Rect content) override {
        owner_.arrange_popup_panel(*panel_, context, content);
    }

  private:
    ChoiceSurface& owner_;
    ChoicePopupPanel* panel_ = nullptr;
};

WidgetConfig ChoiceSurface::choice_config(WidgetConfig config,
                                          ChoiceSurfaceKind kind) {
    const char* type = kind == ChoiceSurfaceKind::Select
                           ? "Select"
                       : kind == ChoiceSurfaceKind::Menu ? "Menu"
                                                         : "CommandPalette";
    const char* role = kind == ChoiceSurfaceKind::Select
                           ? "combobox"
                       : kind == ChoiceSurfaceKind::Menu ? "menu"
                                                         : "dialog";
    if (config.type_name == "Widget") {
        config.type_name = type;
    }
    if (config.style_role.empty()) {
        config.style_role = role;
    }
    if (config.activation_command.empty()) {
        config.activation_command = open_command(kind);
    }
    config.focusable = true;
    return config;
}

const char* ChoiceSurface::kind_name(ChoiceSurfaceKind kind) noexcept {
    switch (kind) {
    case ChoiceSurfaceKind::Select: return "select";
    case ChoiceSurfaceKind::Menu: return "menu";
    case ChoiceSurfaceKind::CommandPalette: return "palette";
    }
    return "select";
}

const char* ChoiceSurface::event_name(ChoiceSurfaceKind kind) noexcept {
    switch (kind) {
    case ChoiceSurfaceKind::Select: return "select.chosen";
    case ChoiceSurfaceKind::Menu: return "menu.invoked";
    case ChoiceSurfaceKind::CommandPalette: return "palette.invoked";
    }
    return "select.chosen";
}

const char* ChoiceSurface::open_command(ChoiceSurfaceKind kind) noexcept {
    switch (kind) {
    case ChoiceSurfaceKind::Select: return "select.open";
    case ChoiceSurfaceKind::Menu: return "menu.invoke";
    case ChoiceSurfaceKind::CommandPalette: return "palette.open";
    }
    return "select.open";
}

ChoiceSurface::ChoiceSurface(WidgetConfig config,
                             std::shared_ptr<data::KeyedListModel> model,
                             ChoiceSurfaceKind kind)
    : ChoiceSurface(std::move(config), *model, kind) {
    owned_model_ = std::move(model);
}

ChoiceSurface::ChoiceSurface(WidgetConfig config, data::KeyedListModel& model,
                             ChoiceSurfaceKind kind)
    : DataWidget(choice_config(std::move(config), kind)), model_(model),
      kind_(kind),
      placeholder_(&properties(), "placeholder", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Paint;
          declaration.normalize = [](const std::string& value) {
              return safe_line(value, 64 * 1024);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      filter_(&properties(), "filter", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              return safe_line(value, kMaxFilterBytes);
          };
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("cursor", {"none", "item"}, "none");
    declare_interaction_dimension("open", {"closed", "open"}, "closed");
    filter_.add_observer([this](const std::string&, const std::string&) {
        const std::optional<nlohmann::json> previous = cursor_key_;
        rebuild_projection();
        reconcile_cursor(previous);
        keep_cursor_visible();
    });
    model_subscription_ = model_.subscribe(
        [this](data::Model& changed) { note_model_change(changed); });
    rebuild_items(false);
}

ChoiceSurface::~ChoiceSurface() {
    alive_.reset();
    if (model_subscription_ != 0) {
        model_.unsubscribe(model_subscription_);
    }
    detach_runtime_services();
}

Select::Select(WidgetConfig config)
    : ChoiceSurface(
          config,
          std::make_shared<data::KeyedListModel>(
              (config.id.empty() ? "select" : config.id) + ".model", "id"),
          ChoiceSurfaceKind::Select) {}

Select::Select(WidgetConfig config, data::KeyedListModel& model)
    : ChoiceSurface(std::move(config), model, ChoiceSurfaceKind::Select) {}

Menu::Menu(WidgetConfig config)
    : ChoiceSurface(
          config,
          std::make_shared<data::KeyedListModel>(
              (config.id.empty() ? "menu" : config.id) + ".model", "id"),
          ChoiceSurfaceKind::Menu) {}

Menu::Menu(WidgetConfig config, data::KeyedListModel& model)
    : ChoiceSurface(std::move(config), model, ChoiceSurfaceKind::Menu) {}

CommandPalette::CommandPalette(WidgetConfig config)
    : ChoiceSurface(
          config,
          std::make_shared<data::KeyedListModel>(
              (config.id.empty() ? "command-palette" : config.id) + ".model",
              "id"),
          ChoiceSurfaceKind::CommandPalette) {}

CommandPalette::CommandPalette(WidgetConfig config,
                               data::KeyedListModel& model)
    : ChoiceSurface(std::move(config), model,
                    ChoiceSurfaceKind::CommandPalette) {}

bool ChoiceSurface::build_items(std::vector<Item>& output,
                                std::string& error) const {
    output.clear();
    std::map<std::string, Item> all;
    std::vector<std::string> roots;

    const auto parse = [&](const nlohmann::json& record, Item& item,
                           std::string_view where) -> bool {
        if (!record.is_object() || !record.contains(model_.declared_key()) ||
            !usable_key(record.at(model_.declared_key()))) {
            error = std::string(where) + " lacks usable key field '" +
                    model_.declared_key() + "'";
            return false;
        }
        item.key = record.at(model_.declared_key());
        if (record.contains("label") && !record.at("label").is_string()) {
            error = std::string(where) + " label must be a string";
            return false;
        }
        item.label = safe_line(record.value("label", key_text(item.key)),
                               64 * 1024);
        if (record.contains("command") &&
            !record.at("command").is_string()) {
            error = std::string(where) + " command must be a string";
            return false;
        }
        item.command = record.value("command", "");
        if (!item.command.empty() &&
            !commands::valid_command_alias_id(item.command)) {
            error = std::string(where) + " command has an invalid ID";
            return false;
        }
        if (record.contains("command_args")) {
            if (!record.at("command_args").is_object()) {
                error = std::string(where) + " command_args must be an object";
                return false;
            }
            item.command_args = record.at("command_args");
        }
        if (record.contains("disabled") &&
            !record.at("disabled").is_boolean()) {
            error = std::string(where) + " disabled must be a boolean";
            return false;
        }
        item.explicit_disabled = record.value("disabled", false);
        if (record.contains("disabled_reason") &&
            !record.at("disabled_reason").is_string()) {
            error = std::string(where) +
                    " disabled_reason must be a string";
            return false;
        }
        item.disabled_reason = safe_line(
            record.value("disabled_reason", ""), 1024);
        item.separator = kind_ == ChoiceSurfaceKind::Menu &&
                         contains_key(separator_keys_, item.key);
        return true;
    };

    for (std::size_t index = 0; index < model_.size(); ++index) {
        Item item;
        if (!parse(model_.at(index), item,
                   "item " + std::to_string(index))) {
            return false;
        }
        const std::string key = canonical_key(item.key);
        if (!all.emplace(key, item).second) {
            error = "duplicate menu/list key " + key_text(item.key);
            return false;
        }
        roots.push_back(key);
    }

    if (kind_ != ChoiceSurfaceKind::Menu && !submenu_defs_.empty()) {
        error = "submenus are supported only by menu";
        return false;
    }

    std::map<std::string, std::vector<std::string>> definitions;
    std::size_t submenu_count = 0;
    if (!submenu_defs_.is_array()) {
        error = "submenus must be an array";
        return false;
    }
    for (std::size_t index = 0; index < submenu_defs_.size(); ++index) {
        const nlohmann::json& definition = submenu_defs_[index];
        if (!definition.is_object() || definition.size() != 2 ||
            !definition.contains("parent") ||
            !usable_key(definition.at("parent")) ||
            !definition.contains("items") ||
            !definition.at("items").is_array()) {
            error = "submenu " + std::to_string(index) +
                    " must contain only scalar parent and array items";
            return false;
        }
        const std::string parent = canonical_key(definition.at("parent"));
        if (definitions.count(parent) != 0) {
            error = "duplicate submenu definition for parent " +
                    key_text(definition.at("parent"));
            return false;
        }
        std::vector<std::string> children;
        for (std::size_t child = 0; child < definition.at("items").size();
             ++child) {
            if (++submenu_count > kMaxSubmenuItems) {
                error = "submenu item count exceeds 4096";
                return false;
            }
            Item item;
            if (!parse(definition.at("items")[child], item,
                       "submenu " + std::to_string(index) + " item " +
                           std::to_string(child))) {
                return false;
            }
            const std::string key = canonical_key(item.key);
            if (!all.emplace(key, item).second) {
                error = "duplicate key across menu structure: " +
                        key_text(item.key);
                return false;
            }
            children.push_back(key);
        }
        definitions.emplace(parent, std::move(children));
    }

    std::set<std::string> reached;
    std::set<std::string> visiting;
    std::function<bool(Item&, std::size_t)> expand =
        [&](Item& item, std::size_t depth) {
            const std::string key = canonical_key(item.key);
            reached.insert(key);
            const auto definition = definitions.find(key);
            if (definition == definitions.end()) {
                return true;
            }
            if (depth + 1 >= kMaxMenuDepth) {
                error = "submenu depth exceeds 8 at " + key_text(item.key);
                return false;
            }
            if (!visiting.insert(key).second) {
                error = "submenu cycle at " + key_text(item.key);
                return false;
            }
            for (const std::string& child_key : definition->second) {
                const auto found = all.find(child_key);
                if (found == all.end()) {
                    error = "submenu references missing item " + child_key;
                    return false;
                }
                Item child = found->second;
                if (!expand(child, depth + 1)) {
                    return false;
                }
                item.children.push_back(std::move(child));
            }
            visiting.erase(key);
            return true;
        };

    output.reserve(roots.size());
    for (const std::string& key : roots) {
        Item root = all.at(key);
        if (!expand(root, 0)) {
            return false;
        }
        output.push_back(std::move(root));
    }
    for (const auto& [parent, children] : definitions) {
        (void)children;
        if (reached.count(parent) == 0) {
            error = "submenu parent is not reachable from the keyed root: " +
                    parent;
            return false;
        }
    }
    return true;
}

void ChoiceSurface::rebuild_items(bool diagnose_failure) {
    const std::optional<nlohmann::json> previous = cursor_key_;
    std::vector<Item> next;
    std::string error;
    if (!build_items(next, error)) {
        structure_error_ = error;
        next.clear();
        if (diagnose_failure) {
            diagnose(std::string(kind_name(kind_)) + " '" +
                     std::string(id()) + "': " + error);
        }
    } else {
        structure_error_.clear();
    }
    items_ = std::move(next);

    // Preserve only the still-valid open path, by stable key.
    std::vector<nlohmann::json> valid_path;
    const std::vector<Item>* level = &items_;
    for (const nlohmann::json& key : open_path_) {
        const auto found = std::find_if(level->begin(), level->end(),
                                        [&key](const Item& item) {
                                            return item.key == key &&
                                                   !item.children.empty();
                                        });
        if (found == level->end()) {
            break;
        }
        valid_path.push_back(key);
        level = &found->children;
    }
    open_path_ = std::move(valid_path);
    scroll_rows_.resize(open_path_.size() + 1, 0);
    rebuild_projection();
    reconcile_cursor(previous);
    keep_cursor_visible();

    if (model_.size() == 0) {
        set_presentation_state(PresentationState::Empty);
    } else if (presentation_state() == PresentationState::Empty) {
        set_presentation_state(PresentationState::Normal);
    }
    mark_invalidated(InvalidationClass::Measure);
}

void ChoiceSurface::rebuild_projection() {
    root_projection_.clear();
    const std::string query = ascii_fold(filter_.get());
    for (std::size_t index = 0; index < items_.size(); ++index) {
        if (kind_ == ChoiceSurfaceKind::Menu || query.empty() ||
            ascii_fold(items_[index].label).find(query) != std::string::npos) {
            root_projection_.push_back(index);
        }
    }
}

const std::vector<ChoiceSurface::Item>*
ChoiceSurface::items_at_depth(std::size_t depth) const {
    const std::vector<Item>* level = &items_;
    if (depth == 0) {
        return level;
    }
    for (std::size_t at = 0; at < depth; ++at) {
        if (at >= open_path_.size()) {
            return nullptr;
        }
        const nlohmann::json& key = open_path_[at];
        const auto found = std::find_if(
            level->begin(), level->end(), [&key](const Item& item) {
                return item.key == key;
            });
        if (found == level->end()) {
            return nullptr;
        }
        level = &found->children;
    }
    return level;
}

std::vector<std::size_t>
ChoiceSurface::indices_at_depth(std::size_t depth) const {
    if (depth == 0) {
        return root_projection_;
    }
    const std::vector<Item>* level = items_at_depth(depth);
    std::vector<std::size_t> result;
    if (level == nullptr) {
        return result;
    }
    result.resize(level->size());
    for (std::size_t index = 0; index < result.size(); ++index) {
        result[index] = index;
    }
    return result;
}

const ChoiceSurface::Item*
ChoiceSurface::item_at(std::size_t depth, std::size_t projected_row) const {
    const std::vector<Item>* level = items_at_depth(depth);
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    if (level == nullptr || projected_row >= indices.size()) {
        return nullptr;
    }
    return &level->at(indices[projected_row]);
}

const ChoiceSurface::Item* ChoiceSurface::current_item() const {
    if (!cursor_key_.has_value()) {
        return nullptr;
    }
    const std::size_t depth = open_path_.size();
    const std::vector<Item>* level = items_at_depth(depth);
    if (level == nullptr) {
        return nullptr;
    }
    const auto found = std::find_if(level->begin(), level->end(),
                                    [this](const Item& item) {
                                        return item.key == *cursor_key_;
                                    });
    return found == level->end() ? nullptr : &*found;
}

std::optional<std::size_t> ChoiceSurface::current_projected_row() const {
    if (!cursor_key_.has_value()) {
        return std::nullopt;
    }
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (level == nullptr) {
        return std::nullopt;
    }
    for (std::size_t row = 0; row < indices.size(); ++row) {
        if (level->at(indices[row]).key == *cursor_key_) {
            return row;
        }
    }
    return std::nullopt;
}

bool ChoiceSurface::command_enabled(const Item& item) const {
    if (item.command.empty()) {
        return true;
    }
    if (commands_ == nullptr) {
        return false;
    }
    commands::CommandContext context;
    context.target = this;
    context.view_id = invoker_view_id_;
    context.scope_id = invoker_scope_id_;
    context.trace_id = invoker_trace_id_;
    return commands_->is_enabled(item.command, context);
}

bool ChoiceSurface::selectable(const Item& item, std::string* reason) const {
    if (item.separator) {
        if (reason != nullptr) {
            *reason = "separator";
        }
        return false;
    }
    if (item.explicit_disabled) {
        if (reason != nullptr) {
            *reason = item.disabled_reason.empty() ? "disabled"
                                                   : item.disabled_reason;
        }
        return false;
    }
    if (!command_enabled(item)) {
        if (reason != nullptr) {
            *reason = item.disabled_reason.empty()
                          ? (commands_ == nullptr ? "command registry unavailable"
                                                  : "command unavailable")
                          : item.disabled_reason;
        }
        return false;
    }
    if (reason != nullptr) {
        reason->clear();
    }
    return true;
}

void ChoiceSurface::reconcile_cursor(
    const std::optional<nlohmann::json>& previous) {
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (previous.has_value() && level != nullptr) {
        for (const std::size_t index : indices) {
            if (level->at(index).key == *previous &&
                selectable(level->at(index))) {
                cursor_key_ = previous;
                set_interaction("cursor", "item");
                return;
            }
        }
    }
    reset_to_first_selectable();
}

void ChoiceSurface::reset_to_first_selectable() {
    cursor_key_.reset();
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (level != nullptr) {
        for (const std::size_t index : indices) {
            if (selectable(level->at(index))) {
                cursor_key_ = level->at(index).key;
                break;
            }
        }
    }
    set_interaction("cursor", cursor_key_.has_value() ? "item" : "none");
}

void ChoiceSurface::keep_cursor_visible() {
    const std::size_t depth = open_path_.size();
    if (scroll_rows_.size() <= depth) {
        scroll_rows_.resize(depth + 1, 0);
    }
    const auto row = current_projected_row();
    if (!row.has_value()) {
        scroll_rows_[depth] = 0;
        return;
    }
    if (*row < scroll_rows_[depth]) {
        scroll_rows_[depth] = *row;
    } else if (*row >= scroll_rows_[depth] + kMaxPopupRows) {
        scroll_rows_[depth] = *row - kMaxPopupRows + 1;
    }
}

bool ChoiceSurface::move_cursor(std::int64_t delta) {
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (level == nullptr || indices.empty()) {
        return false;
    }
    std::int64_t current = -1;
    if (cursor_key_.has_value()) {
        for (std::size_t row = 0; row < indices.size(); ++row) {
            if (level->at(indices[row]).key == *cursor_key_) {
                current = static_cast<std::int64_t>(row);
                break;
            }
        }
    }
    const std::int64_t step = delta < 0 ? -1 : 1;
    std::int64_t candidate = current;
    if (candidate < 0) {
        candidate = step > 0 ? -1 : static_cast<std::int64_t>(indices.size());
    }
    for (std::size_t attempts = 0; attempts < indices.size(); ++attempts) {
        candidate += step;
        if (candidate < 0) {
            candidate = static_cast<std::int64_t>(indices.size()) - 1;
        } else if (candidate >= static_cast<std::int64_t>(indices.size())) {
            candidate = 0;
        }
        const Item& item = level->at(indices[static_cast<std::size_t>(candidate)]);
        if (selectable(item)) {
            cursor_key_ = item.key;
            set_interaction("cursor", "item");
            keep_cursor_visible();
            mark_invalidated(InvalidationClass::Paint);
            return true;
        }
    }
    return false;
}

bool ChoiceSurface::move_cursor_edge(bool end) {
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (level == nullptr) {
        return false;
    }
    for (std::size_t offset = 0; offset < indices.size(); ++offset) {
        const std::size_t row = end ? indices.size() - 1 - offset : offset;
        const Item& item = level->at(indices[row]);
        if (selectable(item)) {
            cursor_key_ = item.key;
            set_interaction("cursor", "item");
            keep_cursor_visible();
            mark_invalidated(InvalidationClass::Paint);
            return true;
        }
    }
    return false;
}

bool ChoiceSurface::set_cursor_at(std::size_t depth,
                                  std::size_t projected_row,
                                  bool pointer_hover) {
    const Item* pointed = item_at(depth, projected_row);
    if (pointed == nullptr || pointed->separator) {
        return false;
    }
    const nlohmann::json key = pointed->key;
    if (depth < open_path_.size()) {
        open_path_.resize(depth);
        scroll_rows_.resize(depth + 1);
    }
    cursor_key_ = key;
    set_interaction("cursor", "item");
    keep_cursor_visible();
    if (pointer_hover && kind_ == ChoiceSurfaceKind::Menu) {
        const Item* selected = current_item();
        if (selected != nullptr && !selected->children.empty() &&
            selectable(*selected)) {
            open_submenu();
        }
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool ChoiceSurface::open_submenu() {
    if (kind_ != ChoiceSurfaceKind::Menu) {
        return false;
    }
    const Item* item = current_item();
    if (item == nullptr || item->children.empty() || !selectable(*item)) {
        return false;
    }
    const nlohmann::json parent = item->key;
    if (open_path_.size() >= kMaxMenuDepth - 1) {
        return false;
    }
    open_path_.push_back(parent);
    scroll_rows_.resize(open_path_.size() + 1, 0);
    reset_to_first_selectable();
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Arrange);
    return true;
}

bool ChoiceSurface::close_submenu() {
    if (kind_ != ChoiceSurfaceKind::Menu || open_path_.empty()) {
        return false;
    }
    const nlohmann::json parent = open_path_.back();
    open_path_.pop_back();
    scroll_rows_.resize(open_path_.size() + 1);
    cursor_key_ = parent;
    set_interaction("cursor", "item");
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Arrange);
    return true;
}

bool ChoiceSurface::choose(const Item& item) {
    std::string reason;
    if (!selectable(item, &reason)) {
        diagnose(std::string(kind_name(kind_)) + " '" + std::string(id()) +
                 "' did not invoke disabled item '" + item.label + "': " +
                 reason);
        return false;
    }
    commands::CommandResult result = commands::CommandResult::completed();
    if (!item.command.empty()) {
        if (commands_ == nullptr) {
            return false;
        }
        commands::CommandContext context;
        context.target = this;
        context.view_id = invoker_view_id_;
        context.scope_id = invoker_scope_id_;
        context.trace_id = invoker_trace_id_;
        result = commands_->invoke(item.command, item.command_args,
                                   std::move(context));
        if (!accepted(result)) {
            diagnose(std::string(kind_name(kind_)) + " '" +
                     std::string(id()) + "' kept its popup open: " +
                     command_failure(result));
            return false;
        }
    }

    const nlohmann::json previous = selected_key_.has_value()
                                        ? *selected_key_
                                        : nlohmann::json(nullptr);
    if (kind_ == ChoiceSurfaceKind::Select) {
        selected_key_ = item.key;
    }
    emit_event(event_name(kind_),
               {{"key", item.key},
                {"command", item.command.empty()
                                ? nlohmann::json(nullptr)
                                : nlohmann::json(item.command)},
                {"previous", previous},
                {"correlation", result.correlation_id}});
    dismiss_popup();
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool ChoiceSurface::choose_cursor() {
    const Item* item = current_item();
    if (item == nullptr) {
        return false;
    }
    if (kind_ == ChoiceSurfaceKind::Menu && !item->children.empty()) {
        return open_submenu();
    }
    return choose(*item);
}

std::string ChoiceSurface::popup_root_id() const {
    return std::string(id()) + "/__choice_popup";
}

bool ChoiceSurface::open_popup() {
    if (popup_open_ || opening_pending_) {
        return false;
    }
    if (mounted_tree_ == nullptr || focus_ == nullptr) {
        diagnose(std::string(kind_name(kind_)) + " '" + std::string(id()) +
                 "' cannot open without mounted overlay/focus services");
        return false;
    }
    if (const focus::ScopeConfig* active = focus_->active_scope()) {
        invoker_scope_id_ = active->id;
    }
    if (router_ != nullptr && router_->dispatch_depth() != 0) {
        opening_pending_ = true;
        std::weak_ptr<int> guard = alive_;
        const bool queued = mounted_tree_->defer_internal(
            [this, guard] {
                if (!guard.expired()) {
                    opening_pending_ = false;
                    open_popup();
                }
            },
            popup_root_id() + ":open");
        if (!queued) {
            opening_pending_ = false;
        }
        return queued;
    }
    // A close deferred during dispatch can be rejected when the bounded
    // internal lane is saturated.  That overlay is hidden immediately, so it
    // cannot receive input; remove it here before a later reopen attempts to
    // mount the same stable popup ID.
    if (mounted_tree_->find(popup_root_id()) != nullptr &&
        !mounted_tree_->unmount(popup_root_id())) {
        diagnose(std::string(kind_name(kind_)) + " '" + std::string(id()) +
                 "' could not recover its stale popup overlay");
        return false;
    }
    open_path_.clear();
    scroll_rows_.assign(1, 0);
    reconcile_cursor(cursor_key_);
    keep_cursor_visible();

    auto layer =
        std::make_unique<ChoicePopupLayer>(popup_root_id(), *this);
    ChoicePopupPanel* panel = &layer->panel();
    try {
        mounted_tree_->mount_owned_overlay_root(*this, std::move(layer));
    } catch (const std::exception& error) {
        diagnose(std::string(kind_name(kind_)) + " '" + std::string(id()) +
                 "' could not mount its popup: " + error.what());
        return false;
    }

    popup_open_ = true;
    set_interaction("open", "open");
    focus::ScopeConfig scope;
    scope.id = popup_root_id();
    scope.root = panel;
    scope.default_target = panel;
    scope.modal = true;
    scope.outside_press = focus::OutsidePressPolicy::Dismiss;
    std::weak_ptr<int> guard = alive_;
    focus_->push_scope(std::move(scope), "choice-popup-opened");
    const focus::ScopeConfig* active = focus_->active_scope();
    if (active == nullptr || active->id != popup_root_id()) {
        remove_popup_visual();
        popup_open_ = false;
        set_interaction("open", "closed");
        return false;
    }
    focus_->set_outside_dismiss_handler(
        popup_root_id(), [this, guard] {
            if (!guard.expired()) {
                outside_dismissed();
            }
        });
    mark_invalidated(InvalidationClass::Full);
    return true;
}

void ChoiceSurface::remove_popup_visual() {
    if (mounted_tree_ == nullptr ||
        mounted_tree_->find(popup_root_id()) == nullptr) {
        return;
    }
    if (router_ != nullptr && router_->dispatch_depth() != 0) {
        if (Widget* layer = mounted_tree_->find(popup_root_id())) {
            layer->set_visibility(Visibility::HIDDEN);
        }
        WidgetTree* owner_tree = mounted_tree_;
        const std::string root_id = popup_root_id();
        const bool queued = mounted_tree_->defer_internal(
            [owner_tree, root_id] {
                if (owner_tree->find(root_id) != nullptr) {
                    (void)owner_tree->unmount(root_id);
                }
            },
            root_id + ":close");
        if (!queued) {
            diagnose(std::string(kind_name(kind_)) + " '" +
                     std::string(id()) +
                     "' hid its popup but could not queue overlay removal; "
                     "the next open or owner unmount will recover it");
        }
    } else {
        (void)mounted_tree_->unmount(popup_root_id());
    }
}

bool ChoiceSurface::dismiss_popup() {
    if (!popup_open_) {
        return false;
    }
    if (focus_ != nullptr) {
        const focus::ScopeConfig* active = focus_->active_scope();
        if (active != nullptr && active->id == popup_root_id()) {
            focus_->pop_scope("choice-popup-dismissed");
        }
    }
    remove_popup_visual();
    popup_open_ = false;
    open_path_.clear();
    scroll_rows_.assign(1, 0);
    set_interaction("open", "closed");
    mark_invalidated(InvalidationClass::Full);
    return true;
}

void ChoiceSurface::outside_dismissed() {
    if (!popup_open_) {
        return;
    }
    remove_popup_visual();
    popup_open_ = false;
    open_path_.clear();
    scroll_rows_.assign(1, 0);
    set_interaction("open", "closed");
    mark_invalidated(InvalidationClass::Full);
}

void ChoiceSurface::append_filter(std::string value) {
    if (kind_ == ChoiceSurfaceKind::Menu || value.empty()) {
        return;
    }
    set_filter(filter_.get() + safe_line(value, kMaxFilterBytes));
}

void ChoiceSurface::erase_filter_cluster() {
    std::string value = filter_.get();
    const auto clusters = text::grapheme_clusters(value);
    if (!clusters.empty()) {
        value.resize(clusters.back().byte_offset);
        set_filter(std::move(value));
    }
}

bool ChoiceSurface::menu_typeahead(std::string value) {
    if (kind_ != ChoiceSurfaceKind::Menu || value.empty()) {
        return false;
    }
    typeahead_ += safe_line(value, kMaxTypeaheadBytes);
    if (typeahead_.size() > kMaxTypeaheadBytes) {
        typeahead_.erase(0, typeahead_.size() - kMaxTypeaheadBytes);
    }
    const std::string query = ascii_fold(typeahead_);
    const std::size_t depth = open_path_.size();
    const std::vector<std::size_t> indices = indices_at_depth(depth);
    const std::vector<Item>* level = items_at_depth(depth);
    if (level != nullptr) {
        for (std::size_t row = 0; row < indices.size(); ++row) {
            const Item& item = level->at(indices[row]);
            if (selectable(item) &&
                ascii_fold(item.label).find(query) == 0) {
                cursor_key_ = item.key;
                set_interaction("cursor", "item");
                keep_cursor_visible();
                mark_invalidated(InvalidationClass::Paint);
                break;
            }
        }
    }
    if (scheduler_ != nullptr) {
        if (typeahead_timer_.has_value()) {
            scheduler_->cancel(*typeahead_timer_);
        }
        std::weak_ptr<int> guard = alive_;
        typeahead_timer_ = scheduler_->call_later(
            kTypeaheadResetMs, [this, guard] {
                if (!guard.expired()) {
                    reset_typeahead();
                }
            });
    }
    return true;
}

void ChoiceSurface::reset_typeahead() {
    typeahead_.clear();
    typeahead_timer_.reset();
}

bool ChoiceSurface::set_menu_separators(
    std::vector<nlohmann::json> keys, std::string* error) {
    if (kind_ != ChoiceSurfaceKind::Menu) {
        if (error != nullptr) {
            *error = "separators are supported only by menu";
        }
        return false;
    }
    std::set<std::string> unique;
    for (const nlohmann::json& key : keys) {
        if (!usable_key(key) || !unique.insert(canonical_key(key)).second) {
            if (error != nullptr) {
                *error = "separator keys must be unique scalar values";
            }
            return false;
        }
    }
    const auto previous = separator_keys_;
    separator_keys_ = std::move(keys);
    std::vector<Item> validated;
    std::string detail;
    if (!build_items(validated, detail)) {
        separator_keys_ = previous;
        if (error != nullptr) {
            *error = detail;
        }
        return false;
    }
    rebuild_items();
    return true;
}

bool ChoiceSurface::set_menu_submenus(nlohmann::json definitions,
                                      std::string* error) {
    if (kind_ != ChoiceSurfaceKind::Menu) {
        if (error != nullptr) {
            *error = "submenus are supported only by menu";
        }
        return false;
    }
    const nlohmann::json previous = submenu_defs_;
    submenu_defs_ = std::move(definitions);
    std::vector<Item> validated;
    std::string detail;
    if (!build_items(validated, detail)) {
        submenu_defs_ = previous;
        if (error != nullptr) {
            *error = detail;
        }
        return false;
    }
    rebuild_items();
    return true;
}

void ChoiceSurface::note_model_change(data::Model&) { rebuild_items(); }

std::int32_t ChoiceSurface::popup_header_rows() const {
    return kind_ == ChoiceSurfaceKind::Menu ? 0 : 1;
}

std::int32_t ChoiceSurface::popup_row_count(std::size_t depth) const {
    const std::size_t count = indices_at_depth(depth).size();
    return static_cast<std::int32_t>(
        std::min<std::size_t>(kMaxPopupRows, std::max<std::size_t>(1, count)));
}

std::vector<std::int32_t>
ChoiceSurface::popup_column_widths(std::int32_t available) const {
    const std::size_t columns = open_path_.size() + 1;
    std::vector<std::int32_t> desired(columns, 12);
    for (std::size_t depth = 0; depth < columns; ++depth) {
        const std::vector<Item>* level = items_at_depth(depth);
        const std::vector<std::size_t> indices = indices_at_depth(depth);
        const std::size_t sample = std::min(indices.size(), kPopupWidthSample);
        for (std::size_t row = 0; row < sample && level != nullptr; ++row) {
            const Item& item = level->at(indices[row]);
            std::int32_t width = static_cast<std::int32_t>(
                std::min<std::size_t>(40, text::text_width(item.label) + 4));
            if (!item.children.empty()) {
                width = std::min<std::int32_t>(40, width + 2);
            }
            std::string reason;
            if (!selectable(item, &reason) && !item.separator) {
                width = std::min<std::int32_t>(
                    40, width + 3 + static_cast<std::int32_t>(
                                        std::min<std::size_t>(20,
                                            text::text_width(reason))));
            }
            desired[depth] = std::max(desired[depth], width);
        }
    }
    if (columns == 1 && popup_header_rows() != 0) {
        desired[0] = std::max<std::int32_t>(
            desired[0], static_cast<std::int32_t>(std::min<std::size_t>(
                            40, text::text_width(filter_.get()) + 4)));
    }
    const std::int32_t gaps = static_cast<std::int32_t>(columns - 1);
    std::int32_t total = gaps;
    for (const std::int32_t width : desired) {
        total += width;
    }
    if (total <= available) {
        return desired;
    }
    const std::int32_t share =
        std::max<std::int32_t>(1, (available - gaps) /
                                     static_cast<std::int32_t>(columns));
    std::fill(desired.begin(), desired.end(), share);
    std::int32_t used = share * static_cast<std::int32_t>(columns) + gaps;
    for (std::size_t index = 0; used < available && index < desired.size();
         ++index, ++used) {
        ++desired[index];
    }
    return desired;
}

Rect ChoiceSurface::popup_rect(Rect viewport) const {
    if (viewport.empty()) {
        return Rect{viewport.origin, Size{0, 0}};
    }
    const std::vector<std::int32_t> widths =
        popup_column_widths(viewport.size.width);
    std::int32_t width = static_cast<std::int32_t>(widths.size()) - 1;
    for (const std::int32_t value : widths) {
        width += value;
    }
    width = std::max<std::int32_t>(1, std::min(width, viewport.size.width));
    std::int32_t rows = 1;
    for (std::size_t depth = 0; depth < widths.size(); ++depth) {
        rows = std::max(rows, popup_row_count(depth));
    }
    const std::int32_t height = std::max<std::int32_t>(
        1, std::min(viewport.size.height, rows + popup_header_rows()));

    std::int32_t x = content_rect().origin.x;
    std::int32_t y = content_rect().origin.y + content_rect().size.height;
    if (kind_ == ChoiceSurfaceKind::CommandPalette) {
        x = viewport.origin.x + (viewport.size.width - width) / 2;
        y = viewport.origin.y + viewport.size.height / 4;
    } else if (y + height > viewport.origin.y + viewport.size.height) {
        y = content_rect().origin.y - height;
    }
    x = std::max(viewport.origin.x,
                 std::min(x, viewport.origin.x + viewport.size.width - width));
    y = std::max(viewport.origin.y,
                 std::min(y,
                          viewport.origin.y + viewport.size.height - height));
    return Rect{x, y, width, height};
}

void ChoiceSurface::arrange_popup_panel(Widget& panel,
                                        layout::LayoutContext& context,
                                        Rect viewport) const {
    panel.measure(context, viewport.size);
    panel.arrange(context, popup_rect(viewport));
}

void ChoiceSurface::paint_popup(Painter& painter, Rect panel) const {
    if (panel.empty()) {
        return;
    }
    painter.fill(panel, resolved_style());
    const std::vector<std::int32_t> widths =
        popup_column_widths(panel.size.width);
    std::int32_t x = panel.origin.x;
    if (popup_header_rows() != 0) {
        const std::string shown = filter_.get().empty()
                                      ? placeholder_.get()
                                      : filter_.get();
        painter.write_text(
            panel.origin,
            ellipsize("/ " + shown, panel.size.width,
                      layout::EllipsisPlacement::End),
            resolved_part_style("match"));
    }

    for (std::size_t depth = 0; depth < widths.size(); ++depth) {
        const std::int32_t column_width = widths[depth];
        const std::vector<Item>* level = items_at_depth(depth);
        const std::vector<std::size_t> indices = indices_at_depth(depth);
        const std::size_t scroll = depth < scroll_rows_.size()
                                       ? scroll_rows_[depth]
                                       : 0;
        const std::int32_t top = panel.origin.y + popup_header_rows();
        const std::int32_t available_rows = panel.size.height -
                                            popup_header_rows();
        if (indices.empty()) {
            painter.write_text(Point{x, top},
                               ellipsize(kEmptyPlaceholder, column_width,
                                         layout::EllipsisPlacement::End),
                               resolved_part_style("item"));
        }
        for (std::int32_t row = 0; row < available_rows && level != nullptr;
             ++row) {
            const std::size_t projected = scroll +
                                          static_cast<std::size_t>(row);
            if (projected >= indices.size()) {
                break;
            }
            const Item& item = level->at(indices[projected]);
            Style style = resolved_part_style("item");
            const bool active_depth = depth == open_path_.size();
            const bool cursor = active_depth && cursor_key_.has_value() &&
                                item.key == *cursor_key_;
            if (cursor) {
                style.attrs = style.attrs.with(Attr::Reverse).with(Attr::Underline);
            }
            std::string reason;
            const bool enabled = selectable(item, &reason);
            if (!enabled && !item.separator) {
                Style unavailable = resolved_part_style("disabled");
                unavailable.attrs = unavailable.attrs.with(Attr::Dim);
                style = style.merge(unavailable);
            }
            std::string text_value;
            if (item.separator) {
                text_value.assign(static_cast<std::size_t>(
                                      std::max<std::int32_t>(1, column_width)),
                                  '-');
                style = style.merge(resolved_part_style("separator"));
            } else {
                text_value = cursor ? "> " : "  ";
                text_value += item.label;
                if (!item.children.empty()) {
                    text_value += " >";
                }
                if (!enabled) {
                    text_value += " (" + reason + ")";
                }
            }
            if (!filter_.get().empty() && kind_ != ChoiceSurfaceKind::Menu &&
                ascii_fold(item.label).find(ascii_fold(filter_.get())) !=
                    std::string::npos) {
                Style match = resolved_part_style("match");
                match.attrs = match.attrs.with(Attr::Bold);
                style = style.merge(match);
            }
            painter.fill(Rect{x, top + row, column_width, 1}, style);
            painter.write_text(Point{x, top + row},
                               ellipsize(text_value, column_width,
                                         layout::EllipsisPlacement::End),
                               style);
        }
        x += column_width;
        if (depth + 1 < widths.size() && x < panel.right()) {
            for (std::int32_t y = panel.origin.y; y < panel.bottom(); ++y) {
                painter.write_text(Point{x, y}, "|",
                                   resolved_part_style("separator"));
            }
            ++x;
        }
    }
}

bool ChoiceSurface::popup_pointer(Point point, bool choose_item,
                                  bool hover_only) {
    if (!popup_open_ || mounted_tree_ == nullptr) {
        return false;
    }
    Widget* panel_widget = mounted_tree_->find(popup_root_id() + "/panel");
    if (panel_widget == nullptr || !panel_widget->content_rect().contains(point)) {
        return false;
    }
    const Rect panel = panel_widget->content_rect();
    if (point.y < panel.origin.y + popup_header_rows()) {
        return true;
    }
    const std::vector<std::int32_t> widths =
        popup_column_widths(panel.size.width);
    std::int32_t x = panel.origin.x;
    std::size_t depth = widths.size();
    for (std::size_t index = 0; index < widths.size(); ++index) {
        if (point.x >= x && point.x < x + widths[index]) {
            depth = index;
            break;
        }
        x += widths[index] + 1;
    }
    if (depth >= widths.size()) {
        return true;
    }
    const std::size_t scroll = depth < scroll_rows_.size()
                                   ? scroll_rows_[depth]
                                   : 0;
    const std::size_t row =
        scroll + static_cast<std::size_t>(
                     point.y - panel.origin.y - popup_header_rows());
    if (!set_cursor_at(depth, row, hover_only)) {
        return true;
    }
    if (choose_item) {
        const Item* item = current_item();
        if (item != nullptr) {
            if (kind_ == ChoiceSurfaceKind::Menu && !item->children.empty()) {
                open_submenu();
            } else {
                choose(*item);
            }
        }
    }
    return true;
}

void ChoiceSurface::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    std::string label = placeholder_.get();
    if (kind_ == ChoiceSurfaceKind::Select && selected_key_.has_value()) {
        const auto selected = std::find_if(items_.begin(), items_.end(),
                                           [this](const Item& item) {
                                               return item.key == *selected_key_;
                                           });
        if (selected != items_.end()) {
            label = selected->label;
        }
    }
    if (label.empty()) {
        label = kind_ == ChoiceSurfaceKind::Select
                    ? "(select)"
                : kind_ == ChoiceSurfaceKind::Menu ? "Menu"
                                                   : "Command palette";
    }
    const std::string text_value =
        kind_ == ChoiceSurfaceKind::CommandPalette ? "> " + label
                                                   : label + " v";
    painter.write_text(content.origin,
                       ellipsize(text_value, content.size.width,
                                 layout::EllipsisPlacement::End),
                       resolved_style());
}

Size ChoiceSurface::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void ChoiceSurface::on_enter_presentation_state(PresentationState state) {
    if (state == PresentationState::Empty) {
        cursor_key_.reset();
        open_path_.clear();
        scroll_rows_.assign(1, 0);
        set_interaction("cursor", "none");
    }
}

void ChoiceSurface::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    const char* command = open_command(kind_);
    if (!commands_->is_registered(command)) {
        commands_->register_command(command,
                                    std::string("Open ") + kind_name(kind_));
    }
    std::weak_ptr<int> guard = alive_;
    command_handlers_.push_back(commands_->add_handler(
        command, commands::HandlerTier::WidgetLocal, std::string(id()), nullptr,
        [this, guard](const commands::CommandContext& context) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "choice surface was destroyed");
            }
            invoker_view_id_ = context.view_id;
            invoker_scope_id_ = context.scope_id;
            invoker_trace_id_ = context.trace_id;
            open_popup();
            return commands::CommandResult::completed(
                {{"open", popup_open_ || opening_pending_}});
        }));
}

void ChoiceSurface::register_trigger_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string key = context.event().payload.value("key", "");
            const bool repeat = context.event().payload.value("repeat", false);
            if (!repeat && (key == "Enter" || key == "Space" || key == "Down")) {
                context.dispatch_command(open_command(kind_));
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.text", [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string value =
                context.event().payload.value("text", "");
            if (value.empty()) {
                return;
            }
            open_popup();
            if (kind_ == ChoiceSurfaceKind::Menu) {
                menu_typeahead(value);
            } else {
                append_filter(value);
            }
            context.mark_handled();
        }));
}

void ChoiceSurface::on_mount() {
    mounted_tree_ = tree();
    scheduler_ = tree() != nullptr ? tree()->scheduler() : nullptr;
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    focus_ = tree() != nullptr ? tree()->focus_manager() : nullptr;
    register_commands();
    register_trigger_handlers();
    rebuild_items();
}

void ChoiceSurface::on_unmount() {
    popup_open_ = false;
    opening_pending_ = false;
    set_interaction("open", "closed");
    detach_runtime_services();
}

void ChoiceSurface::detach_runtime_services() {
    if (scheduler_ != nullptr && typeahead_timer_.has_value()) {
        scheduler_->cancel(*typeahead_timer_);
    }
    if (commands_ != nullptr) {
        for (const std::uint64_t id : command_handlers_) {
            commands_->remove_handler(id);
        }
    }
    if (router_ != nullptr) {
        for (const std::uint64_t id : router_handlers_) {
            router_->remove_handler(id);
        }
    }
    command_handlers_.clear();
    router_handlers_.clear();
    reset_typeahead();
    scheduler_ = nullptr;
    commands_ = nullptr;
    router_ = nullptr;
    focus_ = nullptr;
    mounted_tree_ = nullptr;
}

void ChoiceSurface::diagnose(std::string message) const {
    if (mounted_tree_ != nullptr) {
        mounted_tree_->diagnose(std::move(message));
    }
}

nlohmann::json ChoiceSurface::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    const char* role = kind_ == ChoiceSurfaceKind::Select
                           ? "combobox"
                       : kind_ == ChoiceSurfaceKind::Menu ? "menu"
                                                         : "dialog";
    nlohmann::json accessible_items = nlohmann::json::array();
    const std::size_t depths = popup_open_ ? open_path_.size() + 1 : 1;
    for (std::size_t depth = 0; depth < depths; ++depth) {
        const std::vector<Item>* level = items_at_depth(depth);
        const std::vector<std::size_t> indices = indices_at_depth(depth);
        const std::size_t scroll = depth < scroll_rows_.size()
                                       ? scroll_rows_[depth]
                                       : 0;
        for (std::size_t row = scroll;
             level != nullptr && row < indices.size() &&
             row < scroll + static_cast<std::size_t>(kMaxPopupRows);
             ++row) {
            const Item& item = level->at(indices[row]);
            std::string reason;
            const bool enabled = selectable(item, &reason);
            accessible_items.push_back(
                {{"role", item.separator ? "separator"
                                          : (kind_ == ChoiceSurfaceKind::Menu
                                                 ? "menuitem"
                                                 : "option")},
                 {"key", item.key},
                 {"label", item.label},
                 {"depth", depth},
                 {"enabled", enabled},
                 {"disabled_reason",
                  enabled || item.separator ? nlohmann::json(nullptr)
                                             : nlohmann::json(reason)},
                 {"has_submenu", !item.children.empty()},
                 {"cursor", cursor_key_.has_value() &&
                                item.key == *cursor_key_ &&
                                depth == open_path_.size()}});
        }
    }
    out["choice"] = {
        {"kind", kind_name(kind_)},
        {"open", popup_open_},
        {"filter", filter_.get()},
        {"visible_items", root_projection_.size()},
        {"cursor_key", cursor_key_.has_value() ? *cursor_key_
                                                : nlohmann::json(nullptr)},
        {"selected_key", selected_key_.has_value() ? *selected_key_
                                                    : nlohmann::json(nullptr)},
        {"submenu_depth", open_path_.size()},
        {"structure_error", structure_error_.empty()
                                ? nlohmann::json(nullptr)
                                : nlohmann::json(structure_error_)},
    };
    out["accessibility"] = {
        {"role", role},
        {"expanded", popup_open_},
        {"invoker", address()},
        {"popup_role", kind_ == ChoiceSurfaceKind::Select
                           ? "listbox"
                       : kind_ == ChoiceSurfaceKind::Menu ? "menu"
                                                         : "dialog"},
        {"outside_press", "dismiss"},
        {"set_size", root_projection_.size()},
        {"items", std::move(accessible_items)},
    };
    return out;
}

} // namespace avui::widgets
