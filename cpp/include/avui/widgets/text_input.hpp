// TextInput (`text-input`) — file 05 §6.2.3.
// Grapheme-domain single-line editing, bounded paste/insertion, registered
// validation, password non-disclosure, selection, horizontal cursor keeping,
// semantic text commands, and focused cursor ownership.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/text/positions.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

class TextValidatorRegistry {
  public:
    using Validator =
        std::function<std::optional<std::string>(std::string_view value)>;

    bool add(std::string name, Validator validator, bool overwrite = false);
    const Validator* lookup(std::string_view name) const;
    std::vector<std::string> names() const;

  private:
    std::map<std::string, Validator> validators_;
};

class ClipboardService {
  public:
    virtual ~ClipboardService() = default;
    virtual bool write(std::string_view text) = 0;
    virtual std::optional<std::string> read() = 0;
};

enum class TextInputMode : std::uint8_t { Controlled, Uncontrolled };

class TextInput final : public Widget {
  public:
    explicit TextInput(WidgetConfig config);
    ~TextInput() override;

    Property<std::string>& value_property() { return value_; }
    Property<std::string>& placeholder_property() { return placeholder_; }
    Property<bool>& read_only_property() { return read_only_; }
    Property<bool>& password_property() { return password_; }
    Property<std::string>& validate_property() { return validate_; }
    Property<std::int64_t>& max_length_property() { return max_length_; }
    Property<std::string>& mode_property() { return mode_; }

    const std::string& value() const { return value_.get(); }
    void set_value(std::string value) { value_.set(single_line(value)); }
    const std::string& placeholder() const { return placeholder_.get(); }
    void set_placeholder(std::string value) {
        placeholder_.set(single_line(value));
    }
    bool read_only() const { return read_only_.get(); }
    void set_read_only(bool value) { read_only_.set(value); }
    bool password() const { return password_.get(); }
    void set_password(bool value) { password_.set(value); }
    const std::string& validator_name() const { return validate_.get(); }
    void set_validator(std::string name) { validate_.set(std::move(name)); }
    std::int64_t max_length() const { return max_length_.get(); }
    void set_max_length(std::int64_t value) { max_length_.set(value); }
    TextInputMode mode() const { return mode_value_; }
    void set_mode(TextInputMode mode);

    text::GraphemeIndex cursor() const { return cursor_; }
    void set_cursor(text::GraphemeIndex cursor, bool extend_selection = false);
    std::pair<text::GraphemeIndex, text::GraphemeIndex> selection() const;
    bool has_selection() const;
    void select_all();
    void clear_selection();

    bool insert(std::string text);
    bool erase_backward();
    bool erase_forward();
    bool move_cursor(int delta, bool extend_selection = false);
    bool move_word_backward(bool extend_selection = false);
    bool move_word_forward(bool extend_selection = false);
    bool move_home(bool extend_selection = false);
    bool move_end(bool extend_selection = false);
    bool copy_selection();
    bool cut_selection();
    bool paste_clipboard();
    bool submit();

    bool invalid() const { return invalid_; }
    const std::string& validation_message() const {
        return validation_message_;
    }
    std::uint64_t validation_failures() const { return validation_failures_; }
    std::uint32_t scroll_cell() const { return scroll_cell_; }

    void declare_value_persistence(Sensitivity sensitivity);

    std::vector<std::string> style_parts() const override {
        return {"cursor", "selection", "placeholder", "invalid"};
    }
    bool redacts_text_input() const override { return password_.get(); }
    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    std::optional<Cursor> on_cursor_request() const override;

  private:
    static WidgetConfig input_config(WidgetConfig config);
    static std::string single_line(std::string_view value);
    static std::string command_error(std::string_view action,
                                     std::string_view detail);
    std::string display_value() const;
    std::size_t cluster_count(std::string_view value) const;
    std::size_t byte_at(std::string_view value,
                        text::GraphemeIndex index) const;
    std::uint32_t cell_at(text::GraphemeIndex index) const;
    text::GraphemeIndex grapheme_at_cell(std::uint32_t cell) const;
    text::GraphemeIndex word_boundary(bool forward) const;
    void keep_cursor_visible();
    void clamp_positions();
    bool apply_replacement(std::string replacement, bool user_edit = true);
    bool replace_selection(std::string replacement, bool user_edit = true);
    bool validate_candidate(std::string_view candidate, bool announce);
    void set_invalid(bool invalid, std::string message = {});
    nlohmann::json safe_text_payload(std::string_view candidate) const;
    bool editable(std::string& reason) const;
    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    Property<std::string> value_;
    Property<std::string> placeholder_;
    Property<bool> read_only_;
    Property<bool> password_;
    Property<std::string> validate_;
    Property<std::int64_t> max_length_;
    Property<std::string> mode_;

    TextInputMode mode_value_ = TextInputMode::Uncontrolled;
    text::GraphemeIndex cursor_{0};
    std::optional<text::GraphemeIndex> selection_anchor_;
    bool invalid_ = false;
    std::string validation_message_;
    std::uint64_t validation_failures_ = 0;
    std::uint32_t scroll_cell_ = 0;
    bool pointer_selecting_ = false;
    bool value_persistence_declared_ = false;
    bool applying_edit_ = false;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    TextValidatorRegistry* validators_ = nullptr;
    ClipboardService* clipboard_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
