// Table (`table`) — file 05 §6.2.7, AVUI-WID-020/021.
// Stable-key tabular interaction over a TableModel or a LazyTableModel
// (§6.4.2). Filtering and sorting produce a separate index vector;
// painting materializes viewport cells only.
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/data/regex_lite.hpp>
#include <avui/events/router.hpp>
#include <avui/layout/units.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widgets/model_export.hpp>
#include <avui/widgets/virtualization.hpp>

namespace avui::widgets {

class ItemRendererRegistry;

enum class TableSelectionMode : std::uint8_t {
    None,
    Row,
    MultiRow,
    Cell,
};

enum class TableSortDirection : std::uint8_t { Asc, Desc };
enum class TableNulls : std::uint8_t { First, Last };
enum class TableFilterMode : std::uint8_t { Substring, Regex };
enum class TableExtraCellPolicy : std::uint8_t { Ignore, Surface };

struct TableSortDescriptor {
    std::string column;
    TableSortDirection direction = TableSortDirection::Asc;
    TableNulls nulls = TableNulls::Last;
};

// Typed widget-facing column metadata. `key` is stable across reorder and
// width changes. The model's ColumnMeta supplies defaults; applications may
// replace the list before or after mounting.
struct TableColumnSpec {
    std::string key;
    std::string header;
    std::string type = "any";
    layout::Length width = layout::Length::auto_();
    std::int32_t min_width = 1;
    std::int32_t max_width = 4096;
    bool hidden = false;
    bool sortable = true;
    bool filterable = true;
    std::string missing_text = "\xE2\x80\x94"; // U+2014 em dash
    // Registered ItemRendererRegistry name. It receives a bounded object
    // containing {record,column,value}; no declarative callable is accepted.
    std::string cell_renderer;
};

enum class TablePredicateOp : std::uint8_t {
    Equal,
    NotEqual,
    Less,
    LessEqual,
    Greater,
    GreaterEqual,
    Contains,
    IsNull,
};

// Restricted conditional style rule — data comparison only, never eval.
struct TableConditionalStyle {
    std::string column;
    TablePredicateOp op = TablePredicateOp::Equal;
    nlohmann::json value;
    Style style;
};

struct TableCellKey {
    nlohmann::json row;
    std::string column;

    bool operator<(const TableCellKey& other) const {
        if (row < other.row) {
            return true;
        }
        if (other.row < row) {
            return false;
        }
        return column < other.column;
    }
    bool operator==(const TableCellKey& other) const {
        return row == other.row && column == other.column;
    }
};

// Built-in keyed lazy row source (file 05 §6.4.2, AVUI-WID-028/030): rows
// and stable keys are computed on demand from user callbacks and never
// stored, so a stock Table can present a million-row provider with
// viewport-bounded materialization. Rows materialized through
// record_at() are accounted per frame.
class LazyTableModel final : public data::RecordModel,
                            public data::KeySource {
  public:
    static constexpr std::uint64_t kMaxRowCount = 0xFFFF'FFFFULL;

    using RowAt = std::function<nlohmann::json(std::size_t row)>;
    using KeyAt = std::function<nlohmann::json(std::size_t row)>;
    using FindKey =
        std::function<std::optional<std::size_t>(const nlohmann::json&)>;

    LazyTableModel(std::string id,
                   std::string row_key,
                   std::vector<data::ColumnMeta> columns,
                   std::uint64_t row_count,
                   RowAt row_at,
                   KeyAt key_at,
                   FindKey find_key = nullptr);

    const std::string& declared_key() const override { return row_key_; }
    const std::vector<data::ColumnMeta>& columns() const {
        return columns_;
    }

    std::uint64_t row_count() const { return row_count_; }
    void set_row_count(std::uint64_t row_count);

    // Materialize one row (std::out_of_range outside [0, row_count()); user
    // callback exceptions propagate). Counted in materialized_total() and
    // the current frame set.
    nlohmann::json record_at(std::size_t row) const;
    // Pure stable key (no materialization accounting).
    // std::out_of_range outside range; ModelError when the callback yields
    // a non-scalar key.
    nlohmann::json key_at(std::size_t row) const;
    bool has_find_key() const { return find_key_ != nullptr; }
    // Row of `key`: the find_key callback when supplied, otherwise a linear
    // key_at scan. Pure.
    std::optional<std::size_t> find_key(const nlohmann::json& key) const;
    bool contains_key(const nlohmann::json& key) const override;

    data::MergeOutcome apply_merge(const nlohmann::json& batch,
                                   data::MergePolicy policy) override;
    std::uint64_t malformed_count() const override { return 0; }
    std::uint64_t key_collisions() const override { return 0; }

    // Materialization accounting (mirrors the million_rows contract):
    // distinct rows realized since the last begin_frame(), and the
    // saturating total since construction.
    void begin_frame() const;
    std::size_t frame_materialized() const;
    std::uint64_t materialized_total() const;

    nlohmann::json to_json() const override;

  private:
    std::string row_key_;
    std::vector<data::ColumnMeta> columns_;
    std::uint64_t row_count_ = 0;
    RowAt row_at_;
    KeyAt key_at_;
    FindKey find_key_;

    mutable std::uint64_t materialized_total_ = 0;
    mutable std::set<std::size_t> frame_rows_;
};

class Table final : public DataWidget {
  public:
    static constexpr std::size_t kDefaultAutoSampleBound = 1000;
    static constexpr std::uint64_t kRegexRowBudget = 50'000;
    static constexpr std::int64_t kDefaultSortTimeoutMs = 30000;

    struct SortCounters {
        std::uint64_t submitted = 0;
        std::uint64_t rejected = 0;
        std::uint64_t completed = 0;
        std::uint64_t queue_rejected = 0;
        std::uint64_t timed_out = 0;
        std::uint64_t late_discarded = 0;
    };

    explicit Table(WidgetConfig config);
    Table(WidgetConfig config, data::TableModel& model);
    Table(WidgetConfig config, LazyTableModel& model);
    ~Table() override;

    Property<bool>& header_property() { return header_; }
    Property<bool>& grid_property() { return grid_; }
    Property<bool>& zebra_property() { return zebra_; }
    Property<std::string>& selection_mode_property() { return selection_mode_; }
    Property<std::string>& filter_property() { return filter_; }
    Property<std::string>& filter_mode_property() { return filter_mode_; }
    Property<std::int64_t>& pin_columns_property() { return pin_columns_; }
    Property<bool>& show_counts_property() { return show_counts_; }
    Property<std::string>& row_renderer_property() { return row_renderer_; }
    Property<std::string>& extra_cells_property() { return extra_cells_; }

    // The eager backing model. Throws WidgetError when the table is backed
    // by a lazy model (use lazy_model()).
    data::TableModel& model();
    const data::TableModel& model() const;
    LazyTableModel* lazy_model() const { return lazy_model_; }

    const std::vector<TableColumnSpec>& columns() const { return columns_; }
    void set_columns(std::vector<TableColumnSpec> columns);
    const std::vector<TableSortDescriptor>& sorting() const { return sorting_; }
    bool set_sort(std::vector<TableSortDescriptor> sorting,
                  bool announce = true);
    // Runtime-only worker override for deterministic embeddings/tests. The
    // shared bounded default is selected on mount when this is null.
    void set_sort_executor(std::shared_ptr<ThreadExecutor> executor);
    void set_sort_timeout_ms(std::int64_t timeout_ms);
    SortCounters sort_counters() const;
    bool cycle_sort(std::string_view column, bool multi = false);

    const std::map<std::string, std::string>& column_filters() const {
        return column_filters_;
    }
    // Declarative `filter` is a string (global filter) or an object mapping
    // columns to filters. Assignment replaces the other shape as one
    // binding-level change.
    nlohmann::json binding_filter_value() const;
    bool assign_binding_filter(const nlohmann::json& value, std::string& error);
    std::uint64_t add_binding_filter_observer(std::function<void()> observer);
    bool remove_binding_filter_observer(std::uint64_t id);
    bool set_column_filter(std::string column, std::string pattern);
    void clear_column_filters();
    void set_filter(std::string pattern) { filter_.set(std::move(pattern)); }
    void set_filter_mode(TableFilterMode mode);
    const std::string& filter_error() const { return filter_error_; }
    const std::string& sort_error() const { return sort_error_; }

    TableSelectionMode selection_mode() const { return selection_mode_value_; }
    void set_selection_mode(TableSelectionMode mode);
    const SelectionSet& row_selection() const { return row_selection_; }
    const std::set<TableCellKey>& cell_selection() const {
        return cell_selection_;
    }
    const std::optional<nlohmann::json>& cursor_key() const {
        return cursor_.key();
    }
    std::optional<nlohmann::json> cursor_identity() const;
    RowIndex cursor_row() const { return cursor_.row(); }
    const std::string& cursor_column() const { return cursor_column_; }
    RowIndex scroll_row() const { return scroll_.row(); }
    const std::optional<nlohmann::json>& scroll_anchor() const {
        return scroll_.key();
    }
    std::int32_t horizontal_scroll() const { return horizontal_scroll_; }

    std::size_t visible_row_count() const { return indices_.size(); }
    const std::vector<std::size_t>& index_vector() const { return indices_; }
    const std::map<std::string, std::int32_t>& resolved_widths() const {
        return resolved_widths_;
    }
    std::size_t sampled_row_count() const { return sampled_row_count_; }
    VisibleRange visible_range() const;

    bool move_cursor(std::int64_t dx, std::int64_t dy);
    bool move_cursor_page(std::int64_t pages);
    bool move_cursor_edge(bool row_axis, bool end);
    bool toggle_selection();
    bool select_all();
    bool clear_selection();
    bool replace_row_selection(std::vector<nlohmann::json> rows);
    bool replace_cell_selection(std::vector<TableCellKey> cells);
    bool activate_cursor();
    bool click_cell(RowIndex row, std::string_view column);
    void scroll_to(RowIndex row, std::int32_t column = 0);
    bool scroll_to_anchor(const nlohmann::json& key,
                          std::int32_t column = 0);
    bool scroll_rows(std::int64_t delta);
    bool scroll_columns(std::int64_t delta_cells);

    bool resize_column(std::string_view column, std::int32_t width);
    bool request_autowidth(std::optional<std::string> column = std::nullopt);
    void set_auto_sample_bound(std::size_t value);
    void set_conditional_styles(std::vector<TableConditionalStyle> rules);

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    std::vector<std::string> style_parts() const override {
        return {"header",  "cursor-row", "selected", "zebra",
                "sort-badge", "cell-error", "eviction"};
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
    Table(WidgetConfig config, std::shared_ptr<data::TableModel> owned_model);
    Table(WidgetConfig config, data::RecordModel& model,
          data::TableModel* eager_model, LazyTableModel* lazy_model);
    struct CompiledFilter {
        std::string column; // empty = global over all filterable cells
        bool negate = false;
        std::string literal;
        std::optional<data::BudgetRegex> regex;
    };

    struct PaintedColumn {
        std::size_t index = 0;
        std::int32_t x = 0;
        std::int32_t width = 0;
        Rect clip;
        bool pinned = false;
    };

    static WidgetConfig table_config(WidgetConfig config);
    static std::string selection_name(TableSelectionMode mode);
    static std::string filter_name(TableFilterMode mode);

    const data::BufferedRecord& buffered_at(RowIndex row) const;
    nlohmann::json record_at(RowIndex row) const;
    nlohmann::json key_at(RowIndex row) const;
    std::optional<RowIndex> find_visible_key(const nlohmann::json& key) const;
    bool contains_row_key(const nlohmann::json& key) const;
    // Model-kind seams: `model_` may be a TableModel (eager) or a
    // LazyTableModel; these resolve the kind so eager paths stay untouched.
    const std::vector<data::ColumnMeta>& model_columns() const;
    std::uint64_t model_row_count() const;
    std::uint64_t model_dropped() const;
    bool model_contains_key(const nlohmann::json& key) const;
    std::vector<std::size_t> visible_column_indices() const;
    std::optional<std::size_t> find_column(std::string_view key) const;
    std::optional<std::size_t> find_visible_column(std::string_view key) const;

    std::string format_cell(const nlohmann::json& record,
                            const TableColumnSpec& column, bool& error) const;
    std::string default_cell_text(const nlohmann::json& value,
                                  const TableColumnSpec& column,
                                  bool& error) const;
    std::string render_row(const nlohmann::json& record, bool& error) const;
    bool conditional_match(const TableConditionalStyle& rule,
                           const nlohmann::json* value) const;

    bool compile_filters(std::vector<CompiledFilter>& out);
    bool row_matches(const nlohmann::json& record,
                     const std::vector<CompiledFilter>& filters,
                     bool& budget_exceeded) const;
    void rebuild_index(bool announce_filter = false,
                       bool announce_sort = false);
    int compare_rows(std::size_t left, std::size_t right) const;
    bool submit_sort(std::uint64_t generation, bool announce_sort);
    void finish_sorted_index(std::uint64_t generation,
                             std::vector<std::size_t> candidate,
                             bool announce_sort, std::string error = {});
    void on_sort_timeout(std::uint64_t generation);
    void reconcile_identity();
    bool at_tail() const;
    void note_scrolled();
    void keep_cursor_visible();

    void resolve_widths(bool force_sample);
    std::int32_t intrinsic_column_width(std::size_t column,
                                        const std::vector<RowIndex>& sample);
    std::vector<RowIndex> autowidth_sample() const;
    std::vector<PaintedColumn> painted_columns() const;
    void note_visible_overflow();
    void schedule_overflow_autowidth();
    std::int32_t rows_origin_y() const;
    std::int32_t rows_height() const;

    void announce_selection();
    void announce_filter();
    void announce_sort();
    void notify_binding_filter_observers();
    void note_model_change(data::Model& model);
    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    std::shared_ptr<data::TableModel> owned_model_;
    data::RecordModel* model_ = nullptr;
    data::TableModel* eager_model_ = nullptr;
    LazyTableModel* lazy_model_ = nullptr;
    std::uint64_t model_subscription_ = 0;
    std::vector<TableColumnSpec> columns_;
    std::vector<std::size_t> indices_;
    std::vector<TableSortDescriptor> sorting_;
    std::map<std::string, std::string> column_filters_;
    std::map<std::uint64_t, std::function<void()>> binding_filter_observers_;
    std::uint64_t next_binding_filter_observer_ = 1;
    bool assigning_binding_filter_ = false;
    bool binding_filter_columns_shape_ = false;
    std::vector<TableConditionalStyle> conditional_styles_;

    KeyedCursor cursor_;
    std::optional<nlohmann::json> hidden_cursor_key_;
    KeyedScrollAnchor scroll_;
    EvictionMarker eviction_marker_;
    std::uint64_t seen_dropped_ = 0;
    bool pre_update_at_tail_ = false;
    SelectionSet row_selection_;
    std::set<TableCellKey> cell_selection_;
    std::string cursor_column_;

    Property<bool> header_;
    Property<bool> grid_;
    Property<bool> zebra_;
    Property<std::string> selection_mode_;
    Property<std::string> filter_;
    Property<std::string> filter_mode_;
    Property<std::int64_t> pin_columns_;
    Property<bool> show_counts_;
    Property<std::string> row_renderer_;
    Property<std::string> extra_cells_;

    TableSelectionMode selection_mode_value_ = TableSelectionMode::Row;
    TableFilterMode filter_mode_value_ = TableFilterMode::Substring;
    TableExtraCellPolicy extra_cells_value_ = TableExtraCellPolicy::Ignore;
    std::string filter_error_;
    std::string sort_error_;
    bool renderer_configuration_error_ = false;
    bool sorting_active_ = false;
    std::uint64_t sort_generation_ = 0;
    std::optional<std::pair<std::uint64_t, std::string>> pending_sort_command_;

    std::map<std::string, std::int32_t> resolved_widths_;
    std::map<std::string, std::int32_t> manual_widths_;
    std::size_t auto_sample_bound_ = kDefaultAutoSampleBound;
    std::size_t sampled_row_count_ = 0;
    std::int32_t resolved_for_width_ = -1;
    std::int32_t horizontal_scroll_ = 0;
    bool widths_dirty_ = true;
    bool overflow_recompute_pending_ = false;

    std::optional<std::size_t> resizing_column_;
    std::int32_t resize_start_x_ = 0;
    std::int32_t resize_start_width_ = 0;

    Scheduler* scheduler_ = nullptr;
    std::shared_ptr<ThreadExecutor> sort_executor_;
    std::int64_t sort_timeout_ms_ = kDefaultSortTimeoutMs;
    std::optional<Scheduler::TimerId> sort_timeout_timer_;
    SortCounters sort_counters_;
    std::shared_ptr<std::atomic<std::uint64_t>> sort_queue_rejected_ =
        std::make_shared<std::atomic<std::uint64_t>>(0);
    std::optional<Scheduler::TimerId> overflow_timer_;
    ItemRendererRegistry* renderers_ = nullptr;
    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    WidgetExportController export_controller_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
