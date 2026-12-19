// Table implementation — file 05 §6.2.7 (AVUI-WID-020/021).
#include <avui/widgets/table.hpp>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <limits>
#include <numeric>
#include <queue>
#include <stdexcept>
#include <utility>

#include <avui/layout/distribute.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxFilterBytes = 1024;
constexpr std::size_t kMaxRendererBytes = 64 * 1024;
constexpr std::size_t kRegexProbeBound = 256;
constexpr std::int64_t kOverflowDebounceMs = 120;
constexpr std::int32_t kOverflowSlack = 2;
constexpr const char* kCellErrorGlyph = "!";
constexpr std::size_t kTableSortWorkerQueue = 64;

struct SortSnapshotRow {
    std::size_t index = 0;
    std::vector<nlohmann::json> values;
};

std::shared_ptr<ThreadExecutor> default_table_sort_executor() {
    static std::weak_ptr<ThreadExecutor> weak;
    std::shared_ptr<ThreadExecutor> shared = weak.lock();
    if (!shared) {
        // Sorting is CPU-heavy but independently ordered per table. One
        // shared worker keeps it off the writer without oversubscribing the
        // process; submissions remain bounded and non-blocking.
        shared = std::make_shared<ThreadExecutor>(1, kTableSortWorkerQueue);
        weak = shared;
    }
    return shared;
}

int compare_sort_values(const nlohmann::json& left, const nlohmann::json& right,
                        const TableSortDescriptor& descriptor) {
    const bool left_null = left.is_null();
    const bool right_null = right.is_null();
    if (left_null || right_null) {
        if (left_null != right_null) {
            const int order = descriptor.nulls == TableNulls::First ? -1 : 1;
            return left_null ? order : -order;
        }
        return 0;
    }

    int order = 0;
    if (left.is_number() && right.is_number()) {
        const double first = left.get<double>();
        const double second = right.get<double>();
        order = first < second ? -1 : first > second ? 1 : 0;
    } else if (left.is_string() && right.is_string()) {
        const std::string& first = left.get_ref<const std::string&>();
        const std::string& second = right.get_ref<const std::string&>();
        order = first < second ? -1 : first > second ? 1 : 0;
    } else if (left.is_boolean() && right.is_boolean()) {
        const bool first = left.get<bool>();
        const bool second = right.get<bool>();
        order = first == second ? 0 : first ? 1 : -1;
    } else {
        const std::string first = left.dump();
        const std::string second = right.dump();
        order = first < second ? -1 : first > second ? 1 : 0;
    }
    return descriptor.direction == TableSortDirection::Desc ? -order : order;
}

int compare_sort_rows(const SortSnapshotRow& left, const SortSnapshotRow& right,
                      const std::vector<TableSortDescriptor>& sorting) {
    for (std::size_t index = 0; index < sorting.size(); ++index) {
        const int order = compare_sort_values(
            left.values[index], right.values[index], sorting[index]);
        if (order != 0) {
            return order;
        }
    }
    return 0;
}

std::string safe_line(std::string_view value, std::size_t max_bytes) {
    std::string out = text::sanitize(value);
    std::replace(out.begin(), out.end(), '\n', ' ');
    if (out.size() <= max_bytes) {
        return out;
    }
    std::size_t end = 0;
    for (const text::GraphemeCluster& cluster : text::grapheme_clusters(out)) {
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

layout::Length model_width(std::string_view policy) {
    if (policy.empty() || policy == "auto") {
        return layout::Length::auto_();
    }
    if (policy.size() > 7 && policy.substr(0, 6) == "fixed(" &&
        policy.back() == ')') {
        return layout::parse_length(
            "cells(" + std::string(policy.substr(6, policy.size() - 7)) + ")");
    }
    return layout::parse_length(policy);
}

bool renderer_name_valid(std::string_view value) {
    return value.empty() || commands::valid_command_id(value);
}

std::string command_error(std::string_view action, std::string_view detail) {
    return "table." + std::string(action) + ": " + std::string(detail);
}

nlohmann::json sort_to_json(const std::vector<TableSortDescriptor>& sorting) {
    nlohmann::json out = nlohmann::json::array();
    for (const TableSortDescriptor& descriptor : sorting) {
        out.push_back({
            {"column", descriptor.column},
            {"direction",
             descriptor.direction == TableSortDirection::Asc ? "asc" : "desc"},
            {"nulls", descriptor.nulls == TableNulls::First ? "first" : "last"},
        });
    }
    return out;
}

std::vector<RowIndex> uniform_sample(std::size_t count, std::size_t bound) {
    std::vector<RowIndex> out;
    if (count == 0 || bound == 0) {
        return out;
    }
    const std::size_t selected = std::min(count, bound);
    out.reserve(selected);
    if (selected == count) {
        for (std::size_t row = 0; row < count; ++row) {
            out.push_back(static_cast<RowIndex>(row));
        }
        return out;
    }
    if (selected == 1) {
        out.push_back(0);
        return out;
    }
    for (std::size_t sample = 0; sample < selected; ++sample) {
        const std::size_t row = (sample * (count - 1)) / (selected - 1);
        out.push_back(static_cast<RowIndex>(row));
    }
    return out;
}

} // namespace

LazyTableModel::LazyTableModel(std::string id,
                              std::string row_key,
                              std::vector<data::ColumnMeta> columns,
                              std::uint64_t row_count,
                              RowAt row_at,
                              KeyAt key_at,
                              FindKey find_key)
    : RecordModel(data::ModelKind::Table, std::move(id)),
      row_key_(std::move(row_key)),
      columns_(std::move(columns)),
      row_count_(row_count),
      row_at_(std::move(row_at)),
      key_at_(std::move(key_at)),
      find_key_(std::move(find_key)) {
    if (row_key_.empty()) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': a declared row key is required");
    }
    if (columns_.empty() || columns_.size() > 256) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': expected 1..256 columns");
    }
    std::set<std::string> names;
    for (const data::ColumnMeta& column : columns_) {
        if (!names.insert(column.name).second) {
            throw data::ModelError("lazy table '" + Model::id() +
                                   "': duplicate column '" + column.name +
                                   "'");
        }
    }
    bool key_column = false;
    for (const data::ColumnMeta& column : columns_) {
        if (column.name == row_key_) {
            key_column = true;
            break;
        }
    }
    if (!key_column) {
        throw data::ModelError("lazy table '" + Model::id() + "': row key '" +
                              row_key_ +
                              "' has no matching column declaration");
    }
    if (row_count_ > kMaxRowCount) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': row count exceeds the 32-bit "
                              "virtualization domain");
    }
    if (row_at_ == nullptr || key_at_ == nullptr) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': row_at and key_at callbacks are required");
    }
}

void LazyTableModel::set_row_count(std::uint64_t row_count) {
    if (row_count > kMaxRowCount) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': row count exceeds the 32-bit "
                              "virtualization domain");
    }
    if (row_count == row_count_) {
        return;
    }
    row_count_ = row_count;
    notify_change();
}

nlohmann::json LazyTableModel::record_at(std::size_t row) const {
    if (row >= row_count_) {
        throw std::out_of_range("lazy table '" + Model::id() + "': row " +
                               std::to_string(row) +
                               " is outside the declared row count");
    }
    nlohmann::json record = row_at_(row);
    if (materialized_total_ !=
        std::numeric_limits<std::uint64_t>::max()) {
        ++materialized_total_;
    }
    frame_rows_.insert(row);
    return record;
}

nlohmann::json LazyTableModel::key_at(std::size_t row) const {
    if (row >= row_count_) {
        throw std::out_of_range("lazy table '" + Model::id() + "': row " +
                               std::to_string(row) +
                               " is outside the declared row count");
    }
    const nlohmann::json key = key_at_(row);
    if (key.is_null() || key.is_object() || key.is_array() ||
        key.is_discarded() ||
        (key.is_number_float() && !std::isfinite(key.get<double>()))) {
        throw data::ModelError("lazy table '" + Model::id() +
                              "': key_at must return a non-null finite "
                              "JSON scalar");
    }
    return key;
}

std::optional<std::size_t>
LazyTableModel::find_key(const nlohmann::json& key) const {
    if (find_key_ != nullptr) {
        return find_key_(key);
    }
    for (std::size_t row = 0; row < row_count_; ++row) {
        if (key_at(row) == key) {
            return row;
        }
    }
    return std::nullopt;
}

bool LazyTableModel::contains_key(const nlohmann::json& key) const {
    const std::optional<std::size_t> found = find_key(key);
    return found.has_value() && *found < row_count_;
}

data::MergeOutcome
LazyTableModel::apply_merge(const nlohmann::json&,
                            data::MergePolicy) {
    data::MergeOutcome outcome;
    outcome.error = "lazy table model does not accept merges";
    return outcome;
}

void LazyTableModel::begin_frame() const {
    frame_rows_.clear();
}

std::size_t LazyTableModel::frame_materialized() const {
    return frame_rows_.size();
}

std::uint64_t LazyTableModel::materialized_total() const {
    return materialized_total_;
}

nlohmann::json LazyTableModel::to_json() const {
    nlohmann::json columns = nlohmann::json::array();
    for (const data::ColumnMeta& column : columns_) {
        columns.push_back(column.to_json());
    }
    return nlohmann::json{{"key", row_key_},
                          {"columns", std::move(columns)},
                          {"row_count", row_count_},
                          {"materialized", materialized_total_}};
}

WidgetConfig Table::table_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "Table";
    }
    if (config.style_role.empty()) {
        config.style_role = "table";
    }
    config.focusable = true;
    return config;
}

Table::Table(WidgetConfig config)
    : Table(config,
            std::make_shared<data::TableModel>(
                (config.id.empty() ? "table" : config.id) + ".model", "id",
                std::vector<data::ColumnMeta>{
                    {"id", "string", "auto", true, true}})) {}

Table::Table(WidgetConfig config, std::shared_ptr<data::TableModel> owned_model)
    : Table(std::move(config), *owned_model) {
    owned_model_ = std::move(owned_model);
}

Table::Table(WidgetConfig config, data::TableModel& model)
    : Table(std::move(config), model, &model, nullptr) {}

Table::Table(WidgetConfig config, LazyTableModel& model)
    : Table(std::move(config), model, nullptr, &model) {}

Table::Table(WidgetConfig config, data::RecordModel& model,
             data::TableModel* eager_model, LazyTableModel* lazy_model)
    : DataWidget(table_config(std::move(config))), owned_model_(),
      model_(&model), eager_model_(eager_model), lazy_model_(lazy_model),
      header_(&properties(), "header",
              [] {
                  PropertyDeclaration<bool> declaration;
                  declaration.initial = true;
                  declaration.invalidation = InvalidationClass::Measure;
                  declaration.config_eligible = true;
                  return declaration;
              }()),
      grid_(&properties(), "grid",
            [] {
                PropertyDeclaration<bool> declaration;
                declaration.invalidation = InvalidationClass::Measure;
                declaration.config_eligible = true;
                return declaration;
            }()),
      zebra_(&properties(), "zebra",
             [] {
                 PropertyDeclaration<bool> declaration;
                 declaration.invalidation = InvalidationClass::Paint;
                 declaration.config_eligible = true;
                 return declaration;
             }()),
      selection_mode_(&properties(), "selection",
                      [] {
                          PropertyDeclaration<std::string> declaration;
                          declaration.initial = "row";
                          declaration.invalidation =
                              InvalidationClass::Semantics;
                          declaration.normalize = [](const std::string& value) {
                              if (value != "none" && value != "row" &&
                                  value != "multi_row" && value != "cell") {
                                  throw PropertyError(
                                      "table.selection: expected none, row, "
                                      "multi_row, or cell");
                              }
                              return value;
                          };
                          declaration.config_eligible = true;
                          return declaration;
                      }()),
      filter_(&properties(), "filter",
              [] {
                  PropertyDeclaration<std::string> declaration;
                  declaration.invalidation = InvalidationClass::Measure;
                  declaration.normalize = [](const std::string& value) {
                      return safe_line(value, kMaxFilterBytes);
                  };
                  declaration.config_eligible = true;
                  return declaration;
              }()),
      filter_mode_(
          &properties(), "filter_mode",
          [] {
              PropertyDeclaration<std::string> declaration;
              declaration.initial = "substring";
              declaration.invalidation = InvalidationClass::Measure;
              declaration.normalize = [](const std::string& value) {
                  if (value != "substring" && value != "regex") {
                      throw PropertyError(
                          "table.filter_mode: expected substring or regex");
                  }
                  return value;
              };
              declaration.config_eligible = true;
              return declaration;
          }()),
      pin_columns_(
          &properties(), "pin_columns",
          [] {
              PropertyDeclaration<std::int64_t> declaration;
              declaration.invalidation = InvalidationClass::Arrange;
              declaration.normalize = [](std::int64_t value) {
                  if (value < 0 || value > 4096) {
                      throw PropertyError(
                          "table.pin_columns: expected an integer in [0,4096]");
                  }
                  return value;
              };
              declaration.config_eligible = true;
              return declaration;
          }()),
      show_counts_(&properties(), "show_counts",
                   [] {
                       PropertyDeclaration<bool> declaration;
                       declaration.invalidation = InvalidationClass::Measure;
                       declaration.config_eligible = true;
                       return declaration;
                   }()),
      row_renderer_(&properties(), "row_renderer",
                    [] {
                        PropertyDeclaration<std::string> declaration;
                        declaration.invalidation = InvalidationClass::Measure;
                        declaration.normalize = [](const std::string& value) {
                            if (!renderer_name_valid(value)) {
                                throw PropertyError(
                                    "table.row_renderer: expected a "
                                    "registered namespaced renderer");
                            }
                            return value;
                        };
                        declaration.config_eligible = true;
                        return declaration;
                    }()),
      extra_cells_(&properties(), "extra_cells", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "ignore";
          declaration.invalidation = InvalidationClass::Paint;
          declaration.normalize = [](const std::string& value) {
              if (value != "ignore" && value != "surface") {
                  throw PropertyError(
                      "table.extra_cells: expected ignore or surface");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("cursor", {"none", "present"}, "none");
    declare_interaction_dimension("selected", {"none", "some"}, "none");
    declare_interaction_dimension("sorting", {"idle", "active"}, "idle");
    declare_persistence_field(PersistenceField{
        "columns", "column-widths", "auto", Sensitivity::Public, {}});
    declare_persistence_field(PersistenceField{"column_order",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Public,
                                               {}});
    declare_persistence_field(PersistenceField{
        "sort", "array", nlohmann::json::array(), Sensitivity::Public, {}});
    declare_persistence_field(PersistenceField{"selection_keys",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Public,
                                               {}});

    std::vector<TableColumnSpec> initial;
    initial.reserve(model_columns().size());
    for (const data::ColumnMeta& meta : model_columns()) {
        TableColumnSpec column;
        column.key = meta.name;
        column.header = meta.header.empty() ? meta.name : meta.header;
        column.type = meta.type;
        column.sortable = meta.sortable;
        column.filterable = meta.filterable;
        column.hidden = meta.hidden;
        try {
            column.width = model_width(meta.width_policy);
        } catch (const layout::UnitError&) {
            column.width = layout::Length::auto_();
        }
        initial.push_back(std::move(column));
    }
    set_columns(std::move(initial));

    selection_mode_.add_observer(
        [this](const std::string&, const std::string& value) {
            selection_mode_value_ = value == "none" ? TableSelectionMode::None
                                    : value == "multi_row"
                                        ? TableSelectionMode::MultiRow
                                    : value == "cell" ? TableSelectionMode::Cell
                                                      : TableSelectionMode::Row;
            if (selection_mode_value_ == TableSelectionMode::None) {
                clear_selection();
            } else if (selection_mode_value_ == TableSelectionMode::Cell) {
                if (!row_selection_.empty()) {
                    row_selection_.clear();
                    announce_selection();
                }
            } else {
                if (!cell_selection_.empty()) {
                    cell_selection_.clear();
                    announce_selection();
                }
                if (selection_mode_value_ == TableSelectionMode::Row &&
                    row_selection_.size() > 1) {
                    const auto keys = row_selection_.keys();
                    row_selection_.clear();
                    row_selection_.select(keys.front());
                    announce_selection();
                }
            }
        });
    filter_.add_observer([this](const std::string&, const std::string&) {
        if (assigning_binding_filter_) {
            return;
        }
        binding_filter_columns_shape_ = false;
        rebuild_index(true, false);
        notify_binding_filter_observers();
    });
    filter_mode_.add_observer(
        [this](const std::string&, const std::string& value) {
            filter_mode_value_ = value == "regex" ? TableFilterMode::Regex
                                                  : TableFilterMode::Substring;
            rebuild_index(true, false);
        });
    header_.add_observer(
        [this](const bool&, const bool&) { keep_cursor_visible(); });
    grid_.add_observer([this](const bool&, const bool&) {
        widths_dirty_ = true;
        keep_cursor_visible();
    });
    show_counts_.add_observer(
        [this](const bool&, const bool&) { keep_cursor_visible(); });
    pin_columns_.add_observer([this](const std::int64_t&, const std::int64_t&) {
        keep_cursor_visible();
    });
    row_renderer_.add_observer([this](const std::string&, const std::string&) {
        widths_dirty_ = true;
        rebuild_index(false, false);
    });
    extra_cells_.add_observer([this](const std::string&,
                                     const std::string& value) {
        extra_cells_value_ = value == "surface" ? TableExtraCellPolicy::Surface
                                                : TableExtraCellPolicy::Ignore;
    });

    model_subscription_ = model_->subscribe(
        [this](data::Model& changed) { note_model_change(changed); });
    seen_dropped_ = model_dropped();
    rebuild_index();
}

Table::~Table() {
    detach_runtime_services();
    if (model_subscription_ != 0) {
        model_->unsubscribe(model_subscription_);
    }
}

data::TableModel& Table::model() {
    if (eager_model_ == nullptr) {
        throw WidgetError("table.model: table is backed by a lazy model");
    }
    return *eager_model_;
}

const data::TableModel& Table::model() const {
    if (eager_model_ == nullptr) {
        throw WidgetError("table.model: table is backed by a lazy model");
    }
    return *eager_model_;
}

std::string Table::selection_name(TableSelectionMode mode) {
    switch (mode) {
    case TableSelectionMode::None:
        return "none";
    case TableSelectionMode::Row:
        return "row";
    case TableSelectionMode::MultiRow:
        return "multi_row";
    case TableSelectionMode::Cell:
        return "cell";
    }
    return "row";
}

std::string Table::filter_name(TableFilterMode mode) {
    return mode == TableFilterMode::Regex ? "regex" : "substring";
}

void Table::set_columns(std::vector<TableColumnSpec> columns) {
    if (columns.empty()) {
        throw WidgetError("table.columns: at least one column is required");
    }
    if (columns.size() > 256) {
        throw WidgetError("table.columns: maximum is 256 columns");
    }
    std::set<std::string> keys;
    for (TableColumnSpec& column : columns) {
        if (column.key.empty() || !keys.insert(column.key).second) {
            throw WidgetError(
                "table.columns: column keys must be non-empty and unique");
        }
        if (column.header.empty()) {
            column.header = column.key;
        }
        column.header = safe_line(column.header, 1024);
        column.missing_text = safe_line(column.missing_text, 256);
        column.min_width = std::clamp(column.min_width, 1, 4096);
        column.max_width = std::clamp(column.max_width, column.min_width, 4096);
        if (!renderer_name_valid(column.cell_renderer)) {
            throw WidgetError("table.columns: cell renderer for '" +
                              column.key + "' is not a namespaced name");
        }
    }
    const std::string old_cursor_column = cursor_column_;
    columns_ = std::move(columns);
    if (find_visible_column(old_cursor_column).has_value()) {
        cursor_column_ = old_cursor_column;
    } else {
        const auto visible = visible_column_indices();
        cursor_column_ =
            visible.empty() ? std::string() : columns_[visible.front()].key;
    }
    widths_dirty_ = true;
    rebuild_index();
}

void Table::set_selection_mode(TableSelectionMode mode) {
    selection_mode_.set(selection_name(mode));
}

void Table::set_filter_mode(TableFilterMode mode) {
    filter_mode_.set(filter_name(mode));
}

void Table::set_auto_sample_bound(std::size_t value) {
    if (value == 0 || value > 100'000) {
        throw WidgetError(
            "table.auto_sample_bound: expected an integer in [1,100000]");
    }
    if (auto_sample_bound_ == value) {
        return;
    }
    auto_sample_bound_ = value;
    widths_dirty_ = true;
    mark_invalidated(InvalidationClass::Measure);
}

void Table::set_conditional_styles(std::vector<TableConditionalStyle> rules) {
    if (rules.size() > 256) {
        throw WidgetError("table.conditional_styles: maximum is 256 rules");
    }
    for (const TableConditionalStyle& rule : rules) {
        if (!find_column(rule.column).has_value()) {
            throw WidgetError("table.conditional_styles: unknown column '" +
                              rule.column + "'");
        }
    }
    conditional_styles_ = std::move(rules);
    mark_invalidated(InvalidationClass::Paint);
}

std::optional<std::size_t> Table::find_column(std::string_view key) const {
    for (std::size_t index = 0; index < columns_.size(); ++index) {
        if (columns_[index].key == key) {
            return index;
        }
    }
    return std::nullopt;
}

std::vector<std::size_t> Table::visible_column_indices() const {
    std::vector<std::size_t> out;
    for (std::size_t index = 0; index < columns_.size(); ++index) {
        if (!columns_[index].hidden) {
            out.push_back(index);
        }
    }
    return out;
}

std::optional<std::size_t>
Table::find_visible_column(std::string_view key) const {
    const auto visible = visible_column_indices();
    for (std::size_t position = 0; position < visible.size(); ++position) {
        if (columns_[visible[position]].key == key) {
            return position;
        }
    }
    return std::nullopt;
}

const data::BufferedRecord& Table::buffered_at(RowIndex row) const {
    return eager_model_->buffer().at(indices_.at(row));
}

nlohmann::json Table::record_at(RowIndex row) const {
    if (lazy_model_ != nullptr) {
        return lazy_model_->record_at(indices_.at(row));
    }
    return eager_model_->buffer().at(indices_.at(row)).record;
}

nlohmann::json Table::key_at(RowIndex row) const {
    if (lazy_model_ != nullptr) {
        return lazy_model_->key_at(indices_.at(row));
    }
    const data::BufferedRecord& buffered = buffered_at(row);
    if (buffered.record.is_object()) {
        const auto found = buffered.record.find(model_->declared_key());
        if (found != buffered.record.end() && !found->is_null()) {
            return *found;
        }
    }
    // Replace/append batches may contain a malformed row. It remains visible
    // and receives a buffer-sequence surrogate, so interaction never dangles.
    return nlohmann::json{{"$seq", buffered.seq}};
}

std::optional<RowIndex>
Table::find_visible_key(const nlohmann::json& key) const {
    if (lazy_model_ != nullptr) {
        const std::optional<std::size_t> found = lazy_model_->find_key(key);
        if (found.has_value() && *found < indices_.size()) {
            return static_cast<RowIndex>(*found);
        }
        return std::nullopt;
    }
    for (std::size_t row = 0; row < indices_.size(); ++row) {
        if (key_at(static_cast<RowIndex>(row)) == key) {
            return static_cast<RowIndex>(row);
        }
    }
    return std::nullopt;
}

bool Table::contains_row_key(const nlohmann::json& key) const {
    if (lazy_model_ != nullptr) {
        return lazy_model_->contains_key(key);
    }
    for (std::size_t index = 0; index < eager_model_->buffer().size();
         ++index) {
        const data::BufferedRecord& buffered = eager_model_->buffer().at(index);
        if (buffered.record.is_object()) {
            const auto found = buffered.record.find(model_->declared_key());
            if (found != buffered.record.end() && !found->is_null() &&
                *found == key) {
                return true;
            }
        }
        if (key == nlohmann::json{{"$seq", buffered.seq}}) {
            return true;
        }
    }
    return false;
}

const std::vector<data::ColumnMeta>& Table::model_columns() const {
    return lazy_model_ != nullptr ? lazy_model_->columns()
                                  : eager_model_->columns();
}

std::uint64_t Table::model_row_count() const {
    return lazy_model_ != nullptr ? lazy_model_->row_count()
                                 : eager_model_->row_count();
}

std::uint64_t Table::model_dropped() const {
    return lazy_model_ != nullptr ? 0 : eager_model_->buffer().dropped();
}

bool Table::model_contains_key(const nlohmann::json& key) const {
    return lazy_model_ != nullptr ? lazy_model_->contains_key(key)
                                 : eager_model_->contains_key(key);
}

std::optional<nlohmann::json> Table::cursor_identity() const {
    return hidden_cursor_key_.has_value() ? hidden_cursor_key_ : cursor_.key();
}

std::string Table::default_cell_text(const nlohmann::json& value,
                                     const TableColumnSpec& column,
                                     bool& error) const {
    if (!data::json_type_matches(value, column.type)) {
        error = true;
        return kCellErrorGlyph;
    }
    if (value.is_null()) {
        return column.missing_text;
    }
    if (value.is_string()) {
        return safe_line(value.get<std::string>(), kMaxRendererBytes);
    }
    return safe_line(value.dump(), kMaxRendererBytes);
}

std::string Table::format_cell(const nlohmann::json& record,
                               const TableColumnSpec& column,
                               bool& error) const {
    error = false;
    const nlohmann::json* value = nullptr;
    if (record.is_object()) {
        const auto found = record.find(column.key);
        if (found != record.end()) {
            value = &*found;
        }
    }
    if (value == nullptr) {
        return column.missing_text;
    }
    if (column.cell_renderer.empty()) {
        return default_cell_text(*value, column, error);
    }
    const ItemRendererRegistry::Renderer* renderer =
        renderers_ != nullptr ? renderers_->lookup(column.cell_renderer)
                              : nullptr;
    if (renderer == nullptr) {
        error = true;
        return kCellErrorGlyph;
    }
    const ItemRendererRegistry::Renderer selected = *renderer;
    try {
        return safe_line(selected({{"record", record},
                                   {"column", column.key},
                                   {"value", *value}}),
                         kMaxRendererBytes);
    } catch (const std::exception&) {
        error = true;
        return kCellErrorGlyph;
    } catch (...) {
        error = true;
        return kCellErrorGlyph;
    }
}

std::string Table::render_row(const nlohmann::json& record, bool& error) const {
    error = false;
    if (row_renderer_.get().empty()) {
        return {};
    }
    const ItemRendererRegistry::Renderer* renderer =
        renderers_ != nullptr ? renderers_->lookup(row_renderer_.get())
                              : nullptr;
    if (renderer == nullptr) {
        error = true;
        return kCellErrorGlyph;
    }
    const ItemRendererRegistry::Renderer selected = *renderer;
    try {
        return safe_line(selected(record), kMaxRendererBytes);
    } catch (const std::exception&) {
        error = true;
        return kCellErrorGlyph;
    } catch (...) {
        error = true;
        return kCellErrorGlyph;
    }
}

bool Table::conditional_match(const TableConditionalStyle& rule,
                              const nlohmann::json* value) const {
    if (rule.op == TablePredicateOp::IsNull) {
        return value == nullptr || value->is_null();
    }
    if (value == nullptr) {
        return false;
    }
    if (rule.op == TablePredicateOp::Equal) {
        return *value == rule.value;
    }
    if (rule.op == TablePredicateOp::NotEqual) {
        return *value != rule.value;
    }
    if (rule.op == TablePredicateOp::Contains) {
        return value->is_string() && rule.value.is_string() &&
               value->get_ref<const std::string&>().find(
                   rule.value.get_ref<const std::string&>()) !=
                   std::string::npos;
    }
    if (value->is_number() && rule.value.is_number()) {
        const double left = value->get<double>();
        const double right = rule.value.get<double>();
        switch (rule.op) {
        case TablePredicateOp::Less:
            return left < right;
        case TablePredicateOp::LessEqual:
            return left <= right;
        case TablePredicateOp::Greater:
            return left > right;
        case TablePredicateOp::GreaterEqual:
            return left >= right;
        default:
            return false;
        }
    }
    if (value->is_string() && rule.value.is_string()) {
        const std::string& left = value->get_ref<const std::string&>();
        const std::string& right = rule.value.get_ref<const std::string&>();
        switch (rule.op) {
        case TablePredicateOp::Less:
            return left < right;
        case TablePredicateOp::LessEqual:
            return left <= right;
        case TablePredicateOp::Greater:
            return left > right;
        case TablePredicateOp::GreaterEqual:
            return left >= right;
        default:
            return false;
        }
    }
    return false;
}

bool Table::compile_filters(std::vector<CompiledFilter>& out) {
    out.clear();
    filter_error_.clear();
    const auto add = [this, &out](std::string column,
                                  std::string pattern) -> bool {
        CompiledFilter compiled;
        compiled.column = std::move(column);
        if (filter_mode_value_ == TableFilterMode::Regex && !pattern.empty() &&
            pattern.front() == '!') {
            compiled.negate = true;
            pattern.erase(pattern.begin());
        }
        if (pattern.empty()) {
            return true;
        }
        if (filter_mode_value_ == TableFilterMode::Regex) {
            data::BudgetRegex regex;
            data::BudgetRegex::CompileError error;
            if (!data::BudgetRegex::compile(pattern, regex, error)) {
                filter_error_ = "invalid filter at " +
                                std::to_string(error.position) + ": " +
                                error.message;
                return false;
            }
            compiled.regex = std::move(regex);
        } else {
            compiled.literal = ascii_fold(pattern);
        }
        out.push_back(std::move(compiled));
        return true;
    };

    if (!add({}, filter_.get())) {
        return false;
    }
    for (const auto& [column, pattern] : column_filters_) {
        const std::optional<std::size_t> found = find_column(column);
        if (!found.has_value() || !columns_[*found].filterable) {
            filter_error_ = "column '" + column + "' is not filterable";
            return false;
        }
        if (!add(column, pattern)) {
            filter_error_ = "column '" + column + "': " + filter_error_;
            return false;
        }
    }
    return true;
}

bool Table::row_matches(const nlohmann::json& record,
                        const std::vector<CompiledFilter>& filters,
                        bool& budget_exceeded) const {
    budget_exceeded = false;
    for (const CompiledFilter& filter : filters) {
        std::string subject;
        if (filter.column.empty()) {
            if (!row_renderer_.get().empty()) {
                bool error = false;
                subject = render_row(record, error);
            } else {
                for (const TableColumnSpec& column : columns_) {
                    if (column.hidden || !column.filterable) {
                        continue;
                    }
                    bool error = false;
                    if (!subject.empty()) {
                        subject.push_back(' ');
                    }
                    subject += format_cell(record, column, error);
                }
            }
        } else {
            const std::optional<std::size_t> index = find_column(filter.column);
            if (!index.has_value()) {
                return false;
            }
            bool error = false;
            subject = format_cell(record, columns_[*index], error);
        }
        bool matched = false;
        if (filter.regex.has_value()) {
            const data::BudgetRegex::MatchResult result =
                filter.regex->search(subject, kRegexRowBudget);
            if (result.budget_exceeded) {
                budget_exceeded = true;
                return false;
            }
            matched = result.matched;
        } else {
            matched =
                ascii_fold(subject).find(filter.literal) != std::string::npos;
        }
        if (filter.negate) {
            matched = !matched;
        }
        if (!matched) {
            return false;
        }
    }
    return true;
}

bool Table::set_column_filter(std::string column, std::string pattern) {
    const std::optional<std::size_t> found = find_column(column);
    if (!found.has_value() || !columns_[*found].filterable) {
        diagnose(command_error("filter",
                               "column '" + column + "' is not filterable"));
        return false;
    }
    pattern = safe_line(pattern, kMaxFilterBytes);
    const auto previous = column_filters_.find(column);
    if ((pattern.empty() && previous == column_filters_.end()) ||
        (previous != column_filters_.end() && previous->second == pattern)) {
        return true;
    }
    if (pattern.empty()) {
        column_filters_.erase(column);
    } else {
        column_filters_[std::move(column)] = std::move(pattern);
    }
    binding_filter_columns_shape_ = true;
    rebuild_index(true, false);
    notify_binding_filter_observers();
    return filter_error_.empty();
}

void Table::clear_column_filters() {
    if (column_filters_.empty()) {
        return;
    }
    column_filters_.clear();
    binding_filter_columns_shape_ = true;
    rebuild_index(true, false);
    notify_binding_filter_observers();
}

nlohmann::json Table::binding_filter_value() const {
    if (binding_filter_columns_shape_) {
        return column_filters_;
    }
    return filter_.get();
}

bool Table::assign_binding_filter(const nlohmann::json& value,
                                  std::string& error) {
    std::string global;
    std::map<std::string, std::string> columns;
    const bool columns_shape = value.is_object();
    if (value.is_string()) {
        global =
            safe_line(value.get_ref<const std::string&>(), kMaxFilterBytes);
    } else if (value.is_object()) {
        for (auto entry = value.begin(); entry != value.end(); ++entry) {
            if (!entry.value().is_string()) {
                error = "table.filter: column '" + entry.key() +
                        "' filter must be a string";
                return false;
            }
            const std::optional<std::size_t> column = find_column(entry.key());
            if (!column.has_value() || !columns_[*column].filterable) {
                error = "table.filter: column '" + entry.key() +
                        "' is not filterable";
                return false;
            }
            std::string pattern = safe_line(
                entry.value().get_ref<const std::string&>(), kMaxFilterBytes);
            if (!pattern.empty()) {
                columns.emplace(entry.key(), std::move(pattern));
            }
        }
    } else {
        error = "table.filter: expected a string or object";
        return false;
    }

    if (filter_.get() == global && column_filters_ == columns &&
        binding_filter_columns_shape_ == columns_shape) {
        return true;
    }
    assigning_binding_filter_ = true;
    try {
        if (filter_.get() != global && !filter_.set(std::move(global))) {
            assigning_binding_filter_ = false;
            error = "table.filter: global filter change was rejected";
            return false;
        }
    } catch (...) {
        assigning_binding_filter_ = false;
        throw;
    }
    column_filters_ = std::move(columns);
    binding_filter_columns_shape_ = columns_shape;
    assigning_binding_filter_ = false;
    rebuild_index(true, false);
    notify_binding_filter_observers();
    return true;
}

std::uint64_t
Table::add_binding_filter_observer(std::function<void()> observer) {
    if (!observer) {
        throw WidgetError("table.filter: observer callback is empty");
    }
    const std::uint64_t id = next_binding_filter_observer_++;
    binding_filter_observers_.emplace(id, std::move(observer));
    return id;
}

bool Table::remove_binding_filter_observer(std::uint64_t id) {
    return binding_filter_observers_.erase(id) != 0;
}

void Table::notify_binding_filter_observers() {
    std::vector<std::uint64_t> ids;
    ids.reserve(binding_filter_observers_.size());
    for (const auto& [id, observer] : binding_filter_observers_) {
        (void)observer;
        ids.push_back(id);
    }
    for (const std::uint64_t id : ids) {
        const auto observer = binding_filter_observers_.find(id);
        if (observer != binding_filter_observers_.end()) {
            const auto callback = observer->second;
            callback();
        }
    }
}

bool Table::set_sort(std::vector<TableSortDescriptor> sorting, bool announce) {
    if (sorting.size() > 16) {
        diagnose(command_error("sort", "maximum is 16 sort keys"));
        return false;
    }
    std::set<std::string> seen;
    for (const TableSortDescriptor& descriptor : sorting) {
        const std::optional<std::size_t> column =
            find_column(descriptor.column);
        if (!column.has_value() || !columns_[*column].sortable ||
            !seen.insert(descriptor.column).second) {
            diagnose(command_error("sort", "invalid or duplicate column '" +
                                               descriptor.column + "'"));
            return false;
        }
    }
    sorting_ = std::move(sorting);
    rebuild_index(false, announce);
    return sort_error_.empty();
}

void Table::set_sort_executor(std::shared_ptr<ThreadExecutor> executor) {
    if (mounted()) {
        throw WidgetError(
            "table.sort: worker executor must be selected before mount");
    }
    sort_executor_ = std::move(executor);
}

void Table::set_sort_timeout_ms(std::int64_t timeout_ms) {
    if (mounted()) {
        throw std::logic_error(
            "table.sort: worker timeout must be selected before mount");
    }
    if (timeout_ms <= 0) {
        throw std::invalid_argument(
            "table.sort: worker timeout must be positive");
    }
    sort_timeout_ms_ = timeout_ms;
}

Table::SortCounters Table::sort_counters() const {
    SortCounters selected = sort_counters_;
    selected.queue_rejected = sort_queue_rejected_->load();
    return selected;
}

bool Table::cycle_sort(std::string_view column, bool multi) {
    const std::optional<std::size_t> found = find_column(column);
    if (!found.has_value() || !columns_[*found].sortable) {
        return false;
    }
    std::vector<TableSortDescriptor> next =
        multi ? sorting_ : std::vector<TableSortDescriptor>{};
    auto existing = std::find_if(next.begin(), next.end(),
                                 [column](const TableSortDescriptor& value) {
                                     return value.column == column;
                                 });
    if (existing == next.end()) {
        next.push_back(
            {std::string(column), TableSortDirection::Asc, TableNulls::Last});
    } else if (existing->direction == TableSortDirection::Asc) {
        existing->direction = TableSortDirection::Desc;
    } else {
        next.erase(existing);
    }
    return set_sort(std::move(next), true);
}

int Table::compare_rows(std::size_t left_index, std::size_t right_index) const {
    const nlohmann::json& left = eager_model_->buffer().at(left_index).record;
    const nlohmann::json& right = eager_model_->buffer().at(right_index).record;
    for (const TableSortDescriptor& descriptor : sorting_) {
        const nlohmann::json* a = nullptr;
        const nlohmann::json* b = nullptr;
        if (left.is_object()) {
            const auto found = left.find(descriptor.column);
            if (found != left.end()) {
                a = &*found;
            }
        }
        if (right.is_object()) {
            const auto found = right.find(descriptor.column);
            if (found != right.end()) {
                b = &*found;
            }
        }
        const bool a_null = a == nullptr || a->is_null();
        const bool b_null = b == nullptr || b->is_null();
        if (a_null || b_null) {
            if (a_null != b_null) {
                const int order =
                    descriptor.nulls == TableNulls::First ? -1 : 1;
                return a_null ? order : -order;
            }
            continue;
        }
        int order = 0;
        if (a->is_number() && b->is_number()) {
            const double av = a->get<double>();
            const double bv = b->get<double>();
            order = av < bv ? -1 : av > bv ? 1 : 0;
        } else if (a->is_string() && b->is_string()) {
            const std::string& av = a->get_ref<const std::string&>();
            const std::string& bv = b->get_ref<const std::string&>();
            order = av < bv ? -1 : av > bv ? 1 : 0;
        } else if (a->is_boolean() && b->is_boolean()) {
            const bool av = a->get<bool>();
            const bool bv = b->get<bool>();
            order = av == bv ? 0 : av ? 1 : -1;
        } else {
            const std::string av = a->dump();
            const std::string bv = b->dump();
            order = av < bv ? -1 : av > bv ? 1 : 0;
        }
        if (order != 0) {
            return descriptor.direction == TableSortDirection::Desc ? -order
                                                                    : order;
        }
    }
    return 0;
}

bool Table::submit_sort(std::uint64_t generation, bool announce_sort_change) {
    if (sort_executor_ == nullptr || tree() == nullptr ||
        scheduler_ == nullptr) {
        sort_error_ = "sort worker is unavailable";
        return false;
    }

    std::vector<SortSnapshotRow> snapshot;
    snapshot.reserve(indices_.size());
    for (const RowIndex row_index : indices_) {
        const nlohmann::json& record =
            eager_model_->buffer().at(row_index).record;
        SortSnapshotRow row;
        row.index = row_index;
        row.values.reserve(sorting_.size());
        for (const TableSortDescriptor& descriptor : sorting_) {
            if (record.is_object()) {
                const auto found = record.find(descriptor.column);
                if (found != record.end()) {
                    row.values.push_back(*found);
                    continue;
                }
            }
            row.values.push_back(nullptr);
        }
        snapshot.push_back(std::move(row));
    }

    const std::vector<TableSortDescriptor> sorting = sorting_;
    Queue* completion_queue = &tree()->queue();
    const std::string widget_id(id());
    std::weak_ptr<int> guard = alive_;
    const auto queue_rejected = sort_queue_rejected_;
    Table* owner = this;
    const bool accepted = sort_executor_->try_submit(
        [snapshot = std::move(snapshot), sorting, completion_queue, guard,
         queue_rejected, owner, widget_id, generation,
         announce_sort_change]() mutable {
            std::string error;
            try {
                std::stable_sort(snapshot.begin(), snapshot.end(),
                                 [&sorting](const SortSnapshotRow& left,
                                            const SortSnapshotRow& right) {
                                     return compare_sort_rows(left, right,
                                                              sorting) < 0;
                                 });
            } catch (const std::exception& exception) {
                error =
                    "sort worker failed: " + safe_line(exception.what(), 512);
            } catch (...) {
                error = "sort worker failed";
            }

            std::vector<std::size_t> candidate;
            if (error.empty()) {
                candidate.reserve(snapshot.size());
                for (const SortSnapshotRow& row : snapshot) {
                    candidate.push_back(row.index);
                }
            }
            Message completion;
            completion.lane = Lane::Provider;
            completion.coalesce_key = "table-sort-complete:" + widget_id + ":" +
                                      std::to_string(generation);
            completion.fn = [owner, guard, generation,
                             candidate = std::move(candidate),
                             announce_sort_change,
                             error = std::move(error)]() mutable {
                if (!guard.expired()) {
                    owner->finish_sorted_index(generation, std::move(candidate),
                                               announce_sort_change,
                                               std::move(error));
                }
            };
            if (completion_queue->post(std::move(completion)) ==
                PostResult::Rejected) {
                ++*queue_rejected;
            }
        });
    if (!accepted) {
        ++sort_counters_.rejected;
        sort_error_ = "sort worker is busy; order remains unsorted";
        return false;
    }
    ++sort_counters_.submitted;
    sort_timeout_timer_ = scheduler_->call_later(
        sort_timeout_ms_,
        [owner, guard, generation] {
            if (!guard.expired()) {
                owner->on_sort_timeout(generation);
            }
        },
        widget_scope());
    return true;
}

void Table::finish_sorted_index(std::uint64_t generation,
                                std::vector<std::size_t> candidate,
                                bool announce_sort_change, std::string error) {
    if (generation != sort_generation_ || !mounted() || !sorting_active_) {
        return;
    }
    if (sort_timeout_timer_.has_value() && scheduler_ != nullptr) {
        scheduler_->cancel(*sort_timeout_timer_);
    }
    sort_timeout_timer_.reset();
    sorting_active_ = false;
    set_interaction("sorting", "idle");
    ++sort_counters_.completed;
    if (!error.empty()) {
        sort_error_ = safe_line(error, 1024);
        sorting_.clear();
        diagnose(command_error("sort", sort_error_));
        if (pending_sort_command_.has_value() && commands_ != nullptr &&
            pending_sort_command_->first == generation) {
            const std::string correlation = pending_sort_command_->second;
            pending_sort_command_.reset();
            commands_->complete(correlation,
                                commands::CommandResult::failed(
                                    command_error("sort", sort_error_)));
        }
        mark_invalidated(InvalidationClass::Paint);
        return;
    }

    sort_error_.clear();
    indices_ = std::move(candidate);
    reconcile_identity();
    if (indices_.empty()) {
        set_presentation_state(PresentationState::Empty);
    } else {
        set_presentation_state(PresentationState::Normal);
    }
    if (announce_sort_change) {
        announce_sort();
    }
    if (pending_sort_command_.has_value() && commands_ != nullptr &&
        pending_sort_command_->first == generation) {
        const std::string correlation = pending_sort_command_->second;
        pending_sort_command_.reset();
        commands_->complete(correlation,
                            commands::CommandResult::completed(
                                {{"sort", sort_to_json(sorting_)}}));
    }
    mark_invalidated(InvalidationClass::Measure);
}

void Table::on_sort_timeout(std::uint64_t generation) {
    if (generation != sort_generation_ || !mounted() || !sorting_active_) {
        return;
    }
    sort_timeout_timer_.reset();
    sorting_active_ = false;
    set_interaction("sorting", "idle");
    ++sort_counters_.timed_out;
    ++sort_counters_.late_discarded;
    sort_error_ = "sort worker timed out after " +
                  std::to_string(sort_timeout_ms_) +
                  " ms; order remains unsorted";
    sorting_.clear();
    diagnose(command_error("sort", sort_error_));
    if (pending_sort_command_.has_value() && commands_ != nullptr &&
        pending_sort_command_->first == generation) {
        const std::string correlation = pending_sort_command_->second;
        pending_sort_command_.reset();
        commands_->complete(correlation,
                            commands::CommandResult::failed(
                                command_error("sort", sort_error_)));
    }
    mark_invalidated(InvalidationClass::Paint);
}

void Table::rebuild_index(bool announce_filter_change,
                          bool announce_sort_change) {
    if (pending_sort_command_.has_value() && commands_ != nullptr) {
        commands_->complete(
            pending_sort_command_->second,
            commands::CommandResult::failed("table sort was superseded"));
        pending_sort_command_.reset();
    }
    if (sort_timeout_timer_.has_value() && scheduler_ != nullptr) {
        scheduler_->cancel(*sort_timeout_timer_);
    }
    sort_timeout_timer_.reset();
    if (sorting_active_) {
        ++sort_counters_.late_discarded;
    }
    const std::uint64_t generation = ++sort_generation_;
    sorting_active_ = false;
    set_interaction("sorting", "idle");
    indices_.clear();
    renderer_configuration_error_ = false;
    filter_error_.clear();
    sort_error_.clear();

    if (mounted()) {
        const auto registered = [this](const std::string& name) {
            return name.empty() || (renderers_ != nullptr &&
                                    renderers_->lookup(name) != nullptr);
        };
        if (!registered(row_renderer_.get())) {
            filter_error_ =
                "renderer '" + row_renderer_.get() + "' is not registered";
            renderer_configuration_error_ = true;
        }
        for (const TableColumnSpec& column : columns_) {
            if (!registered(column.cell_renderer)) {
                filter_error_ =
                    "renderer '" + column.cell_renderer + "' is not registered";
                renderer_configuration_error_ = true;
                break;
            }
        }
    }

    std::vector<CompiledFilter> filters;
    if (filter_error_.empty()) {
        compile_filters(filters);
    }

    // A lazy row provider materializes rows on demand; pattern evaluation
    // would force the whole model through the row callbacks. Reject like
    // any other filter error.
    if (filter_error_.empty() && lazy_model_ != nullptr && !filters.empty()) {
        filter_error_ = "filtering is unavailable over a lazy row provider";
    }

    // Budget-probe a bounded uniform sample first. A hostile pattern aborts
    // before the full 10^5-row scan (DS:CMP-133).
    if (filter_error_.empty() && !filters.empty()) {
        const std::vector<RowIndex> probe = uniform_sample(
            static_cast<std::size_t>(model_row_count()), kRegexProbeBound);
        for (const RowIndex row : probe) {
            bool exceeded = false;
            row_matches(eager_model_->buffer().at(row).record, filters,
                        exceeded);
            if (exceeded) {
                filter_error_ = "pattern too slow; filter aborted";
                break;
            }
        }
    }

    if (filter_error_.empty()) {
        const std::size_t count =
            static_cast<std::size_t>(std::min<std::uint64_t>(
                model_row_count(), std::numeric_limits<RowIndex>::max()));
        indices_.reserve(count);
        if (filters.empty()) {
            // No filter: the visible index is every model row in model
            // order, filled without touching any record.
            for (std::size_t index = 0; index < count; ++index) {
                indices_.push_back(index);
            }
        } else {
            for (std::size_t index = 0; index < count; ++index) {
                bool exceeded = false;
                if (row_matches(eager_model_->buffer().at(index).record,
                                filters, exceeded)) {
                    indices_.push_back(index);
                }
                if (exceeded) {
                    indices_.clear();
                    filter_error_ = "pattern too slow; filter aborted";
                    break;
                }
            }
        }
    }

    const bool sort_eligible = filter_error_.empty() && !sorting_.empty() &&
                             !indices_.empty() &&
                             !visible_column_indices().empty();
    if (sort_eligible && lazy_model_ != nullptr) {
        // Sorting would materialize every row; refuse exactly like a failed
        // managed sort so callers see an honest rejection.
        sort_error_ = "sorting is unavailable over a lazy row provider";
        sorting_.clear();
        diagnose(command_error("sort", sort_error_));
        announce_sort_change = false;
    } else if (sort_eligible) {
        sorting_active_ = true;
        set_interaction("sorting", "active");
        mark_invalidated(InvalidationClass::Paint);
        if (mounted() && tree() != nullptr) {
            if (submit_sort(generation, announce_sort_change)) {
                reconcile_identity();
                if (indices_.empty()) {
                    set_presentation_state(PresentationState::Empty);
                } else {
                    set_presentation_state(PresentationState::Normal);
                }
                if (announce_filter_change) {
                    announce_filter();
                }
                mark_invalidated(InvalidationClass::Measure);
                return;
            }
            sorting_active_ = false;
            set_interaction("sorting", "idle");
            sorting_.clear();
            diagnose(command_error("sort", sort_error_));
            announce_sort_change = false;
        } else {
            std::stable_sort(indices_.begin(), indices_.end(),
                             [this](std::size_t left, std::size_t right) {
                                 return compare_rows(left, right) < 0;
                             });
            sorting_active_ = false;
            set_interaction("sorting", "idle");
        }
    }

    reconcile_identity();
    if (!filter_error_.empty()) {
        set_presentation_state(PresentationState::Error, {filter_error_});
    } else if (visible_column_indices().empty()) {
        set_presentation_state(PresentationState::Error,
                               {"table has no visible columns"});
    } else if (indices_.empty()) {
        set_presentation_state(PresentationState::Empty);
    } else {
        set_presentation_state(PresentationState::Normal);
    }
    if (announce_filter_change) {
        announce_filter();
    }
    if (announce_sort_change) {
        announce_sort();
    }
    mark_invalidated(InvalidationClass::Measure);
}

void Table::reconcile_identity() {
    const std::optional<nlohmann::json> previous_anchor = scroll_.key();
    const std::uint64_t seen_dropped = seen_dropped_;
    seen_dropped_ = model_dropped();
    row_selection_.prune(
        [this](const nlohmann::json& key) { return contains_row_key(key); });
    for (auto it = cell_selection_.begin(); it != cell_selection_.end();) {
        if (!contains_row_key(it->row) ||
            !find_column(it->column).has_value()) {
            it = cell_selection_.erase(it);
        } else {
            ++it;
        }
    }
    std::optional<nlohmann::json> desired_cursor = cursor_identity();
    if (desired_cursor.has_value() && !contains_row_key(*desired_cursor)) {
        desired_cursor.reset();
        hidden_cursor_key_.reset();
    }
    const std::optional<RowIndex> desired_row =
        desired_cursor.has_value() ? find_visible_key(*desired_cursor)
                                   : std::nullopt;
    const auto key_at_row = [this](RowIndex row) { return key_at(row); };
    const auto find_key = [this](const nlohmann::json& key) {
        return find_visible_key(key);
    };
    if (desired_row.has_value()) {
        cursor_.scroll_to(*desired_row, indices_.size(), key_at_row);
        hidden_cursor_key_.reset();
    } else {
        if (desired_cursor.has_value()) {
            hidden_cursor_key_ = *desired_cursor;
        }
        cursor_.reanchor(indices_.size(), key_at_row, find_key);
    }
    scroll_.reanchor(indices_.size(), key_at_row, find_key);
    if (!indices_.empty() && !cursor_.key().has_value()) {
        cursor_.scroll_to(0, indices_.size(), key_at_row);
    }
    if (!indices_.empty() && !scroll_.key().has_value()) {
        scroll_.scroll_to(0, indices_.size(), key_at_row);
    }
    nlohmann::json evicted_anchor = nlohmann::json();
    if (previous_anchor.has_value() && !indices_.empty() &&
        !contains_row_key(*previous_anchor) && seen_dropped_ > seen_dropped) {
        evicted_anchor = *previous_anchor;
    }
    if (eviction_marker_.active() && !eviction_marker_.anchor_key().is_null() &&
        contains_row_key(eviction_marker_.anchor_key())) {
        eviction_marker_.clear();
    }
    eviction_marker_.observe_update(
        evicted_anchor, seen_dropped_ - seen_dropped,
        pre_update_at_tail_ || at_tail(), indices_.empty());
    const auto visible = visible_column_indices();
    if (!find_visible_column(cursor_column_).has_value()) {
        cursor_column_ =
            visible.empty() ? std::string() : columns_[visible.front()].key;
    }
    set_interaction("cursor",
                    cursor_.key().has_value() && !cursor_column_.empty()
                        ? "present"
                        : "none");
    set_interaction("selected",
                    row_selection_.empty() && cell_selection_.empty() ? "none"
                                                                      : "some");
    keep_cursor_visible();
}

std::int32_t Table::rows_origin_y() const {
    return content_rect().origin.y + (header_.get() ? 1 : 0);
}

std::int32_t Table::rows_height() const {
    return std::max<std::int32_t>(0, content_rect().size.height -
                                         (header_.get() ? 1 : 0) -
                                         (show_counts_.get() ? 1 : 0));
}

bool Table::at_tail() const {
    if (indices_.empty()) {
        return true;
    }
    const std::int64_t viewport = std::max<std::int64_t>(1, rows_height());
    return static_cast<std::int64_t>(scroll_.row()) + viewport >=
           static_cast<std::int64_t>(indices_.size());
}

void Table::note_scrolled() {
    eviction_marker_.observe_scroll(at_tail());
}

VisibleRange Table::visible_range() const {
    const std::int32_t marker_rows = eviction_marker_.active() ? 1 : 0;
    return compute_visible_range(
        indices_.size(), scroll_.row(),
        std::max<std::int32_t>(0, rows_height() - marker_rows));
}

void Table::keep_cursor_visible() {
    if (indices_.empty() || !cursor_.key().has_value()) {
        return;
    }
    const std::int64_t viewport =
        std::max<std::int64_t>(1, static_cast<std::int64_t>(rows_height()) -
                                      (eviction_marker_.active() ? 1 : 0));
    const RowIndex before = scroll_.row();
    if (cursor_.row() < before) {
        scroll_.scroll_to(cursor_.row(), indices_.size(),
                          [this](RowIndex row) { return key_at(row); });
    } else if (cursor_.row() >= before + viewport) {
        scroll_.scroll_to(
            static_cast<std::int64_t>(cursor_.row()) - viewport + 1,
            indices_.size(), [this](RowIndex row) { return key_at(row); });
    }
    if (scroll_.row() != before) {
        note_scrolled();
    }

    const auto visible = visible_column_indices();
    const auto cursor_position = find_visible_column(cursor_column_);
    if (!cursor_position.has_value() || resolved_widths_.empty()) {
        return;
    }
    const std::size_t pinned = std::min<std::size_t>(
        static_cast<std::size_t>(pin_columns_.get()), visible.size());
    if (*cursor_position < pinned) {
        return;
    }
    const std::int32_t gap = grid_.get() ? 1 : 0;
    std::int32_t pinned_width = 0;
    for (std::size_t position = 0; position < pinned; ++position) {
        pinned_width += resolved_widths_.at(columns_[visible[position]].key);
        if (position + 1 < visible.size()) {
            pinned_width += gap;
        }
    }
    const std::int32_t viewport_width =
        std::max(0, content_rect().size.width - pinned_width);
    std::int32_t start = 0;
    for (std::size_t position = pinned; position < *cursor_position;
         ++position) {
        start += resolved_widths_.at(columns_[visible[position]].key) + gap;
    }
    const std::int32_t width =
        resolved_widths_.at(columns_[visible[*cursor_position]].key);
    if (start < horizontal_scroll_) {
        horizontal_scroll_ = start;
    } else if (start + width > horizontal_scroll_ + viewport_width) {
        horizontal_scroll_ =
            std::max(0, start + width - std::max(1, viewport_width));
    }
}

bool Table::move_cursor(std::int64_t dx, std::int64_t dy) {
    const auto visible = visible_column_indices();
    if (indices_.empty() || visible.empty() || (dx == 0 && dy == 0)) {
        return false;
    }
    const RowIndex old_row = cursor_.row();
    const std::string old_column = cursor_column_;
    cursor_.scroll_by(dy, indices_.size(),
                      [this](RowIndex row) { return key_at(row); });
    hidden_cursor_key_.reset();
    const std::size_t current = find_visible_column(cursor_column_).value_or(0);
    const std::int64_t next =
        std::clamp<std::int64_t>(static_cast<std::int64_t>(current) + dx, 0,
                                 static_cast<std::int64_t>(visible.size() - 1));
    cursor_column_ = columns_[visible[static_cast<std::size_t>(next)]].key;
    keep_cursor_visible();
    note_visible_overflow();
    set_interaction("cursor", "present");
    mark_invalidated(InvalidationClass::Paint);
    return old_row != cursor_.row() || old_column != cursor_column_;
}

bool Table::move_cursor_page(std::int64_t pages) {
    const std::int64_t page = std::max<std::int64_t>(1, rows_height() - 1);
    if ((pages > 0 &&
         pages > std::numeric_limits<std::int64_t>::max() / page) ||
        (pages < 0 &&
         pages < std::numeric_limits<std::int64_t>::min() / page)) {
        return move_cursor_edge(true, pages > 0);
    }
    return move_cursor(0, pages * page);
}

bool Table::move_cursor_edge(bool row_axis, bool end) {
    const auto visible = visible_column_indices();
    if (indices_.empty() || visible.empty()) {
        return false;
    }
    const RowIndex old_row = cursor_.row();
    const std::string old_column = cursor_column_;
    if (row_axis) {
        cursor_.scroll_to(
            end ? static_cast<std::int64_t>(indices_.size() - 1) : 0,
            indices_.size(), [this](RowIndex row) { return key_at(row); });
    } else {
        cursor_column_ = columns_[end ? visible.back() : visible.front()].key;
    }
    hidden_cursor_key_.reset();
    keep_cursor_visible();
    note_visible_overflow();
    mark_invalidated(InvalidationClass::Paint);
    return old_row != cursor_.row() || old_column != cursor_column_;
}

void Table::announce_selection() {
    set_interaction("selected",
                    row_selection_.empty() && cell_selection_.empty() ? "none"
                                                                      : "some");
    if (mounted()) {
        nlohmann::json cells = nlohmann::json::array();
        for (const TableCellKey& cell : cell_selection_) {
            cells.push_back({{"row", cell.row}, {"column", cell.column}});
        }
        emit_event("table.selection_changed",
                   {{"mode", selection_mode_.get()},
                    {"rows", row_selection_.keys()},
                    {"cells", std::move(cells)},
                    {"count", row_selection_.size() + cell_selection_.size()}});
    }
    mark_invalidated(InvalidationClass::Semantics);
}

bool Table::toggle_selection() {
    if (selection_mode_value_ == TableSelectionMode::None ||
        !cursor_.key().has_value() || cursor_column_.empty()) {
        return false;
    }
    if (selection_mode_value_ == TableSelectionMode::Cell) {
        const TableCellKey cell{*cursor_.key(), cursor_column_};
        const auto existing = cell_selection_.find(cell);
        if (existing != cell_selection_.end()) {
            cell_selection_.erase(existing);
        } else if (cell_selection_.size() < SelectionSet::kMaxSelections) {
            cell_selection_.insert(cell);
        } else {
            diagnose(command_error("select", "selection bound reached"));
            return false;
        }
    } else if (selection_mode_value_ == TableSelectionMode::Row) {
        const bool unchanged = row_selection_.size() == 1 &&
                               row_selection_.contains(*cursor_.key());
        row_selection_.clear();
        row_selection_.select(*cursor_.key());
        if (unchanged) {
            return false;
        }
    } else {
        bool selected = false;
        if (!row_selection_.toggle(*cursor_.key(), selected)) {
            diagnose(command_error("select", "selection bound reached"));
            return false;
        }
    }
    announce_selection();
    return true;
}

bool Table::select_all() {
    if (selection_mode_value_ == TableSelectionMode::None || indices_.empty()) {
        return false;
    }
    row_selection_.clear();
    cell_selection_.clear();
    if (selection_mode_value_ == TableSelectionMode::Cell) {
        const auto visible = visible_column_indices();
        for (std::size_t row = 0; row < indices_.size(); ++row) {
            for (const std::size_t column : visible) {
                if (cell_selection_.size() >= SelectionSet::kMaxSelections) {
                    break;
                }
                cell_selection_.insert(
                    {key_at(static_cast<RowIndex>(row)), columns_[column].key});
            }
            if (cell_selection_.size() >= SelectionSet::kMaxSelections) {
                break;
            }
        }
    } else if (selection_mode_value_ == TableSelectionMode::Row) {
        row_selection_.select(*cursor_.key());
    } else {
        for (std::size_t row = 0; row < indices_.size(); ++row) {
            if (!row_selection_.select(key_at(static_cast<RowIndex>(row)))) {
                break;
            }
        }
    }
    announce_selection();
    return true;
}

bool Table::clear_selection() {
    if (row_selection_.empty() && cell_selection_.empty()) {
        return false;
    }
    row_selection_.clear();
    cell_selection_.clear();
    announce_selection();
    return true;
}

bool Table::replace_row_selection(std::vector<nlohmann::json> rows) {
    if (selection_mode_value_ != TableSelectionMode::Row &&
        selection_mode_value_ != TableSelectionMode::MultiRow) {
        if (rows.empty()) {
            return clear_selection();
        }
        throw WidgetError("table.selection: row ranges do not match selection mode");
    }
    if (rows.size() > SelectionSet::kMaxSelections ||
        (selection_mode_value_ == TableSelectionMode::Row && rows.size() > 1)) {
        throw WidgetError("table.selection: row selection bound exceeded");
    }
    std::set<nlohmann::json> validated;
    for (const auto& row : rows) {
        if (!contains_row_key(row)) {
            throw WidgetError("table.selection: row key is unavailable");
        }
        if (!validated.insert(row).second) {
            throw WidgetError("table.selection: duplicate row key");
        }
    }
    const std::vector<nlohmann::json> next(validated.begin(), validated.end());
    if (row_selection_.keys() == next && cell_selection_.empty()) {
        return false;
    }
    row_selection_.clear();
    cell_selection_.clear();
    for (const auto& row : next) {
        row_selection_.select(row);
    }
    announce_selection();
    return true;
}

bool Table::replace_cell_selection(std::vector<TableCellKey> cells) {
    if (selection_mode_value_ != TableSelectionMode::Cell) {
        if (cells.empty()) {
            return clear_selection();
        }
        throw WidgetError("table.selection: cell ranges do not match selection mode");
    }
    if (cells.size() > SelectionSet::kMaxSelections) {
        throw WidgetError("table.selection: cell selection bound exceeded");
    }
    std::set<TableCellKey> validated;
    for (auto& cell : cells) {
        if (!contains_row_key(cell.row) ||
            !find_visible_column(cell.column).has_value()) {
            throw WidgetError("table.selection: cell is unavailable");
        }
        if (!validated.insert(std::move(cell)).second) {
            throw WidgetError("table.selection: duplicate cell");
        }
    }
    if (cell_selection_ == validated && row_selection_.empty()) {
        return false;
    }
    row_selection_.clear();
    cell_selection_ = std::move(validated);
    announce_selection();
    return true;
}

bool Table::activate_cursor() {
    if (!mounted() || !cursor_.key().has_value() || cursor_column_.empty()) {
        return false;
    }
    const nlohmann::json record = record_at(cursor_.row());
    nlohmann::json value;
    if (record.is_object()) {
        const auto found = record.find(cursor_column_);
        if (found != record.end()) {
            value = *found;
        }
    }
    return emit_event("table.cell_activated",
                      {{"row_key", *cursor_.key()},
                       {"column", cursor_column_},
                       {"value", std::move(value)},
                       {"record", record},
                       {"position", cursor_.row() + 1}});
}

bool Table::click_cell(RowIndex row, std::string_view column) {
    if (row >= indices_.size() || !find_visible_column(column).has_value()) {
        return false;
    }
    cursor_.scroll_to(row, indices_.size(),
                      [this](RowIndex at) { return key_at(at); });
    hidden_cursor_key_.reset();
    cursor_column_ = std::string(column);
    keep_cursor_visible();
    if (selection_mode_value_ != TableSelectionMode::None) {
        toggle_selection();
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void Table::scroll_to(RowIndex row, std::int32_t column) {
    scroll_.scroll_to(row, indices_.size(),
                      [this](RowIndex at) { return key_at(at); });
    note_scrolled();
    scroll_columns(static_cast<std::int64_t>(column) - horizontal_scroll_);
    note_visible_overflow();
    mark_invalidated(InvalidationClass::Paint);
}

bool Table::scroll_to_anchor(const nlohmann::json& key,
                             std::int32_t column) {
    const auto row = find_visible_key(key);
    if (!row.has_value()) {
        return false;
    }
    scroll_to(*row, column);
    return true;
}

bool Table::scroll_rows(std::int64_t delta) {
    if (indices_.empty() || delta == 0) {
        return false;
    }
    const RowIndex before = scroll_.row();
    scroll_.scroll_by(delta, indices_.size(),
                      [this](RowIndex row) { return key_at(row); });
    note_scrolled();
    note_visible_overflow();
    mark_invalidated(InvalidationClass::Paint);
    return before != scroll_.row();
}

bool Table::scroll_columns(std::int64_t delta_cells) {
    if (delta_cells == 0) {
        return false;
    }
    const std::int32_t before = horizontal_scroll_;
    const std::int64_t next =
        static_cast<std::int64_t>(horizontal_scroll_) + delta_cells;
    horizontal_scroll_ = static_cast<std::int32_t>(
        std::clamp<std::int64_t>(next, 0, layout::kMaxCellsValue));
    mark_invalidated(InvalidationClass::Paint);
    return before != horizontal_scroll_;
}

std::vector<RowIndex> Table::autowidth_sample() const {
    std::vector<RowIndex> sample;
    if (indices_.empty() || auto_sample_bound_ == 0) {
        return sample;
    }
    std::set<RowIndex> seen;
    const VisibleRange range = visible_range();
    for (RowIndex row = range.first;
         row < range.end() && sample.size() < auto_sample_bound_; ++row) {
        if (seen.insert(row).second) {
            sample.push_back(row);
        }
    }
    const std::vector<RowIndex> uniform =
        uniform_sample(indices_.size(), auto_sample_bound_);
    for (const RowIndex row : uniform) {
        if (sample.size() >= auto_sample_bound_) {
            break;
        }
        if (seen.insert(row).second) {
            sample.push_back(row);
        }
    }
    return sample;
}

std::int32_t
Table::intrinsic_column_width(std::size_t column_index,
                              const std::vector<RowIndex>& sample) {
    const TableColumnSpec& column = columns_.at(column_index);
    std::uint32_t widest = header_.get() ? text::text_width(column.header) : 0;
    const auto sort = std::find_if(sorting_.begin(), sorting_.end(),
                                   [&column](const auto& descriptor) {
                                       return descriptor.column == column.key;
                                   });
    if (header_.get() && sort != sorting_.end()) {
        widest += sorting_.size() > 1 ? 3 : 2;
    }
    const auto visible = visible_column_indices();
    const bool first = !visible.empty() && visible.front() == column_index;
    const bool last = !visible.empty() && visible.back() == column_index;
    for (const RowIndex row : sample) {
        bool error = false;
        const nlohmann::json record = record_at(row);
        std::string value = !row_renderer_.get().empty() && first
                                ? render_row(record, error)
                            : !row_renderer_.get().empty()
                                ? std::string()
                                : format_cell(record, column, error);
        if (last && extra_cells_value_ == TableExtraCellPolicy::Surface &&
            record.is_object()) {
            std::size_t surplus = 0;
            for (auto it = record.begin(); it != record.end(); ++it) {
                if (!find_column(it.key()).has_value()) {
                    ++surplus;
                }
            }
            if (surplus != 0) {
                value += " [+" + std::to_string(surplus) + "]";
            }
        }
        widest = std::max(widest, text::text_width(value));
    }
    return static_cast<std::int32_t>(std::min<std::uint32_t>(
        widest, static_cast<std::uint32_t>(column.max_width)));
}

void Table::resolve_widths(bool force_sample) {
    const std::int32_t available = std::max(0, content_rect().size.width);
    if (!force_sample && !widths_dirty_ && resolved_for_width_ == available) {
        return;
    }
    const auto visible = visible_column_indices();
    resolved_widths_.clear();
    sampled_row_count_ = 0;
    if (visible.empty()) {
        resolved_for_width_ = available;
        widths_dirty_ = false;
        return;
    }

    const std::vector<RowIndex> sample = autowidth_sample();
    sampled_row_count_ = sample.size();
    const std::int32_t gap = grid_.get() ? 1 : 0;
    const std::int64_t gap_total =
        static_cast<std::int64_t>(gap) * (visible.size() - 1);
    std::vector<std::int32_t> widths(visible.size(), 1);
    std::vector<std::int32_t> minima(visible.size(), 1);
    std::vector<std::int32_t> maxima(visible.size(), 4096);
    std::vector<std::size_t> elastic;
    std::vector<layout::Track> elastic_tracks;

    std::int64_t fixed_total = 0;
    for (std::size_t position = 0; position < visible.size(); ++position) {
        const TableColumnSpec& column = columns_[visible[position]];
        std::int32_t minimum = column.min_width;
        std::int32_t maximum = column.max_width;
        if (column.width.kind == layout::LengthKind::MinMax) {
            minimum = std::max(
                minimum, layout::resolve_bound(column.width.min, available));
            maximum = std::min(
                maximum, layout::resolve_bound(column.width.max, available));
            if (maximum < minimum) {
                minimum = maximum;
            }
        }
        minima[position] = std::max(1, minimum);
        maxima[position] = std::max(minima[position], maximum);

        const auto manual = manual_widths_.find(column.key);
        if (manual != manual_widths_.end()) {
            widths[position] =
                std::clamp(manual->second, minima[position], maxima[position]);
        } else {
            switch (column.width.effective_kind()) {
            case layout::LengthKind::Cells:
                widths[position] = column.width.effective_value();
                break;
            case layout::LengthKind::Percent:
                widths[position] = static_cast<std::int32_t>(
                    (static_cast<std::int64_t>(column.width.effective_value()) *
                     available) /
                    100);
                break;
            case layout::LengthKind::Auto:
                widths[position] =
                    intrinsic_column_width(visible[position], sample);
                break;
            case layout::LengthKind::Fr:
            case layout::LengthKind::Fill: {
                widths[position] = minima[position];
                const layout::Length inner =
                    column.width.effective_kind() == layout::LengthKind::Fill
                        ? layout::Length::fill()
                        : layout::Length::fr(column.width.effective_value());
                elastic.push_back(position);
                elastic_tracks.push_back(
                    {layout::Length::minmax(
                         inner, {layout::Bound::Unit::Cells, minima[position]},
                         {layout::Bound::Unit::Cells, maxima[position]}),
                     0});
                break;
            }
            case layout::LengthKind::MinMax:
                break;
            }
            widths[position] = std::clamp(widths[position], minima[position],
                                          maxima[position]);
        }
        if (std::find(elastic.begin(), elastic.end(), position) ==
            elastic.end()) {
            fixed_total += widths[position];
        }
    }

    if (!elastic.empty()) {
        const std::int32_t elastic_available = static_cast<std::int32_t>(
            std::max<std::int64_t>(0, available - gap_total - fixed_total));
        const layout::Distribution distribution =
            layout::distribute(elastic_tracks, elastic_available);
        for (std::size_t index = 0; index < elastic.size(); ++index) {
            widths[elastic[index]] =
                std::clamp(distribution.extents[index], minima[elastic[index]],
                           maxima[elastic[index]]);
        }
    }

    // Table-specific over-constraint policy (DS:CMP-130/131): shrink the
    // widest eligible column first, declaration order breaking ties, until
    // every width reaches its minimum. Remaining excess becomes horizontal
    // scroll; leading pinned columns retain their canvas positions.
    std::int64_t total = gap_total;
    for (const std::int32_t width : widths) {
        total += width;
    }
    std::int64_t excess = std::max<std::int64_t>(0, total - available);
    using ShrinkEntry = std::pair<std::int32_t, std::int32_t>;
    std::priority_queue<ShrinkEntry> shrinkable;
    for (std::size_t position = 0; position < widths.size(); ++position) {
        if (widths[position] > minima[position]) {
            shrinkable.push(
                {widths[position], -static_cast<std::int32_t>(position)});
        }
    }
    while (excess > 0 && !shrinkable.empty()) {
        const std::size_t widest =
            static_cast<std::size_t>(-shrinkable.top().second);
        shrinkable.pop();
        --widths[widest];
        --excess;
        if (widths[widest] > minima[widest]) {
            shrinkable.push(
                {widths[widest], -static_cast<std::int32_t>(widest)});
        }
    }

    for (std::size_t position = 0; position < visible.size(); ++position) {
        resolved_widths_[columns_[visible[position]].key] = widths[position];
    }
    resolved_for_width_ = available;
    widths_dirty_ = false;

    const std::size_t pinned = std::min<std::size_t>(
        static_cast<std::size_t>(pin_columns_.get()), visible.size());
    std::int32_t pinned_consumed = 0;
    for (std::size_t position = 0; position < pinned; ++position) {
        pinned_consumed += widths[position];
        if (position + 1 < visible.size()) {
            pinned_consumed += gap;
        }
    }
    std::int32_t scrolling_total = 0;
    for (std::size_t position = pinned; position < visible.size(); ++position) {
        scrolling_total += widths[position];
        if (position + 1 < visible.size()) {
            scrolling_total += gap;
        }
    }
    const std::int32_t scrolling_viewport =
        std::max(0, available - pinned_consumed);
    horizontal_scroll_ =
        std::clamp(horizontal_scroll_, 0,
                   std::max(0, scrolling_total - scrolling_viewport));
    keep_cursor_visible();
}

bool Table::resize_column(std::string_view column, std::int32_t width) {
    const std::optional<std::size_t> found = find_column(column);
    if (!found.has_value()) {
        return false;
    }
    const TableColumnSpec& spec = columns_[*found];
    const std::int32_t clamped =
        std::clamp(width, spec.min_width, spec.max_width);
    if (manual_widths_[spec.key] == clamped &&
        resolved_widths_[spec.key] == clamped) {
        return false;
    }
    manual_widths_[spec.key] = clamped;
    widths_dirty_ = true;
    resolve_widths(false);
    mark_invalidated(InvalidationClass::Arrange);
    return true;
}

bool Table::request_autowidth(std::optional<std::string> column) {
    if (column.has_value()) {
        if (!find_column(*column).has_value()) {
            return false;
        }
        manual_widths_.erase(*column);
    } else {
        manual_widths_.clear();
    }
    widths_dirty_ = true;
    resolve_widths(true);
    mark_invalidated(InvalidationClass::Measure);
    return true;
}

nlohmann::json Table::capture_persistence_field(std::string_view key) const {
    if (key == "columns") {
        if (manual_widths_.empty()) {
            return "auto";
        }
        nlohmann::json widths = nlohmann::json::object();
        for (const auto& [column, width] : manual_widths_) {
            widths[column] = width;
        }
        return widths;
    }
    if (key == "column_order") {
        nlohmann::json order = nlohmann::json::array();
        for (const auto& column : columns_) {
            order.push_back(column.key);
        }
        return order;
    }
    if (key == "sort") {
        return sort_to_json(sorting_);
    }
    if (key == "selection_keys") {
        return row_selection_.keys();
    }
    return Widget::capture_persistence_field(key);
}

void Table::restore_persistence_field(std::string_view key,
                                      const nlohmann::json& value) {
    if (key == "columns") {
        if (value == "auto") {
            request_autowidth();
            return;
        }
        if (!value.is_object()) {
            throw WidgetError(
                "table.persistence: columns must be 'auto' or an object");
        }
        request_autowidth();
        for (auto it = value.begin(); it != value.end(); ++it) {
            if (!it.value().is_number_integer()) {
                throw WidgetError(
                    "table.persistence: column width must be an integer");
            }
            if (find_column(it.key()).has_value()) {
                resize_column(it.key(), it.value().get<std::int32_t>());
            }
        }
        return;
    }
    if (key == "column_order") {
        if (!value.is_array()) {
            throw WidgetError(
                "table.persistence: column order must be an array");
        }
        std::vector<TableColumnSpec> reordered;
        reordered.reserve(columns_.size());
        std::set<std::string> selected;
        for (const auto& item : value) {
            if (!item.is_string()) {
                throw WidgetError(
                    "table.persistence: column order entries must be strings");
            }
            const std::string column = item.get<std::string>();
            if (!selected.insert(column).second) {
                throw WidgetError(
                    "table.persistence: column order contains a duplicate");
            }
            const auto found = find_column(column);
            if (found.has_value()) {
                reordered.push_back(columns_[*found]);
            }
        }
        for (const auto& column : columns_) {
            if (selected.count(column.key) == 0) {
                reordered.push_back(column);
            }
        }
        if (!reordered.empty()) {
            set_columns(std::move(reordered));
        }
        return;
    }
    if (key == "sort") {
        if (!value.is_array()) {
            throw WidgetError("table.persistence: sort must be an array");
        }
        std::vector<TableSortDescriptor> restored;
        restored.reserve(value.size());
        for (const auto& item : value) {
            if (!item.is_object() || !item.contains("column") ||
                !item["column"].is_string()) {
                throw WidgetError(
                    "table.persistence: sort entry requires a column");
            }
            const std::string direction = item.value("direction", "asc");
            const std::string nulls = item.value("nulls", "last");
            if ((direction != "asc" && direction != "desc") ||
                (nulls != "first" && nulls != "last")) {
                throw WidgetError("table.persistence: sort direction or null "
                                  "policy is invalid");
            }
            restored.push_back(
                {item["column"].get<std::string>(),
                 direction == "asc" ? TableSortDirection::Asc
                                    : TableSortDirection::Desc,
                 nulls == "first" ? TableNulls::First : TableNulls::Last});
        }
        if (!set_sort(std::move(restored), false)) {
            throw WidgetError("table.persistence: sort restore was rejected");
        }
        return;
    }
    if (key == "selection_keys") {
        if (!value.is_array()) {
            throw WidgetError(
                "table.persistence: selection keys must be an array");
        }
        row_selection_.clear();
        for (const auto& item : value) {
            if (model_contains_key(item)) {
                row_selection_.select(item);
            }
        }
        announce_selection();
        return;
    }
    Widget::restore_persistence_field(key, value);
}

void Table::schedule_overflow_autowidth() {
    if (overflow_recompute_pending_) {
        if (scheduler_ != nullptr && overflow_timer_.has_value()) {
            scheduler_->cancel(*overflow_timer_);
        }
    }
    overflow_recompute_pending_ = true;
    if (scheduler_ == nullptr) {
        overflow_recompute_pending_ = false;
        widths_dirty_ = true;
        resolve_widths(true);
        mark_invalidated(InvalidationClass::Measure);
        return;
    }
    std::weak_ptr<int> guard = alive_;
    overflow_timer_ = scheduler_->call_later(
        kOverflowDebounceMs,
        [this, guard] {
            if (guard.expired()) {
                return;
            }
            overflow_timer_.reset();
            overflow_recompute_pending_ = false;
            widths_dirty_ = true;
            resolve_widths(true);
            mark_invalidated(InvalidationClass::Measure);
        },
        widget_scope());
}

void Table::note_visible_overflow() {
    if (resolved_widths_.empty() || indices_.empty()) {
        return;
    }
    const VisibleRange range = visible_range();
    const auto visible = visible_column_indices();
    const std::size_t first_visible =
        visible.empty() ? columns_.size() : visible.front();
    for (const std::size_t column_index : visible) {
        const TableColumnSpec& column = columns_[column_index];
        if (column.width.effective_kind() != layout::LengthKind::Auto ||
            manual_widths_.find(column.key) != manual_widths_.end()) {
            continue;
        }
        const std::int32_t width = resolved_widths_.at(column.key);
        for (RowIndex row = range.first; row < range.end(); ++row) {
            bool error = false;
            const nlohmann::json record = record_at(row);
            const std::string value =
                !row_renderer_.get().empty() && column_index == first_visible
                    ? render_row(record, error)
                : !row_renderer_.get().empty()
                    ? std::string()
                    : format_cell(record, column, error);
            if (static_cast<std::int32_t>(text::text_width(value)) >
                width + kOverflowSlack) {
                schedule_overflow_autowidth();
                return;
            }
        }
    }
}

std::vector<Table::PaintedColumn> Table::painted_columns() const {
    std::vector<PaintedColumn> out;
    const Rect content = content_rect();
    const auto visible = visible_column_indices();
    if (content.empty() || visible.empty()) {
        return out;
    }
    const std::size_t pinned = std::min<std::size_t>(
        static_cast<std::size_t>(pin_columns_.get()), visible.size());
    const std::int32_t gap = grid_.get() ? 1 : 0;
    std::int32_t x = content.origin.x;
    for (std::size_t position = 0; position < pinned; ++position) {
        const std::int32_t width =
            resolved_widths_.at(columns_[visible[position]].key);
        const Rect cell{x, content.origin.y, width, content.size.height};
        out.push_back(
            {visible[position], x, width, cell.intersection(content), true});
        x += width;
        if (position + 1 < visible.size()) {
            x += gap;
        }
    }
    const std::int32_t scrolling_origin = std::min(x, content.right());
    std::int32_t virtual_x = 0;
    for (std::size_t position = pinned; position < visible.size(); ++position) {
        const std::int32_t width =
            resolved_widths_.at(columns_[visible[position]].key);
        const std::int32_t cell_x =
            scrolling_origin + virtual_x - horizontal_scroll_;
        const Rect scrolling_clip{
            scrolling_origin, content.origin.y,
            std::max(0, content.right() - scrolling_origin),
            content.size.height};
        const Rect cell{cell_x, content.origin.y, width, content.size.height};
        const Rect clip =
            cell.intersection(content).intersection(scrolling_clip);
        if (!clip.empty()) {
            out.push_back({visible[position], cell_x, width, clip, false});
        }
        virtual_x += width;
        if (position + 1 < visible.size()) {
            virtual_x += gap;
        }
    }
    return out;
}

void Table::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    const std::vector<PaintedColumn> painted = painted_columns();
    const auto visible = visible_column_indices();
    const std::int32_t gap = grid_.get() ? 1 : 0;

    if (header_.get()) {
        Style header_style =
            resolved_style().merge(resolved_part_style("header"));
        header_style.attrs = header_style.attrs.with(Attr::Bold);
        for (const PaintedColumn& cell : painted) {
            const TableColumnSpec& column = columns_[cell.index];
            std::string label = column.header;
            const auto sort =
                std::find_if(sorting_.begin(), sorting_.end(),
                             [&column](const TableSortDescriptor& descriptor) {
                                 return descriptor.column == column.key;
                             });
            if (sort != sorting_.end()) {
                const std::size_t order =
                    static_cast<std::size_t>(
                        std::distance(sorting_.begin(), sort)) +
                    1;
                label += sort->direction == TableSortDirection::Asc
                             ? " \xE2\x86\x91"
                             : " \xE2\x86\x93";
                if (sorting_.size() > 1) {
                    label += std::to_string(order);
                }
            }
            if (sorting_active_) {
                label += " SORTING";
            } else if (!sort_error_.empty()) {
                label += " SORT ERROR";
            }
            Painter clipped = painter.sub_painter(cell.clip);
            clipped.fill(Rect{cell.x, content.origin.y, cell.width, 1},
                         header_style);
            clipped.write_text(
                Point{cell.x, content.origin.y},
                ellipsize(label, cell.width, layout::EllipsisPlacement::End),
                sort != sorting_.end()
                    ? header_style.merge(resolved_part_style("sort-badge"))
                    : header_style);
            painter.absorb_dropped(clipped.dropped_writes());
        }
    }

    const VisibleRange range = visible_range();
    const std::int32_t marker_offset = eviction_marker_.active() ? 1 : 0;
    if (marker_offset != 0) {
        Style marker_style = resolved_part_style("eviction");
        marker_style.attrs = marker_style.attrs.with(Attr::Dim);
        painter.write_text(
            Point{content.origin.x, rows_origin_y()},
            ellipsize(kEvictionMarkerText, content.size.width,
                      layout::EllipsisPlacement::End),
            marker_style);
    }
    for (RowIndex row = range.first; row < range.end(); ++row) {
        const std::int32_t y = rows_origin_y() + marker_offset +
                               static_cast<std::int32_t>(row - range.first);
        const nlohmann::json record = record_at(row);
        const nlohmann::json row_key = key_at(row);
        Style row_style = resolved_style();
        if (zebra_.get() && row % 2 == 1) {
            row_style = row_style.merge(resolved_part_style("zebra"));
        }
        if (row_selection_.contains(row_key)) {
            Style selected = resolved_part_style("selected");
            selected.attrs = selected.attrs.with(Attr::Reverse);
            row_style = row_style.merge(selected);
        }
        if (cursor_.key().has_value() && row == cursor_.row()) {
            Style cursor_style = resolved_part_style("cursor-row");
            cursor_style.attrs = cursor_style.attrs.with(Attr::Underline);
            row_style = row_style.merge(cursor_style);
        }

        bool row_renderer_error = false;
        const std::string rendered_row =
            !row_renderer_.get().empty()
                ? render_row(record, row_renderer_error)
                : std::string();
        for (const PaintedColumn& cell : painted) {
            const TableColumnSpec& column = columns_[cell.index];
            bool error = false;
            std::string value;
            if (!row_renderer_.get().empty()) {
                value = !visible.empty() && cell.index == visible.front()
                            ? rendered_row
                            : std::string();
                error = row_renderer_error;
            } else {
                value = format_cell(record, column, error);
            }
            if (!visible.empty() && cell.index == visible.back() &&
                extra_cells_value_ == TableExtraCellPolicy::Surface &&
                record.is_object()) {
                std::size_t surplus = 0;
                for (auto it = record.begin(); it != record.end(); ++it) {
                    if (!find_column(it.key()).has_value()) {
                        ++surplus;
                    }
                }
                if (surplus != 0) {
                    value += " [+" + std::to_string(surplus) + "]";
                }
            }

            Style cell_style = row_style;
            const nlohmann::json* cell_value = nullptr;
            if (record.is_object()) {
                const auto found = record.find(column.key);
                if (found != record.end()) {
                    cell_value = &*found;
                }
            }
            for (const TableConditionalStyle& rule : conditional_styles_) {
                if (rule.column == column.key &&
                    conditional_match(rule, cell_value)) {
                    cell_style = cell_style.merge(rule.style);
                }
            }
            if (cell_selection_.find({row_key, column.key}) !=
                cell_selection_.end()) {
                Style selected = resolved_part_style("selected");
                selected.attrs = selected.attrs.with(Attr::Reverse);
                cell_style = cell_style.merge(selected);
            }
            if (selection_mode_value_ == TableSelectionMode::Cell &&
                cursor_.key().has_value() && row == cursor_.row() &&
                cursor_column_ == column.key) {
                cell_style.attrs = cell_style.attrs.with(Attr::Reverse);
            }
            if (error) {
                Style failed = resolved_part_style("cell-error");
                failed.attrs = failed.attrs.with(Attr::Bold);
                cell_style = cell_style.merge(failed);
            }

            Painter clipped = painter.sub_painter(cell.clip);
            clipped.fill(Rect{cell.x, y, cell.width, 1}, cell_style);
            clipped.write_text(
                Point{cell.x, y},
                ellipsize(value, cell.width, layout::EllipsisPlacement::End),
                cell_style);
            painter.absorb_dropped(clipped.dropped_writes());
        }
    }

    if (grid_.get() && gap != 0) {
        Style grid_style = resolved_style();
        grid_style.attrs = grid_style.attrs.with(Attr::Dim);
        for (const PaintedColumn& cell : painted) {
            const std::int32_t separator = cell.x + cell.width;
            if (separator >= cell.clip.origin.x &&
                separator < content.right()) {
                painter.write_text(Point{separator, content.origin.y},
                                   "\xE2\x94\x82", grid_style);
                for (std::int32_t y = rows_origin_y();
                     y < rows_origin_y() + rows_height(); ++y) {
                    painter.write_text(Point{separator, y}, "\xE2\x94\x82",
                                       grid_style);
                }
            }
        }
    }

    if (show_counts_.get() && content.size.height > 0) {
        std::string count = std::to_string(indices_.size()) + "/" +
                            std::to_string(model_row_count());
        if (model_dropped() != 0) {
            count += " · " + std::to_string(model_dropped()) +
                     " dropped";
        }
        if (model_->malformed_count() != 0) {
            count += " · " + std::to_string(model_->malformed_count()) +
                     " malformed";
        }
        Style count_style = resolved_style();
        count_style.attrs = count_style.attrs.with(Attr::Dim);
        painter.write_text(Point{content.origin.x, content.bottom() - 1},
                           ellipsize(count, content.size.width,
                                     layout::EllipsisPlacement::End),
                           count_style);
    }
}

void Table::announce_filter() {
    if (!mounted()) {
        return;
    }
    emit_event(
        "table.filter_changed",
        {{"filter", filter_.get()},
         {"column_filters", column_filters_},
         {"mode", filter_mode_.get()},
         {"matched", indices_.size()},
         {"total", model_row_count()},
         {"error", filter_error_.empty() ? nlohmann::json(nullptr)
                                         : nlohmann::json(filter_error_)}});
}

void Table::announce_sort() {
    if (mounted()) {
        emit_event("table.sort_changed", {{"sort", sort_to_json(sorting_)}});
    }
}

void Table::note_model_change(data::Model&) {
    // Tail-pinning is judged against the pre-update view (a viewport at the
    // newest record stays pinned across the eviction), with the post-update
    // view as the fallback.
    pre_update_at_tail_ = at_tail();
    rebuild_index();
    note_visible_overflow();
}

Size Table::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void Table::on_arrange(layout::LayoutContext&, Rect content) {
    const bool geometry_changed = resolved_for_width_ != content.size.width;
    if (geometry_changed) {
        widths_dirty_ = true;
    }
    resolve_widths(geometry_changed);
    keep_cursor_visible();
    note_visible_overflow();
}

void Table::on_enter_presentation_state(PresentationState state) {
    if (state != PresentationState::Empty) {
        return;
    }
    cursor_.scroll_to(0, 0, {});
    scroll_.scroll_to(0, 0, {});
    set_interaction("cursor", "none");
    if (model_row_count() == 0) {
        hidden_cursor_key_.reset();
        row_selection_.clear();
        cell_selection_.clear();
        set_interaction("selected", "none");
    }
}

void Table::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void Table::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!commands_->is_registered(id)) {
            commands_->register_command(std::move(id), std::move(title),
                                        std::move(schema));
        }
    };
    ensure("table.cursor_move", "Move table cursor",
           {{"dx", commands::ArgKind::Integer, false},
            {"dy", commands::ArgKind::Integer, false}});
    ensure("table.cursor_page", "Move table cursor by pages",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("table.cursor_edge", "Move table cursor to an edge",
           {{"axis", commands::ArgKind::String, true},
            {"edge", commands::ArgKind::String, true}});
    ensure("table.select_toggle", "Toggle table selection");
    ensure("table.select_all", "Select all table records");
    ensure("table.select_clear", "Clear table selection");
    ensure("table.sort", "Sort table",
           {{"column", commands::ArgKind::String, false},
            {"key", commands::ArgKind::String, false},
            {"direction", commands::ArgKind::String, false},
            {"nulls", commands::ArgKind::String, false},
            {"multi", commands::ArgKind::Boolean, false}});
    ensure("table.filter", "Filter table",
           {{"query", commands::ArgKind::String, true},
            {"column", commands::ArgKind::String, false}});
    ensure("table.resize_column", "Resize table column",
           {{"column", commands::ArgKind::String, true},
            {"width", commands::ArgKind::Integer, true}});
    ensure("table.autowidth", "Recompute table column widths",
           {{"column", commands::ArgKind::String, false}});
    ensure("model.export", "Export model content", model_export_command_schema());

    std::weak_ptr<int> guard = alive_;
    const auto add = [this,
                      guard](std::string id, commands::CommandHandler handler,
                             commands::EnabledPredicate enabled = nullptr) {
        commands::EnabledPredicate guarded_enabled;
        if (enabled) {
            guarded_enabled = [guard, enabled = std::move(enabled)](
                                  const commands::CommandContext& context) {
                return !guard.expired() && enabled(context);
            };
        }
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()), std::move(guarded_enabled),
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "table was destroyed");
                }
                return handler(context);
            }));
    };

    add("table.cursor_move", [this](const commands::CommandContext& context) {
        move_cursor(context.args.value<std::int64_t>("dx", 0),
                    context.args.value<std::int64_t>("dy", 0));
        return commands::CommandResult::completed();
    });
    add("table.cursor_page", [this](const commands::CommandContext& context) {
        move_cursor_page(context.args.value<std::int64_t>("delta", 0));
        return commands::CommandResult::completed();
    });
    add("table.cursor_edge", [this](const commands::CommandContext& context) {
        const std::string axis = context.args.value("axis", "");
        const std::string edge = context.args.value("edge", "");
        if ((axis != "row" && axis != "column") ||
            (edge != "start" && edge != "end")) {
            return commands::CommandResult::failed(command_error(
                "cursor_edge", "axis must be row/column and edge start/end"));
        }
        move_cursor_edge(axis == "row", edge == "end");
        return commands::CommandResult::completed();
    });
    add(
        "table.select_toggle",
        [this](const commands::CommandContext&) {
            return toggle_selection()
                       ? commands::CommandResult::completed()
                       : commands::CommandResult::failed(
                             command_error("select", "selection unchanged"));
        },
        [this](const commands::CommandContext&) {
            return selection_mode_value_ != TableSelectionMode::None &&
                   cursor_.key().has_value();
        });
    add(
        "table.select_all",
        [this](const commands::CommandContext&) {
            return select_all() ? commands::CommandResult::completed()
                                : commands::CommandResult::failed(command_error(
                                      "select_all", "selection disabled"));
        },
        [this](const commands::CommandContext&) {
            return selection_mode_value_ != TableSelectionMode::None &&
                   !indices_.empty();
        });
    add("table.select_clear", [this](const commands::CommandContext&) {
        clear_selection();
        return commands::CommandResult::completed();
    });
    add("table.sort", [this](const commands::CommandContext& context) {
        const std::string column = context.args.contains("column")
                                       ? context.args.value("column", "")
                                       : context.args.value("key", "");
        std::string direction = context.args.value("direction", "cycle");
        if (direction == "ascending") {
            direction = "asc";
        } else if (direction == "descending") {
            direction = "desc";
        }
        const bool multi = context.args.value("multi", false);
        if (direction == "cycle") {
            if (!cycle_sort(column, multi)) {
                return commands::CommandResult::failed(command_error(
                    "sort", sort_error_.empty() ? "column is not sortable"
                                                : sort_error_));
            }
        } else {
            if (direction != "asc" && direction != "desc" &&
                direction != "none") {
                return commands::CommandResult::failed(command_error(
                    "sort", "direction must be asc, desc, none, or cycle"));
            }
            std::vector<TableSortDescriptor> next =
                multi ? sorting_ : std::vector<TableSortDescriptor>{};
            next.erase(std::remove_if(next.begin(), next.end(),
                                      [&column](const auto& descriptor) {
                                          return descriptor.column == column;
                                      }),
                       next.end());
            if (direction != "none") {
                const std::string nulls = context.args.value("nulls", "last");
                if (nulls != "first" && nulls != "last") {
                    return commands::CommandResult::failed(
                        command_error("sort", "nulls must be first or last"));
                }
                next.push_back(
                    {column,
                     direction == "asc" ? TableSortDirection::Asc
                                        : TableSortDirection::Desc,
                     nulls == "first" ? TableNulls::First : TableNulls::Last});
            }
            if (!set_sort(std::move(next), true)) {
                return commands::CommandResult::failed(command_error(
                    "sort", sort_error_.empty() ? "column is not sortable"
                                                : sort_error_));
            }
        }
        if (sorting_active_) {
            pending_sort_command_ =
                std::make_pair(sort_generation_, context.trace_id);
            return commands::CommandResult::pending();
        }
        return commands::CommandResult::completed(
            {{"sort", sort_to_json(sorting_)}});
    });
    add("table.filter", [this](const commands::CommandContext& context) {
        const std::string query = context.args.value("query", "");
        bool ok = true;
        const auto column = context.args.find("column");
        if (column != context.args.end()) {
            ok = set_column_filter(column->get<std::string>(), query);
        } else {
            set_filter(query);
            ok = filter_error_.empty();
        }
        return ok ? commands::CommandResult::completed(
                        {{"matched", indices_.size()}})
                  : commands::CommandResult::failed(filter_error_);
    });
    add("table.resize_column", [this](const commands::CommandContext& context) {
        const bool changed =
            resize_column(context.args.value("column", ""),
                          static_cast<std::int32_t>(
                              context.args.value<std::int64_t>("width", 0)));
        return changed ? commands::CommandResult::completed()
                       : commands::CommandResult::failed(command_error(
                             "resize_column", "unknown or unchanged column"));
    });
    add("table.autowidth", [this](const commands::CommandContext& context) {
        const auto column = context.args.find("column");
        const bool ok = request_autowidth(
            column == context.args.end()
                ? std::optional<std::string>{}
                : std::optional<std::string>{column->get<std::string>()});
        return ok ? commands::CommandResult::completed(
                        {{"widths", resolved_widths_}})
                  : commands::CommandResult::failed(
                        command_error("autowidth", "unknown column"));
    });
    add(
        "model.export",
        [this](const commands::CommandContext& context) {
            return export_controller_.start(
                context, address(), [this](persistence::ExportScope scope) {
                    persistence::ExportDataset dataset;
                    if (scope == persistence::ExportScope::WhatISee) {
                        for (const std::size_t index : visible_column_indices()) {
                            dataset.columns.push_back(columns_[index].key);
                        }
                        for (const std::size_t index : indices_) {
                            dataset.records.push_back(
                                lazy_model_ != nullptr
                                    ? lazy_model_->record_at(index)
                                    : eager_model_->buffer().at(index).record);
                        }
                    } else {
                        for (const data::ColumnMeta& column :
                             model_columns()) {
                            dataset.columns.push_back(column.name);
                        }
                        if (lazy_model_ != nullptr) {
                            // Export is an explicit user command: the full
                            // sweep materializes every logical row.
                            const std::size_t count =
                                static_cast<std::size_t>(
                                    model_row_count());
                            for (std::size_t index = 0; index < count;
                                 ++index) {
                                dataset.records.push_back(
                                    lazy_model_->record_at(index));
                            }
                        } else {
                            for (std::size_t index = 0;
                                 index < eager_model_->buffer().size();
                                 ++index) {
                                dataset.records.push_back(
                                    eager_model_->buffer().at(index).record);
                            }
                        }
                    }
                    dataset.validate();
                    return dataset;
                });
        },
        [this](const commands::CommandContext&) {
            return export_controller_.available();
        });
}

void Table::register_input_handlers() {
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
            bool handled = true;
            if (key == "Up") {
                context.dispatch_command("table.cursor_move", {{"dy", -1}});
            } else if (key == "Down") {
                context.dispatch_command("table.cursor_move", {{"dy", 1}});
            } else if (key == "Left") {
                context.dispatch_command("table.cursor_move", {{"dx", -1}});
            } else if (key == "Right") {
                context.dispatch_command("table.cursor_move", {{"dx", 1}});
            } else if (key == "PageUp") {
                context.dispatch_command("table.cursor_page", {{"delta", -1}});
            } else if (key == "PageDown") {
                context.dispatch_command("table.cursor_page", {{"delta", 1}});
            } else if (key == "Home") {
                context.dispatch_command(
                    "table.cursor_edge",
                    {{"axis", "column"}, {"edge", "start"}});
            } else if (key == "End") {
                context.dispatch_command("table.cursor_edge",
                                         {{"axis", "column"}, {"edge", "end"}});
            } else if (key == "Ctrl+Home") {
                move_cursor_edge(false, false);
                move_cursor_edge(true, false);
            } else if (key == "Ctrl+End") {
                move_cursor_edge(false, true);
                move_cursor_edge(true, true);
            } else if (key == "Space") {
                context.dispatch_command("table.select_toggle");
            } else if (key == "Enter") {
                activate_cursor();
            } else if (key == "Ctrl+A") {
                context.dispatch_command("table.select_all");
            } else if (key == "=") {
                context.dispatch_command("table.autowidth");
            } else {
                handled = false;
            }
            if (handled) {
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.wheel",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int64_t dy =
                context.event().payload.value<std::int64_t>("delta_y", 0);
            const std::int64_t dx =
                context.event().payload.value<std::int64_t>("delta_x", 0);
            if (dy != 0) {
                scroll_rows(-dy * 3);
                context.mark_handled();
            } else if (dx != 0) {
                scroll_columns(-dx * 3);
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int32_t x =
                context.event().payload.value("x", content_rect().origin.x);
            const std::int32_t y =
                context.event().payload.value("y", content_rect().origin.y);
            const std::vector<PaintedColumn> painted = painted_columns();
            for (const PaintedColumn& cell : painted) {
                if (std::abs(x - (cell.x + cell.width)) == 0 &&
                    y >= content_rect().origin.y &&
                    y < content_rect().bottom()) {
                    resizing_column_ = cell.index;
                    resize_start_x_ = x;
                    resize_start_width_ = cell.width;
                    context.mark_handled();
                    return;
                }
            }
            for (const PaintedColumn& cell : painted) {
                if (x < cell.clip.left() || x >= cell.clip.right()) {
                    continue;
                }
                if (header_.get() && y == content_rect().origin.y) {
                    cycle_sort(columns_[cell.index].key, false);
                    context.mark_handled();
                    return;
                }
                if (y >= rows_origin_y() &&
                    y < rows_origin_y() + rows_height()) {
                    const RowIndex row =
                        scroll_.row() +
                        static_cast<RowIndex>(y - rows_origin_y());
                    if (row < indices_.size()) {
                        click_cell(row, columns_[cell.index].key);
                        context.mark_handled();
                    }
                    return;
                }
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.moved",
        [this, guard](events::EventContext& context) {
            if (guard.expired() || !resizing_column_.has_value()) {
                return;
            }
            const std::int32_t x =
                context.event().payload.value("x", resize_start_x_);
            resize_column(columns_[*resizing_column_].key,
                          resize_start_width_ + x - resize_start_x_);
            context.mark_handled();
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.released",
        [this, guard](events::EventContext& context) {
            if (!guard.expired() && resizing_column_.has_value()) {
                resizing_column_.reset();
                context.mark_handled();
            }
        }));
}

void Table::on_mount() {
    scheduler_ = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (sort_executor_ == nullptr) {
        sort_executor_ = default_table_sort_executor();
    }
    renderers_ = tree() != nullptr ? tree()->item_renderer_registry() : nullptr;
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    if (tree() != nullptr && commands_ != nullptr &&
        tree()->export_service() != nullptr &&
        tree()->operator_audit_log() != nullptr) {
        export_controller_.attach(
            tree()->queue(), *commands_, *tree()->export_service(),
            *tree()->operator_audit_log(), tree()->scheduler(), widget_scope(),
            "table");
    }
    register_commands();
    register_input_handlers();
    rebuild_index();
}

void Table::on_unmount() { detach_runtime_services(); }

void Table::detach_runtime_services() {
    export_controller_.detach("table was unmounted");
    if (scheduler_ != nullptr && sort_timeout_timer_.has_value()) {
        scheduler_->cancel(*sort_timeout_timer_);
    }
    if (scheduler_ != nullptr && overflow_timer_.has_value()) {
        scheduler_->cancel(*overflow_timer_);
    }
    if (commands_ != nullptr) {
        if (pending_sort_command_.has_value()) {
            commands_->complete(
                pending_sort_command_->second,
                commands::CommandResult::failed("table was unmounted"));
            pending_sort_command_.reset();
        }
        for (const std::uint64_t id : command_handlers_) {
            commands_->remove_handler(id);
        }
    }
    if (router_ != nullptr) {
        for (const std::uint64_t id : router_handlers_) {
            router_->remove_handler(id);
        }
    }
    sort_timeout_timer_.reset();
    overflow_timer_.reset();
    overflow_recompute_pending_ = false;
    if (sorting_active_) {
        ++sort_counters_.late_discarded;
    }
    ++sort_generation_;
    sorting_active_ = false;
    set_interaction("sorting", "idle");
    resizing_column_.reset();
    command_handlers_.clear();
    router_handlers_.clear();
    scheduler_ = nullptr;
    renderers_ = nullptr;
    commands_ = nullptr;
    router_ = nullptr;
    alive_ = std::make_shared<int>(0);
}

nlohmann::json Table::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    nlohmann::json column_json = nlohmann::json::array();
    for (const TableColumnSpec& column : columns_) {
        const auto width = resolved_widths_.find(column.key);
        const auto manual = manual_widths_.find(column.key);
        column_json.push_back({
            {"key", column.key},
            {"header", column.header},
            {"type", column.type},
            {"width", layout::to_string(column.width)},
            {"min_width", column.min_width},
            {"max_width", column.max_width},
            {"resolved_width", width == resolved_widths_.end()
                                   ? nlohmann::json(nullptr)
                                   : nlohmann::json(width->second)},
            {"manual_width", manual == manual_widths_.end()
                                 ? nlohmann::json(nullptr)
                                 : nlohmann::json(manual->second)},
            {"hidden", column.hidden},
            {"sortable", column.sortable},
            {"filterable", column.filterable},
            {"cell_renderer", column.cell_renderer},
        });
    }

    nlohmann::json selected_cells = nlohmann::json::array();
    for (const TableCellKey& cell : cell_selection_) {
        selected_cells.push_back({{"row", cell.row}, {"column", cell.column}});
    }

    nlohmann::json rows = nlohmann::json::array();
    const VisibleRange range = visible_range();
    const auto visible = visible_column_indices();
    for (RowIndex row = range.first; row < range.end(); ++row) {
        nlohmann::json cells = nlohmann::json::array();
        const nlohmann::json record = record_at(row);
        const nlohmann::json row_key = key_at(row);
        for (std::size_t position = 0; position < visible.size(); ++position) {
            const std::size_t column_index = visible[position];
            const TableColumnSpec& column = columns_[column_index];
            bool error = false;
            std::string value = format_cell(record, column, error);
            cells.push_back({
                {"role", "cell"},
                {"column", column.key},
                {"column_header", column.header},
                {"column_index", position + 1},
                {"label", std::move(value)},
                {"error", error},
                {"selected", cell_selection_.find({row_key, column.key}) !=
                                 cell_selection_.end()},
                {"cursor", cursor_.key().has_value() && row == cursor_.row() &&
                               cursor_column_ == column.key},
            });
        }
        rows.push_back({
            {"role", "row"},
            {"name", row_key.is_string() ? row_key.get<std::string>() : ""},
            {"row_key", row_key},
            {"row_index", row + 1},
            {"row_count", indices_.size()},
            {"position_in_set", row + 1},
            {"set_size", indices_.size()},
            {"selected", row_selection_.contains(row_key)},
            {"cursor", cursor_.key().has_value() && row == cursor_.row()},
            {"cells", std::move(cells)},
        });
    }

    nlohmann::json headers = nlohmann::json::array();
    for (std::size_t position = 0; position < visible.size(); ++position) {
        const TableColumnSpec& column = columns_[visible[position]];
        const auto sort =
            std::find_if(sorting_.begin(), sorting_.end(),
                         [&column](const TableSortDescriptor& descriptor) {
                             return descriptor.column == column.key;
                         });
        headers.push_back({
            {"role", "column-header"},
            {"column", column.key},
            {"label", column.header},
            {"column_index", position + 1},
            {"sort",
             sort == sorting_.end()
                 ? nlohmann::json(nullptr)
                 : nlohmann::json(sort->direction == TableSortDirection::Asc
                                      ? "ascending"
                                      : "descending")},
        });
    }

    out["accessibility"] = {
        {"role", "grid"},
        {"row_count", indices_.size()},
        {"column_count", visible.size()},
        {"headers", std::move(headers)},
        {"rows", std::move(rows)},
        {"description",
         filter_.get().empty() && column_filters_.empty()
             ? nlohmann::json(nullptr)
             : nlohmann::json(std::to_string(indices_.size()) + " of " +
                              std::to_string(model_row_count()) + " rows")},
    };
    const std::optional<nlohmann::json> logical_cursor = cursor_identity();
    out["table"] = {
        {"model", model_->id()},
        {"row_key", model_->declared_key()},
        {"model_size", model_row_count()},
        {"visible_size", indices_.size()},
        {"columns", std::move(column_json)},
        {"header", header_.get()},
        {"grid", grid_.get()},
        {"zebra", zebra_.get()},
        {"selection_mode", selection_mode_.get()},
        {"sort", sort_to_json(sorting_)},
        {"sorting_active", sorting_active_},
        {"sort_error", sort_error_.empty() ? nlohmann::json(nullptr)
                                           : nlohmann::json(sort_error_)},
        {"sort_worker",
         {{"timeout_ms", sort_timeout_ms_},
          {"submitted", sort_counters_.submitted},
          {"rejected", sort_counters_.rejected},
          {"completed", sort_counters_.completed},
          {"queue_rejected", sort_queue_rejected_->load()},
          {"timed_out", sort_counters_.timed_out},
          {"late_discarded", sort_counters_.late_discarded}}},
        {"filter", filter_.get()},
        {"filter_mode", filter_mode_.get()},
        {"column_filters", column_filters_},
        {"filter_error", filter_error_.empty() ? nlohmann::json(nullptr)
                                               : nlohmann::json(filter_error_)},
        {"renderer_configuration_error", renderer_configuration_error_},
        {"pin_columns", pin_columns_.get()},
        {"show_counts", show_counts_.get()},
        {"model_counters",
         lazy_model_ != nullptr
             ? nlohmann::json{{"capacity", nullptr},
                               {"eviction", "none"},
                               {"dropped", 0},
                               {"ingested", 0},
                               {"summarized", 0},
                               {"malformed", 0},
                               {"key_collisions", 0},
                               {"materialized",
                                lazy_model_->materialized_total()}}
             : nlohmann::json{
                 {"capacity", eager_model_->buffer().capacity()},
                 {"eviction", data::to_string(eager_model_->buffer().policy())},
                 {"dropped", eager_model_->buffer().dropped()},
                 {"ingested", eager_model_->buffer().ingested()},
                 {"summarized", eager_model_->buffer().summarized()},
                 {"malformed", model_->malformed_count()},
                 {"key_collisions", model_->key_collisions()}}},
        {"row_renderer", row_renderer_.get()},
        {"extra_cells", extra_cells_.get()},
        {"cursor_key", logical_cursor.has_value() ? *logical_cursor
                                                  : nlohmann::json(nullptr)},
        {"cursor_visible_key",
         cursor_.key().has_value() ? *cursor_.key() : nlohmann::json(nullptr)},
        {"cursor_row", cursor_.row()},
        {"cursor_column", cursor_column_},
        {"row_selection", row_selection_.keys()},
        {"cell_selection", std::move(selected_cells)},
        {"scroll_key",
         scroll_.key().has_value() ? *scroll_.key() : nlohmann::json(nullptr)},
        {"scroll_row", scroll_.row()},
        {"eviction_marker",
         {{"active", eviction_marker_.active()},
          {"text", kEvictionMarkerText},
          {"anchor_key",
           eviction_marker_.anchor_key().is_null()
               ? nlohmann::json(nullptr)
               : eviction_marker_.anchor_key()},
          {"events", eviction_marker_.events()},
          {"under_scroll", eviction_marker_.under_scroll()}}},
        {"horizontal_scroll", horizontal_scroll_},
        {"auto_sample_bound", auto_sample_bound_},
        {"sampled_rows", sampled_row_count_},
        {"overflow_recompute_pending", overflow_recompute_pending_},
        {"conditional_style_rules", conditional_styles_.size()},
        {"visible_range",
         {{"first", range.first},
          {"count", range.count},
          {"overscan_first", range.overscan_first},
          {"overscan_count", range.overscan_count}}},
    };
    return out;
}

} // namespace avui::widgets
