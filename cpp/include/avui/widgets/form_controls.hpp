// Checkbox, RadioGroup, and Toggle — file 05 §6.3.1 (AVUI-WID-023).
//
// All physical activation converges through `form.toggle` or
// `form.select_option`. A configured state-change command is dispatched
// before the value commits, so an immediate dispatch failure preserves the
// prior state. Radio options share one selection model owned by their group;
// there is no global widget lookup or cross-group coordination.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

inline constexpr std::size_t kMaxRadioOptions = 1024;
inline constexpr std::size_t kMaxFormLabelBytes = 64 * 1024;
inline constexpr std::size_t kMaxRadioValueBytes = 128;

enum class BooleanControlKind : std::uint8_t { Checkbox, Toggle };

// Shared implementation contract for the two boolean form controls. The
// concrete registered types below retain distinct type/style/accessibility
// roles while sharing identical activation and rollback behavior.
class BooleanControl : public Widget {
  public:
    ~BooleanControl() override;

    Property<bool>& checked_property() { return checked_; }
    bool checked() const { return checked_.get(); }
    void set_checked(bool value) { checked_.set(value); }

    Property<std::string>& label_property() { return label_; }
    const std::string& label() const { return label_.get(); }
    void set_label(std::string value) { label_.set(std::move(value)); }

    Property<std::string>& command_property() { return command_; }
    const std::string& command() const { return command_.get(); }
    void set_command(std::string value) { command_.set(std::move(value)); }

    Property<bool>& invalid_property() { return invalid_; }
    bool invalid() const { return invalid_.get(); }
    void set_invalid(bool value) { invalid_.set(value); }

    Property<bool>& disabled_property() { return disabled_; }
    bool disabled() const { return disabled_.get(); }
    void set_disabled(bool value) { disabled_.set(value); }

    std::vector<std::string> style_parts() const override {
        return {"box", "indicator", "label"};
    }
    nlohmann::json inspect() const override;

    commands::CommandResult activate(std::string trace_id = {});

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    BooleanControl(WidgetConfig config, BooleanControlKind kind);

  private:
    static WidgetConfig control_config(WidgetConfig config,
                                       BooleanControlKind kind);
    commands::CommandResult
    handle_toggle(const commands::CommandContext& context);
    commands::CommandResult dispatch_bound(
        bool next, const commands::CommandContext& source_context);
    void sync_checked_state();
    void sync_invalid_state();
    void sync_disabled_state();
    void detach_runtime_services();
    const char* control_name() const noexcept;
    const char* semantic_role() const noexcept;
    std::string indicator() const;
    std::string status_marker() const;

    BooleanControlKind kind_;
    Property<bool> checked_;
    Property<std::string> label_;
    Property<std::string> command_;
    Property<bool> invalid_;
    Property<bool> disabled_;

    commands::CommandRegistry* commands_ = nullptr;
    std::uint64_t command_handler_ = 0;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class Checkbox final : public BooleanControl {
  public:
    explicit Checkbox(WidgetConfig config)
        : BooleanControl(std::move(config), BooleanControlKind::Checkbox) {}
};

class Toggle final : public BooleanControl {
  public:
    explicit Toggle(WidgetConfig config)
        : BooleanControl(std::move(config), BooleanControlKind::Toggle) {}
};

struct RadioOption {
    std::string value;
    std::string label;
    bool disabled = false;

    bool operator==(const RadioOption& other) const {
        return value == other.value && label == other.label &&
               disabled == other.disabled;
    }
};

// Group-owned shared state for all radio options. Mutations are private to
// RadioGroup so property notification, invalidation, command dispatch, and
// event emission cannot be bypassed. The read-only projection is public for
// inspection/testing and makes ownership explicit (AVUI-WID-023).
class RadioSelectionModel {
  public:
    const std::vector<RadioOption>& options() const { return options_; }
    const std::string& value() const { return value_; }
    std::optional<std::size_t> cursor() const { return cursor_; }
    bool contains(std::string_view value) const;

  private:
    friend class RadioGroup;
    void replace_options(std::vector<RadioOption> options,
                         std::string_view retained_value);
    bool select(std::string_view value);
    bool set_cursor(std::size_t index);
    bool move_cursor(int delta);
    const RadioOption* cursor_option() const;

    std::vector<RadioOption> options_;
    std::string value_;
    std::optional<std::size_t> cursor_;
};

class RadioGroup final : public Widget {
  public:
    explicit RadioGroup(WidgetConfig config);
    ~RadioGroup() override;

    Property<std::string>& label_property() { return label_; }
    const std::string& label() const { return label_.get(); }
    void set_label(std::string value) { label_.set(std::move(value)); }

    Property<nlohmann::json>& options_property() { return options_; }
    const std::vector<RadioOption>& radio_options() const {
        return selection_.options();
    }
    void set_options(std::vector<RadioOption> values);

    Property<std::string>& value_property() { return value_; }
    const std::string& value() const { return value_.get(); }
    void set_value(std::string value) { value_.set(std::move(value)); }

    Property<std::string>& command_property() { return command_; }
    const std::string& command() const { return command_.get(); }
    void set_command(std::string value) { command_.set(std::move(value)); }

    Property<bool>& invalid_property() { return invalid_; }
    bool invalid() const { return invalid_.get(); }
    void set_invalid(bool value) { invalid_.set(value); }

    Property<bool>& disabled_property() { return disabled_; }
    bool disabled() const { return disabled_.get(); }
    void set_disabled(bool value) { disabled_.set(value); }

    const RadioSelectionModel& selection_model() const { return selection_; }

    std::vector<std::string> style_parts() const override {
        return {"box", "indicator", "label", "option"};
    }
    nlohmann::json inspect() const override;

    commands::CommandResult activate(std::string trace_id = {});

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  private:
    static WidgetConfig radio_config(WidgetConfig config);
    static std::vector<RadioOption>
    parse_options(const nlohmann::json& value);
    static nlohmann::json canonical_options(
        const std::vector<RadioOption>& values);

    commands::CommandResult
    handle_select(const commands::CommandContext& context);
    commands::CommandResult dispatch_bound(
        std::string_view next,
        const commands::CommandContext& source_context);
    void sync_checked_state();
    void sync_invalid_state();
    void sync_disabled_state();
    void detach_runtime_services();
    std::optional<std::size_t> option_at(Point point) const;
    std::string status_marker(const RadioOption& option) const;

    RadioSelectionModel selection_;
    Property<std::string> label_;
    Property<nlohmann::json> options_;
    Property<std::string> value_;
    Property<std::string> command_;
    Property<bool> invalid_;
    Property<bool> disabled_;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    std::uint64_t command_handler_ = 0;
    std::vector<std::uint64_t> router_handlers_;
    std::optional<std::size_t> pointer_option_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
