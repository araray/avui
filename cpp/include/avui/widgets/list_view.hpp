// ListView (`list-view`) — file 05 §6.2.6, AVUI-WID-017.
// Key-stable cursor/selection and scroll anchoring over a filtered/sorted
// index vector with O(visible rows) paint.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/data/regex_lite.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widgets/model_export.hpp>
#include <avui/widgets/virtualization.hpp>

namespace avui::widgets {

inline constexpr std::size_t kMaxListFilterBytes = 1024;
inline constexpr std::size_t kMaxListTypeaheadBytes = 128;
inline constexpr std::size_t kMaxListRenderedItemBytes = 64 * 1024;
inline constexpr std::size_t kMaxListIndexRows = 100'000;
inline constexpr std::size_t kMaxListIndexTextBytes = 16 * 1024 * 1024;
inline constexpr std::size_t kMaxListDiagnosticBytes = 4096;
inline constexpr std::size_t kMaxItemRendererNameBytes = 128;
inline constexpr std::size_t kMaxItemRenderers = 1024;

class ItemRendererRegistry {
  public:
    using Renderer = std::function<std::string(const nlohmann::json& record)>;

    bool add(std::string name, Renderer renderer, bool overwrite = false);
    const Renderer* lookup(std::string_view name) const;
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return renderers_.size(); }
    std::uint64_t rejected() const noexcept { return rejected_; }

  private:
    std::map<std::string, Renderer> renderers_;
    std::uint64_t rejected_ = 0;
};

enum class ListSelectionMode : std::uint8_t { None, Single, Multi };
enum class ListSortMode : std::uint8_t { None, Asc, Desc, Natural };
enum class ListFilterMode : std::uint8_t { Regex, Substring, Fuzzy };
enum class ListFilterCase : std::uint8_t { Smart, Sensitive, Insensitive };

class ListView final : public DataWidget {
  public:
    explicit ListView(WidgetConfig config);
    ListView(WidgetConfig config, data::KeyedListModel& model);
    ~ListView() override;

    Property<std::string>& selection_mode_property() { return selection_mode_; }
    Property<std::string>& sort_property() { return sort_; }
    Property<std::string>& filter_property() { return filter_; }
    Property<std::string>& filter_mode_property() { return filter_mode_; }
    Property<std::string>& filter_case_property() { return filter_case_; }
    Property<bool>& show_count_property() { return show_count_; }
    Property<std::string>& empty_text_property() { return empty_text_; }
    Property<std::string>& item_renderer_property() { return item_renderer_; }

    data::KeyedListModel& model() { return model_; }
    const data::KeyedListModel& model() const { return model_; }
    ListSelectionMode selection_mode() const { return selection_mode_value_; }
    void set_selection_mode(ListSelectionMode mode);
    ListSortMode sort_mode() const { return sort_value_; }
    void set_sort_mode(ListSortMode mode);
    const std::string& filter() const { return filter_.get(); }
    void set_filter(std::string value) { filter_.set(std::move(value)); }
    void clear_filter() { filter_.set(""); }
    void set_filter_mode(ListFilterMode mode);
    void set_filter_case(ListFilterCase mode);
    bool show_count() const { return show_count_.get(); }
    void set_show_count(bool value) { show_count_.set(value); }
    void set_empty_text(std::string value) {
        empty_text_.set(std::move(value));
    }
    void set_item_renderer(std::string value) {
        item_renderer_.set(std::move(value));
    }

    std::size_t visible_item_count() const { return indices_.size(); }
    const std::vector<std::size_t>& index_vector() const { return indices_; }
    const std::optional<nlohmann::json>& cursor_key() const {
        return cursor_.key();
    }
    const std::optional<nlohmann::json>& cursor_identity() const {
        return hidden_cursor_key_.has_value() ? hidden_cursor_key_
                                              : cursor_.key();
    }
    RowIndex cursor_row() const { return cursor_.row(); }
    const SelectionSet& selection() const { return selection_; }
    RowIndex scroll_row() const { return scroll_.row(); }
    const std::optional<nlohmann::json>& scroll_anchor() const {
        return scroll_.key();
    }
    const std::string& filter_error() const { return filter_error_; }
    VisibleRange visible_range() const;

    bool move_cursor(std::int64_t delta);
    bool move_cursor_edge(bool end);
    bool move_cursor_page(std::int64_t pages);
    bool toggle_selection();
    bool select_all();
    bool clear_selection();
    bool replace_selection(std::vector<nlohmann::json> keys);
    bool activate_cursor();
    bool click_row(RowIndex visible_row);
    void scroll_to(RowIndex row);
    bool scroll_to_anchor(const nlohmann::json& key);
    bool scroll_rows(std::int64_t delta);
    bool type_ahead(std::string text);

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    std::vector<std::string> style_parts() const override {
        return {"cursor", "selected", "match", "count", "eviction"};
    }
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter& painter) const override;
    void on_enter_presentation_state(PresentationState state) override;

  private:
    ListView(WidgetConfig config,
             std::shared_ptr<data::KeyedListModel> owned_model);
    static WidgetConfig list_config(WidgetConfig config);
    static std::string mode_name(ListSelectionMode mode);
    static std::string mode_name(ListSortMode mode);
    static std::string mode_name(ListFilterMode mode);
    static std::string mode_name(ListFilterCase mode);

    nlohmann::json key_at(RowIndex row) const;
    std::optional<RowIndex> find_visible_key(const nlohmann::json& key) const;
    const nlohmann::json& record_at(RowIndex row) const;
    std::string render_record(const nlohmann::json& record,
                              std::string* error = nullptr) const;
    std::string default_record_text(const nlohmann::json& record) const;
    bool case_sensitive() const;
    bool record_matches(std::string_view text,
                        const data::BudgetRegex* regex,
                        std::string* error = nullptr) const;
    void rebuild_index(bool announce_filter = false);
    void reconcile_identity();
    bool at_tail() const;
    void note_scrolled();
    void keep_cursor_visible();
    void announce_selection();
    void announce_filter();
    void note_model_change(data::Model& model);
    void reset_typeahead();

    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    std::shared_ptr<data::KeyedListModel> owned_model_;
    data::KeyedListModel& model_;
    std::uint64_t model_subscription_ = 0;
    std::vector<std::size_t> indices_;
    KeyedCursor cursor_;
    std::optional<nlohmann::json> hidden_cursor_key_;
    KeyedScrollAnchor scroll_;
    EvictionMarker eviction_marker_;
    std::uint64_t seen_dropped_ = 0;
    bool pre_update_at_tail_ = false;
    SelectionSet selection_;

    Property<std::string> selection_mode_;
    Property<std::string> sort_;
    Property<std::string> filter_;
    Property<std::string> filter_mode_;
    Property<std::string> filter_case_;
    Property<bool> show_count_;
    Property<std::string> empty_text_;
    Property<std::string> item_renderer_;
    ListSelectionMode selection_mode_value_ = ListSelectionMode::Single;
    ListSortMode sort_value_ = ListSortMode::None;
    ListFilterMode filter_mode_value_ = ListFilterMode::Substring;
    ListFilterCase filter_case_value_ = ListFilterCase::Smart;
    std::string filter_error_;
    bool renderer_failed_ = false;
    mutable std::uint64_t truncated_filter_inputs_ = 0;
    mutable std::uint64_t truncated_empty_text_inputs_ = 0;
    mutable std::uint64_t truncated_typeahead_inputs_ = 0;
    mutable std::uint64_t truncated_rendered_items_ = 0;
    mutable std::uint64_t typeahead_resets_ = 0;
    mutable std::uint64_t renderer_failures_ = 0;
    mutable std::uint64_t index_rejections_ = 0;
    mutable std::uint64_t truncated_diagnostics_ = 0;

    std::string typeahead_;
    std::optional<Scheduler::TimerId> typeahead_timer_;
    Scheduler* scheduler_ = nullptr;
    ItemRendererRegistry* renderers_ = nullptr;
    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    WidgetExportController export_controller_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
