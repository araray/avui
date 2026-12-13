// Overlay-backed Select, Menu, and CommandPalette — file 05 §6.3.1,
// AVUI-WID-024/036. All three consume the same stable-key list model and
// share one popup/focus/command implementation.
#pragma once

#include <cstdint>
#include <functional>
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
class OperationsPaletteBinding;

inline constexpr std::size_t kMaxPaletteArgumentFields = 64;
inline constexpr std::size_t kMaxPaletteArgumentValueBytes = 16 * 1024;
inline constexpr std::size_t kMaxPaletteArgumentTotalBytes = 64 * 1024;
// Popup window height bound shared by every choice surface (AVUI-WID-024).
inline constexpr std::int32_t kMaxPopupRows = 12;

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

    // Post-invocation hook (AVUI-WID-061): fires after the primitive's
    // chosen event and popup dismissal, so a subclass can layer its own
    // semantic event on a completed invocation.
    virtual void on_invoked(const nlohmann::json& key,
                            const std::string& label) {
        (void)key;
        (void)label;
    }


  private:
    friend class ChoicePopupLayer;
    friend class ChoicePopupPanel;
    friend class CommandPalette;
    friend class OperationsPaletteBinding;

    struct Item {
        nlohmann::json key;
        std::string label;
        std::string command;
        nlohmann::json command_args = nlohmann::json::object();
        std::vector<commands::ArgField> argument_schema;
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
    bool invoke_item(const Item& item, nlohmann::json arguments);
    void keep_cursor_visible();
    void reset_to_first_selectable();
    bool set_cursor_at(std::size_t depth, std::size_t projected_row,
                       bool pointer_hover);
    bool choose(const Item& item);
    bool begin_argument_entry(const Item& item);
    bool append_argument_text(std::string value);
    bool erase_argument_cluster();
    bool move_argument_field(std::int64_t delta);
    bool toggle_argument_boolean();
    bool active_argument_sensitive() const noexcept;
    bool build_argument_values(nlohmann::json& output,
                               std::string& error) const;
    bool submit_argument_entry();
    void clear_argument_entry();
    std::size_t argument_scroll_row(std::size_t visible_rows) const;
    void paint_argument_form(Painter& painter, Rect panel) const;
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
    bool model_pre_filtered_ = false;
    std::function<void()> model_refresh_;
    const void* model_refresh_owner_ = nullptr;
    std::function<commands::CommandResult(
        std::string_view, nlohmann::json, commands::CommandContext)>
        command_invoker_;
    const void* command_invoker_owner_ = nullptr;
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

    struct ArgumentInput {
        commands::ArgField field;
        std::string text;
        bool present = false;
    };
    std::optional<Item> argument_item_;
    std::vector<ArgumentInput> argument_inputs_;
    std::size_t argument_index_ = 0;
    std::string argument_error_;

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

// Subclassable by design: the completion menu (AVUI-WID-061) layers
// completion sourcing on the Menu primitive, mirroring the Python port.
class Menu : public ChoiceSurface {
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

    bool argument_entry_open() const noexcept {
        return argument_item_.has_value();
    }
    std::size_t argument_field_index() const noexcept {
        return argument_index_;
    }
    const std::string& argument_error() const noexcept {
        return argument_error_;
    }
    bool set_argument_value(std::string_view name, std::string value);
    bool submit_arguments();
    bool cancel_argument_entry();
    using CommandInvoker = std::function<commands::CommandResult(
        std::string_view, nlohmann::json, commands::CommandContext)>;
    void set_command_invoker(CommandInvoker invoker) {
        command_invoker_ = std::move(invoker);
        command_invoker_owner_ = nullptr;
    }
    bool has_command_invoker() const noexcept {
        return static_cast<bool>(command_invoker_);
    }
    bool model_pre_filtered() const noexcept { return model_pre_filtered_; }
    void set_model_pre_filtered(bool value);
    void set_model_refresh(std::function<void()> refresh) {
        model_refresh_ = std::move(refresh);
        model_refresh_owner_ = nullptr;
    }
    bool has_model_refresh() const noexcept {
        return static_cast<bool>(model_refresh_);
    }
};

} // namespace avui::widgets
