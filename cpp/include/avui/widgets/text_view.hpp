// TextView (`text-view`) — file 05 §6.2.4, AVUI-WID-015.
// Read-only bounded text/log presentation with grapheme wrapping, stable
// scroll anchors, tail following, search, selection, highlights, and the
// explicit AVUI-TXT-006 SGR opt-in.
#pragma once

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/text_buffer.hpp>
#include <avui/widgets/model_export.hpp>
#include <avui/widgets/text_input.hpp>

namespace avui::widgets {

struct TextLocation {
    std::uint64_t line_id = 0;
    std::size_t grapheme = 0;
};

inline bool operator==(const TextLocation& left, const TextLocation& right) {
    return left.line_id == right.line_id && left.grapheme == right.grapheme;
}

inline bool operator!=(const TextLocation& left, const TextLocation& right) {
    return !(left == right);
}

struct TextHighlightRule {
    // Name becomes the declared style part `highlight-<name>`.
    std::string name;
    std::string needle;
    bool case_sensitive = true;
};

// Runtime-only semantic decoration over stable TextBuffer line identities.
// Generic consumers such as agent-diff-view use line classes and exact
// grapheme spans without embedding syntax-specific rendering in TextView.
struct TextDecorationSpan {
    std::size_t grapheme_start = 0;
    std::size_t grapheme_end = 0;
    std::string style_part;
};

struct TextLineDecoration {
    std::uint64_t line_id = 0;
    std::string line_class;
    std::vector<TextDecorationSpan> spans;
};

struct TextSearchMatch {
    std::uint64_t line_id = 0;
    std::size_t grapheme_start = 0;
    std::size_t grapheme_end = 0;
};

class TextView : public DataWidget {
  public:
    explicit TextView(WidgetConfig config);
    TextView(WidgetConfig config, std::shared_ptr<TextBuffer> buffer);
    ~TextView() override;

    Property<std::string>& wrap_property() { return wrap_; }
    Property<std::string>& align_property() { return align_; }
    Property<bool>& follow_property() { return follow_; }
    Property<bool>& line_numbers_property() { return line_numbers_; }
    Property<bool>& parse_ansi_property() { return parse_ansi_; }
    Property<bool>& selectable_property() { return selectable_; }

    TextWrap wrap() const { return wrap_value_; }
    void set_wrap(TextWrap value);
    TextAlign align() const { return align_value_; }
    void set_align(TextAlign value);
    bool following() const { return follow_.get(); }
    void set_follow(bool value) { follow_.set(value); }
    bool line_numbers() const { return line_numbers_.get(); }
    void set_line_numbers(bool value) { line_numbers_.set(value); }
    bool parse_ansi() const { return parse_ansi_.get(); }
    void set_parse_ansi(bool value) { parse_ansi_.set(value); }
    bool selectable() const { return selectable_.get(); }
    void set_selectable(bool value) { selectable_.set(value); }

    TextBuffer& buffer() { return *buffer_; }
    const TextBuffer& buffer() const { return *buffer_; }
    void set_text(std::string_view bytes) { write_buffer(bytes, true); }
    void append_bytes(std::string_view bytes) { write_buffer(bytes, false); }
    void finish_stream() { buffer_->finish_stream(); }
    std::string export_text() const { return buffer_->text(); }

    bool set_highlights(std::vector<TextHighlightRule> rules,
                        std::string* error = nullptr);
    const std::vector<TextHighlightRule>& highlights() const {
        return highlights_;
    }
    bool set_line_decorations(std::vector<TextLineDecoration> decorations,
                              std::string* error = nullptr);
    void clear_line_decorations();
    const std::map<std::uint64_t, TextLineDecoration>&
    line_decorations() const {
        return line_decorations_;
    }

    bool scroll_rows(std::int64_t delta, bool user = true);
    bool scroll_pages(std::int64_t pages, bool user = true);
    bool scroll_document(bool end, bool user = true);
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
    std::optional<std::size_t> current_match_index() const {
        return current_match_;
    }

    bool has_selection() const;
    std::pair<TextLocation, TextLocation> selection() const;
    bool set_selection(TextLocation start, TextLocation end);
    void clear_selection();
    bool copy_selection();
    std::string selected_text() const;

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter& painter) const override;
    void on_enter_presentation_state(PresentationState state) override;
    // Incremental upsert for subclass projections (WID-044): each entry
    // is validated exactly as set_line_decorations validates it, then
    // upserted by retained line id; the combined map respects the
    // decoration cap. Returns false with an error message and changes
    // nothing when any entry is invalid.
    bool add_line_decorations(
        const std::vector<TextLineDecoration>& decorations,
        std::string* error = nullptr);
    // Selective removal for subclass projections (WID-044): erases the
    // decorations of every listed line id that is currently decorated.
    // Returns whether any entry was removed; invalidates Style only then.
    bool remove_line_decorations(
        const std::vector<std::uint64_t>& line_ids);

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

    static WidgetConfig view_config(WidgetConfig config);
    static bool valid_highlight_name(std::string_view name);
    static std::string one_line(std::string_view value);

    std::optional<std::size_t> line_index(std::uint64_t line_id) const;
    std::size_t text_width() const;
    std::size_t gutter_width() const;
    void prepare_wrap_cache() const;
    Anchor normalized_anchor(Anchor anchor) const;
    bool step_anchor(Anchor& anchor, int direction) const;
    bool scrollable_content() const;
    bool at_bottom() const;
    void scroll_to_bottom();
    std::vector<VisibleRow> visible_rows() const;
    std::int32_t row_text_x(const VisibleRow& row) const;
    std::optional<TextLocation> location_at(Point point) const;

    void note_buffer_change(const TextBufferChange& change);
    void prune_line_decorations();
    void ensure_search_current() const;
    void rebuild_search() const;
    bool jump_to_match(std::size_t index);
    void announce_search();
    std::optional<std::size_t> location_line_index(TextLocation location) const;
    bool location_less(TextLocation left, TextLocation right) const;
    std::string line_slice(std::size_t line, std::size_t grapheme_begin,
                           std::size_t grapheme_end) const;

    void paint_row(Painter& painter, const VisibleRow& row,
                   std::int32_t y) const;
    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    void write_buffer(std::string_view bytes, bool replace);
    bool defer_follow_ = false;
    std::shared_ptr<TextBuffer> buffer_;
    std::uint64_t buffer_observer_ = 0;
    mutable TextWrapCache wrap_cache_;

    Property<std::string> wrap_;
    Property<std::string> align_;
    Property<bool> follow_;
    Property<bool> line_numbers_;
    Property<bool> parse_ansi_;
    Property<bool> selectable_;
    TextWrap wrap_value_ = TextWrap::Word;
    TextAlign align_value_ = TextAlign::Left;

    std::vector<TextHighlightRule> highlights_;
    std::map<std::uint64_t, TextLineDecoration> line_decorations_;
    std::uint64_t top_line_id_ = 0;
    std::size_t top_wrap_row_ = 0;
    std::uint32_t horizontal_scroll_ = 0;

    mutable std::string search_query_;
    mutable bool search_case_sensitive_ = false;
    mutable std::vector<TextSearchMatch> search_matches_;
    mutable std::optional<std::size_t> current_match_;
    mutable std::uint64_t search_revision_ = 0;
    mutable bool search_truncated_ = false;

    std::optional<TextLocation> selection_anchor_;
    std::optional<TextLocation> selection_cursor_;
    bool pointer_selecting_ = false;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    ClipboardService* clipboard_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    WidgetExportController export_controller_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
