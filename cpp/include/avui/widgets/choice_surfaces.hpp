// Overlay-backed Select, Menu, and CommandPalette — file 05 §6.3.1,
// AVUI-WID-024/036. All three consume the same stable-key list model and
// share one popup/focus/command implementation.
#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/events/router.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>

namespace avui::widgets {

class ChoicePopupLayer;
class ChoicePopupPanel;

enum class ChoiceSurfaceKind : std::uint8_t { Select, Menu, CommandPalette };

class ChoiceSurface : public DataWidget {
  public:
    ~ChoiceSurface() override;

    ChoiceSurfaceKind kind() const noexcept { return kind_; }
    data::KeyedListModel& model() noexcept { return model_; }
    const data::KeyedListModel& model() const noexcept { return model_; }

    Property<std::string>& placeholder_property() { return placeholder_; }
    Property<std::string>& filter_property() { return filter_; }
    const std::string& placeholder() const { return placeholder_.get(); }
    void set_placeholder(std::string value) {
        placeholder_.set(std::move(value));
    }
    const std::string& filter() const { return filter_.get(); }
    void set_filter(std::string value) { filter_.set(std::move(value)); }
    void clear_filter() { filter_.set(""); }

    bool popup_open() const noexcept { return popup_open_; }
    bool open_popup();
    bool dismiss_popup();
    bool move_cursor(std::int64_t delta);
    bool move_cursor_edge(bool end);
    bool choose_cursor();
    bool open_submenu();
    bool close_submenu();
    std::size_t submenu_depth() const noexcept { return open_path_.size(); }
    const std::optional<nlohmann::json>& cursor_key() const {
        return cursor_key_;
    }
    const std::optional<nlohmann::json>& selected_key() const {
        return selected_key_;
    }
    std::size_t visible_item_count() const { return root_projection_.size(); }
    std::string popup_root_id() const;

    std::vector<std::string> style_parts() const override {
        return {"item", "separator", "disabled", "match"};
    }
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    ChoiceSurface(WidgetConfig config, data::KeyedListModel& model,
                  ChoiceSurfaceKind kind);
    ChoiceSurface(WidgetConfig config,
                  std::shared_ptr<data::KeyedListModel> model,
                  ChoiceSurfaceKind kind);
    void paint_content(Painter& painter) const override;
    void on_enter_presentation_state(PresentationState state) override;

    bool set_menu_separators(std::vector<nlohmann::json> keys,
                             std::string* error = nullptr);
    bool set_menu_submenus(nlohmann::json definitions,
                           std::string* error = nullptr);
    const std::vector<nlohmann::json>& menu_separators() const {
        return separator_keys_;
    }
    const nlohmann::json& menu_submenus() const { return submenu_defs_; }

  private:
    friend class ChoicePopupLayer;
    friend class ChoicePopupPanel;

    struct Item {
        nlohmann::json key;
        std::string label;
        std::string command;
        nlohmann::json command_args = nlohmann::json::object();
        bool separator = false;
        bool explicit_disabled = false;
        std::string disabled_reason;
        std::vector<Item> children;
    };

    static WidgetConfig choice_config(WidgetConfig config,
                                      ChoiceSurfaceKind kind);
    static const char* kind_name(ChoiceSurfaceKind kind) noexcept;
    static const char* event_name(ChoiceSurfaceKind kind) noexcept;
    static const char* open_command(ChoiceSurfaceKind kind) noexcept;

    bool build_items(std::vector<Item>& output, std::string& error) const;
    void rebuild_items(bool diagnose_failure = true);
    void rebuild_projection();
    void reconcile_cursor(const std::optional<nlohmann::json>& previous);
    const std::vector<Item>* items_at_depth(std::size_t depth) const;
    std::vector<std::size_t> indices_at_depth(std::size_t depth) const;
    const Item* item_at(std::size_t depth, std::size_t projected_row) const;
    const Item* current_item() const;
    std::optional<std::size_t> current_projected_row() const;
    bool selectable(const Item& item, std::string* reason = nullptr) const;
    bool command_enabled(const Item& item) const;
    void keep_cursor_visible();
    void reset_to_first_selectable();
    bool set_cursor_at(std::size_t depth, std::size_t projected_row,
                       bool pointer_hover);
    bool choose(const Item& item);
    void append_filter(std::string text);
    void erase_filter_cluster();
    bool menu_typeahead(std::string text);
    void reset_typeahead();
    void note_model_change(data::Model& model);

    Rect popup_rect(Rect viewport) const;
    std::vector<std::int32_t> popup_column_widths(std::int32_t available) const;
    std::int32_t popup_header_rows() const;
    std::int32_t popup_row_count(std::size_t depth) const;
    void arrange_popup_panel(Widget& panel, layout::LayoutContext& context,
                             Rect viewport) const;
    void paint_popup(Painter& painter, Rect panel_rect) const;
    bool popup_pointer(Point point, bool choose_item, bool hover_only);
    void outside_dismissed();
    void remove_popup_visual();

    void register_commands();
    void register_trigger_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    std::shared_ptr<data::KeyedListModel> owned_model_;
    data::KeyedListModel& model_;
    ChoiceSurfaceKind kind_;
    Property<std::string> placeholder_;
    Property<std::string> filter_;
    std::uint64_t model_subscription_ = 0;
    std::vector<Item> items_;
    std::vector<std::size_t> root_projection_;
    std::vector<nlohmann::json> separator_keys_;
    nlohmann::json submenu_defs_ = nlohmann::json::array();
    std::string structure_error_;

    std::optional<nlohmann::json> cursor_key_;
    std::optional<nlohmann::json> selected_key_;
    std::vector<nlohmann::json> open_path_;
    std::vector<std::size_t> scroll_rows_{0};
    bool popup_open_ = false;
    bool opening_pending_ = false;
    std::string invoker_view_id_;
    std::string invoker_scope_id_;
    std::string invoker_trace_id_;

    std::string typeahead_;
    std::optional<Scheduler::TimerId> typeahead_timer_;
    Scheduler* scheduler_ = nullptr;
    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    focus::FocusManager* focus_ = nullptr;
    WidgetTree* mounted_tree_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class Select final : public ChoiceSurface {
  public:
    explicit Select(WidgetConfig config);
    Select(WidgetConfig config, data::KeyedListModel& model);
};

class Menu final : public ChoiceSurface {
  public:
    explicit Menu(WidgetConfig config);
    Menu(WidgetConfig config, data::KeyedListModel& model);

    bool set_separators(std::vector<nlohmann::json> keys,
                        std::string* error = nullptr) {
        return set_menu_separators(std::move(keys), error);
    }
    bool set_submenus(nlohmann::json definitions,
                      std::string* error = nullptr) {
        return set_menu_submenus(std::move(definitions), error);
    }
    const std::vector<nlohmann::json>& separators() const {
        return menu_separators();
    }
    const nlohmann::json& submenus() const { return menu_submenus(); }
};

class CommandPalette final : public ChoiceSurface {
  public:
    explicit CommandPalette(WidgetConfig config);
    CommandPalette(WidgetConfig config, data::KeyedListModel& model);
};

} // namespace avui::widgets
