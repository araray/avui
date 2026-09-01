// TextArea (`text-area`) — file 05 §6.2.4, AVUI-WID-015.
// Grapheme-domain multiline editing over TextBuffer with precise wrap-cache
// invalidation, stable scroll anchors, search/highlight/selection, and one
// focused cursor request.
#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widgets/text_buffer.hpp>
#include <avui/widgets/model_export.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {

class TextArea : public Widget {
  public:
    explicit TextArea(WidgetConfig config);
    TextArea(WidgetConfig config, std::shared_ptr<TextBuffer> buffer);
    ~TextArea() override;

    Property<std::string>& wrap_property() { return wrap_; }
    Property<std::string>& align_property() { return align_; }
    Property<bool>& line_numbers_property() { return line_numbers_; }
    Property<bool>& selectable_property() { return selectable_; }

    TextWrap wrap() const { return wrap_value_; }
    void set_wrap(TextWrap value);
    TextAlign align() const { return align_value_; }
    void set_align(TextAlign value);
    bool line_numbers() const { return line_numbers_.get(); }
    void set_line_numbers(bool value) { line_numbers_.set(value); }
    bool selectable() const { return selectable_.get(); }
    void set_selectable(bool value) { selectable_.set(value); }

    TextBuffer& buffer() { return *buffer_; }
    const TextBuffer& buffer() const { return *buffer_; }
    std::string value() const { return buffer_->text(); }
    void set_text(std::string_view bytes);

    TextLocation cursor() const { return cursor_; }
    void set_cursor(TextLocation location, bool extend_selection = false);
    bool has_selection() const;
    std::pair<TextLocation, TextLocation> selection() const;
    void select_all();
    void clear_selection();
    std::string selected_text() const;

    virtual bool insert(std::string text);
    bool erase_backward();
    bool erase_forward();
    bool move_horizontal(int delta, bool extend_selection = false);
    bool move_vertical(int delta, bool extend_selection = false);
    bool move_page(int pages, bool extend_selection = false);
    bool move_line_edge(bool end, bool extend_selection = false);
    bool move_document_edge(bool end, bool extend_selection = false);
    bool copy_selection();
    bool cut_selection();
    virtual bool paste_clipboard();

    bool scroll_rows(std::int64_t delta);
    bool scroll_pages(std::int64_t pages);
    bool scroll_document(bool end);
    bool scroll_horizontal(std::int64_t cells);
    void scroll_to_line(std::uint64_t line, std::uint32_t column = 0);
    bool scroll_to_anchor(const nlohmann::json& anchor,
                          std::uint32_t column = 0);
    std::uint64_t scroll_line() const;
    nlohmann::json scroll_anchor() const;
    std::uint64_t scroll_line_id() const { return top_line_id_; }
    std::size_t scroll_wrap_row() const { return top_wrap_row_; }
    std::uint32_t horizontal_scroll() const { return horizontal_scroll_; }

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    bool search(std::string query, bool case_sensitive = false);
    bool search_next();
    bool search_previous();
    const std::string& search_query() const { return search_query_; }
    std::size_t search_match_count() const;

    bool set_highlights(std::vector<TextHighlightRule> rules,
                        std::string* error = nullptr);
    const std::vector<TextHighlightRule>& highlights() const {
        return highlights_;
    }

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    std::optional<Cursor> on_cursor_request() const override;

    // Specializations such as agent-composer keep the complete TextArea
    // editing path while adding atomic undo and stricter paste admission.
    virtual void on_text_will_change() {}
    virtual void on_text_did_change() {}
    virtual void on_text_change_cancelled() {}
    virtual bool paste_text(std::string text, bool bracketed,
                            bool transport_truncated, std::size_t source_bytes);
    // Returning false lets keymaps run before the widget-type default key
    // action. TextArea retains its historical direct handler; specializations
    // whose chords are profile-configurable opt out.
    virtual bool use_direct_key_handler() const { return true; }
    virtual bool extra_marked_location(std::uint64_t, std::size_t) const {
        return false;
    }
    virtual Style extra_marked_style() const { return resolved_style(); }
    void diagnose(std::string message) const;

  private:
    struct Anchor {
        std::uint64_t line_id = 0;
        std::size_t wrap_row = 0;
    };

    struct VisibleRow {
        std::size_t line_index = 0;
        std::size_t wrap_index = 0;
        WrappedTextRow row;
    };

    static WidgetConfig area_config(WidgetConfig config);
    static bool valid_highlight_name(std::string_view name);
    static std::string one_line(std::string_view value);

    std::size_t gutter_width() const;
    std::size_t text_width() const;
    void prepare_wrap_cache() const;
    Anchor normalized_anchor(Anchor anchor) const;
    bool step_anchor(Anchor& anchor, int direction) const;
    bool scrollable_content() const;
    bool anchor_less(Anchor left, Anchor right) const;
    Anchor cursor_anchor() const;
    std::uint32_t cursor_row_cell() const;
    TextLocation location_on_row(const Anchor& anchor,
                                 std::uint32_t cell) const;
    std::vector<VisibleRow> visible_rows() const;
    std::int32_t row_text_x(const VisibleRow& row) const;
    std::optional<TextLocation> location_at(Point point) const;
    void ensure_cursor_visible();
    void clamp_cursor();

    bool editable(std::string& reason) const;
    bool replace_selection(std::string_view replacement);
    void announce_changed();
    void note_buffer_change(const TextBufferChange& change);

    std::optional<std::size_t> location_line_index(TextLocation location) const;
    bool location_less(TextLocation left, TextLocation right) const;
    std::string line_slice(std::size_t line, std::size_t grapheme_begin,
                           std::size_t grapheme_end) const;

    void ensure_search_current() const;
    void rebuild_search() const;
    bool jump_to_match(std::size_t index);
    void announce_search();

    void paint_row(Painter& painter, const VisibleRow& row,
                   std::int32_t y) const;
    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();

    std::shared_ptr<TextBuffer> buffer_;
    std::uint64_t buffer_observer_ = 0;
    mutable TextWrapCache wrap_cache_;
    Property<std::string> wrap_;
    Property<std::string> align_;
    Property<bool> line_numbers_;
    Property<bool> selectable_;
    TextWrap wrap_value_ = TextWrap::Word;
    TextAlign align_value_ = TextAlign::Left;

    TextLocation cursor_;
    std::optional<TextLocation> selection_anchor_;
    std::optional<std::uint32_t> preferred_cell_;
    std::vector<TextHighlightRule> highlights_;
    std::uint64_t top_line_id_ = 0;
    std::size_t top_wrap_row_ = 0;
    std::uint32_t horizontal_scroll_ = 0;
    bool pointer_selecting_ = false;
    bool applying_edit_ = false;

    mutable std::string search_query_;
    mutable bool search_case_sensitive_ = false;
    mutable std::vector<TextSearchMatch> search_matches_;
    mutable std::optional<std::size_t> current_match_;
    mutable std::uint64_t search_revision_ = 0;
    mutable bool search_truncated_ = false;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    ClipboardService* clipboard_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    WidgetExportController export_controller_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
