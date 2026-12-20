// Declarative binding-graph construction (AVUI-CFG-027/028,
// AVUI-DAT-032/033/034/037).
#include <avui/config/binding_runtime.hpp>

#include <algorithm>
#include <deque>
#include <map>
#include <set>
#include <stdexcept>
#include <utility>
#include <vector>

#include <avui/data/manager.hpp>
#include <avui/layout/units.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/markdown_view.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

std::string error_message(std::string_view binding_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.binding-construction";
    if (!binding_id.empty()) {
        message += ": binding '" + std::string(binding_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view binding_id,
                       std::string_view object_path, std::string detail) {
    throw BindingConstructionError(std::string(binding_id),
                                   std::string(object_path),
                                   std::move(detail));
}

data::PropertyAdapter write_adapter(
    std::string type, std::function<json()> current,
    std::function<void(const json&)> assign) {
    data::PropertyAdapter adapter;
    adapter.type = std::move(type);
    adapter.current = std::move(current);
    adapter.assign = [assign = std::move(assign)](const json& value,
                                                  std::string& error) {
        try {
            assign(value);
            return true;
        } catch (const std::exception& failure) {
            error = failure.what();
            return false;
        }
    };
    return adapter;
}

class StreamTextProjection {
  public:
    explicit StreamTextProjection(widgets::TextView& view)
        : view_(view), markdown_(dynamic_cast<widgets::markdown_view*>(&view)) {}

    bool assign(const json& value, std::string& error) {
        std::deque<Record> current;
        if (!decode(value, current, error)) {
            return false;
        }
        // TextBuffer also enforces its own line bound. If it evicted between
        // model deliveries, its visible front no longer necessarily matches
        // our record boundary accounting, so re-project the authoritative
        // model window instead of consuming the wrong retained lines.
        if (initialized_ &&
            (!incremental_safe_ ||
             view_.buffer().revision() != observed_revision_ ||
             view_.buffer().dropped_lines() != observed_dropped_lines_)) {
            rebuild(current);
            records_ = std::move(current);
            observe_buffer();
            return true;
        }
        if (!initialized_) {
            rebuild(current);
            initialized_ = true;
            records_ = std::move(current);
            observe_buffer();
            return true;
        }
        if (current.empty()) {
            if (!records_.empty()) {
                rebuild(current);
            }
            records_.clear();
            observe_buffer();
            return true;
        }
        if (records_.empty()) {
            const std::uint64_t dropped_before =
                view_.buffer().dropped_lines();
            append(current.begin(), current.end());
            incremental_safe_ =
                view_.buffer().dropped_lines() == dropped_before;
            records_ = std::move(current);
            observe_buffer();
            return true;
        }

        const auto retained = std::find_if(
            records_.begin(), records_.end(), [&](const Record& record) {
                return record.sequence == current.front().sequence;
            });
        // A Markdown record may contribute zero or several display lines.
        // Re-project on eviction to drop its blocks, links and anchors together.
        if (retained == records_.end() ||
            (markdown_ && retained != records_.begin())) {
            rebuild(current);
            records_ = std::move(current);
            observe_buffer();
            return true;
        }
        const std::size_t removed = static_cast<std::size_t>(
            std::distance(records_.begin(), retained));
        const std::size_t old_remaining = records_.size() - removed;
        if (current.size() < old_remaining) {
            rebuild(current);
            records_ = std::move(current);
            observe_buffer();
            return true;
        }
        for (std::size_t index = 0; index < old_remaining; ++index) {
            const Record& before = records_[removed + index];
            const Record& after = current[index];
            if (before.sequence != after.sequence ||
                before.text != after.text) {
                rebuild(current);
                records_ = std::move(current);
                observe_buffer();
                return true;
            }
        }

        std::size_t removed_lines = 0;
        for (std::size_t index = 0; index < removed; ++index) {
            removed_lines += records_[index].lines;
        }
        const std::uint64_t dropped_before = view_.buffer().dropped_lines();
        const std::size_t actually_removed =
            view_.buffer().consume_front_lines(removed_lines);
        if (actually_removed != removed_lines) {
            rebuild(current);
            records_ = std::move(current);
            observe_buffer();
            return true;
        }
        append(current.begin() + static_cast<std::ptrdiff_t>(old_remaining),
               current.end());
        incremental_safe_ =
            view_.buffer().dropped_lines() ==
            dropped_before + static_cast<std::uint64_t>(actually_removed);
        records_ = std::move(current);
        observe_buffer();
        return true;
    }

  private:
    struct Record {
        std::uint64_t sequence = 0;
        std::string text;
        std::size_t lines = 0;
    };

    static std::string render_record(const json& record) {
        std::string rendered =
            record.is_string() ? record.get<std::string>() : record.dump();
        if (rendered.empty() || rendered.back() != '\n') {
            rendered.push_back('\n');
        }
        return rendered;
    }

    bool decode(const json& value, std::deque<Record>& records,
                std::string& error) const {
        if (!value.is_object() || !value.contains("records") ||
            !value.at("records").is_array()) {
            error = "text-view.model: expected a stream-model projection";
            return false;
        }
        for (std::size_t index = 0; index < value.at("records").size();
             ++index) {
            const json& item = value.at("records")[index];
            if (!item.is_object() || !item.contains("seq") ||
                (!item.at("seq").is_number_unsigned() &&
                 !item.at("seq").is_number_integer()) ||
                !item.contains("record")) {
                error = "text-view.model.records/" + std::to_string(index) +
                        ": expected {seq, record}";
                return false;
            }
            if (!item.at("seq").is_number_unsigned() &&
                item.at("seq").get<std::int64_t>() < 0) {
                error = "text-view.model.records/" + std::to_string(index) +
                        ": seq must be non-negative";
                return false;
            }
            Record record;
            record.sequence = item.at("seq").get<std::uint64_t>();
            const auto& payload = item.at("record");
            record.text = render_record(
                markdown_ && payload.is_object() && payload.contains("text") &&
                        payload.at("text").is_string()
                    ? payload.at("text")
                    : payload);
            record.lines = static_cast<std::size_t>(
                std::count(record.text.begin(), record.text.end(), '\n'));
            records.push_back(std::move(record));
        }
        return true;
    }

    template <typename Iterator>
    void append(Iterator begin, Iterator end) {
        for (auto record = begin; record != end; ++record) {
            if (markdown_) {
                markdown_->append_markdown(record->text);
            } else {
                view_.append_bytes(record->text);
            }
        }
    }

    void rebuild(const std::deque<Record>& records) {
        const std::uint64_t dropped_before = view_.buffer().dropped_lines();
        if (markdown_) {
            markdown_->set_markdown("");
        } else {
            view_.set_text("");
        }
        append(records.begin(), records.end());
        incremental_safe_ =
            view_.buffer().dropped_lines() == dropped_before;
    }

    void observe_buffer() {
        observed_revision_ = view_.buffer().revision();
        observed_dropped_lines_ = view_.buffer().dropped_lines();
    }

    widgets::TextView& view_;
    widgets::markdown_view* markdown_;
    std::deque<Record> records_;
    std::uint64_t observed_revision_ = 0;
    std::uint64_t observed_dropped_lines_ = 0;
    bool incremental_safe_ = true;
    bool initialized_ = false;
};

data::PropertyAdapter stream_text_adapter(widgets::TextView& view) {
    auto projection = std::make_shared<StreamTextProjection>(view);
    data::PropertyAdapter adapter;
    adapter.type = "object";
    adapter.current = [] { return json(nullptr); };
    adapter.assign = [projection = std::move(projection)](
                         const json& value, std::string& error) {
        return projection->assign(value, error);
    };
    return adapter;
}

std::int32_t binding_int32(const json& value, std::string_view name) {
    if (!value.is_number_integer() && !value.is_number_unsigned()) {
        throw data::BindingError(std::string(name) +
                                 ": expected an integer");
    }
    try {
        return value.get<std::int32_t>();
    } catch (const json::exception& error) {
        throw data::BindingError(std::string(name) + ": " + error.what());
    }
}

bool binding_bool(const json& value, std::string_view name) {
    if (!value.is_boolean()) {
        throw data::BindingError(std::string(name) +
                                 ": expected a boolean");
    }
    return value.get<bool>();
}

std::string binding_string(const json& value, std::string_view name) {
    if (!value.is_string()) {
        throw data::BindingError(std::string(name) + ": expected a string");
    }
    return value.get<std::string>();
}

std::vector<layout::Length> binding_lengths(const json& value,
                                            std::string_view name) {
    if (!value.is_array()) {
        throw data::BindingError(std::string(name) + ": expected an array");
    }
    std::vector<layout::Length> result;
    result.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        try {
            result.push_back(layout::length_from_json(value[index]));
        } catch (const std::exception& error) {
            throw data::BindingError(std::string(name) + "/" +
                                     std::to_string(index) + ": " +
                                     error.what());
        }
    }
    return result;
}

json lengths_json(const std::vector<layout::Length>& values) {
    json result = json::array();
    for (const layout::Length& value : values) {
        result.push_back(layout::to_json(value));
    }
    return result;
}

widgets::TableColumnSpec binding_table_column(const json& value,
                                              std::size_t index) {
    const std::string prefix = "table.columns/" + std::to_string(index);
    if (!value.is_object()) {
        throw data::BindingError(prefix + ": expected an object");
    }
    static const std::set<std::string> members = {
        "cell_renderer", "filterable", "header",     "hidden",
        "key",           "max_width",  "min_width", "missing_text",
        "sortable",      "type",       "width"};
    for (auto member = value.begin(); member != value.end(); ++member) {
        if (members.count(member.key()) == 0) {
            throw data::BindingError(prefix + ": unknown member '" +
                                     member.key() + "'");
        }
    }
    const auto key = value.find("key");
    if (key == value.end()) {
        throw data::BindingError(prefix + ": key is required");
    }
    widgets::TableColumnSpec column;
    column.key = binding_string(*key, prefix + ".key");
    if (value.contains("header")) {
        column.header = binding_string(value.at("header"), prefix + ".header");
    }
    if (value.contains("type")) {
        column.type = binding_string(value.at("type"), prefix + ".type");
    }
    if (value.contains("width")) {
        try {
            column.width = layout::length_from_json(value.at("width"));
        } catch (const std::exception& error) {
            throw data::BindingError(prefix + ".width: " + error.what());
        }
    }
    if (value.contains("min_width")) {
        column.min_width =
            binding_int32(value.at("min_width"), prefix + ".min_width");
    }
    if (value.contains("max_width")) {
        column.max_width =
            binding_int32(value.at("max_width"), prefix + ".max_width");
    }
    if (value.contains("hidden")) {
        column.hidden =
            binding_bool(value.at("hidden"), prefix + ".hidden");
    }
    if (value.contains("sortable")) {
        column.sortable =
            binding_bool(value.at("sortable"), prefix + ".sortable");
    }
    if (value.contains("filterable")) {
        column.filterable =
            binding_bool(value.at("filterable"), prefix + ".filterable");
    }
    if (value.contains("missing_text")) {
        column.missing_text = binding_string(value.at("missing_text"),
                                             prefix + ".missing_text");
    }
    if (value.contains("cell_renderer")) {
        column.cell_renderer = binding_string(value.at("cell_renderer"),
                                              prefix + ".cell_renderer");
    }
    return column;
}

std::vector<widgets::TableColumnSpec>
binding_table_columns(const json& value, widgets::Table& table) {
    if (!value.is_array()) {
        throw data::BindingError("table.columns: expected an array");
    }
    std::vector<widgets::TableColumnSpec> columns;
    if (value.empty()) {
        const std::vector<data::ColumnMeta> &model_columns =
            table.lazy_model() != nullptr ? table.lazy_model()->columns()
                                          : table.model().columns();
        columns.reserve(model_columns.size());
        for (const data::ColumnMeta& meta : model_columns) {
            widgets::TableColumnSpec column;
            column.key = meta.name;
            column.header = meta.header.empty() ? meta.name : meta.header;
            column.type = meta.type;
            column.sortable = meta.sortable;
            column.filterable = meta.filterable;
            column.hidden = meta.hidden;
            try {
                column.width = layout::parse_length(meta.width_policy);
            } catch (const layout::UnitError&) {
                column.width = layout::Length::auto_();
            }
            columns.push_back(std::move(column));
        }
        return columns;
    }
    columns.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        columns.push_back(binding_table_column(value[index], index));
    }
    return columns;
}

json table_columns_json(const widgets::Table& table) {
    json result = json::array();
    for (const widgets::TableColumnSpec& column : table.columns()) {
        result.push_back({{"key", column.key},
                          {"header", column.header},
                          {"type", column.type},
                          {"width", layout::to_json(column.width)},
                          {"min_width", column.min_width},
                          {"max_width", column.max_width},
                          {"hidden", column.hidden},
                          {"sortable", column.sortable},
                          {"filterable", column.filterable},
                          {"missing_text", column.missing_text},
                          {"cell_renderer", column.cell_renderer}});
    }
    return result;
}

std::vector<widgets::TableSortDescriptor>
binding_table_sort(const json& value) {
    if (!value.is_array()) {
        throw data::BindingError("table.sort: expected an array");
    }
    std::vector<widgets::TableSortDescriptor> result;
    result.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        const json& item = value[index];
        const std::string prefix = "table.sort/" + std::to_string(index);
        if (!item.is_object()) {
            throw data::BindingError(prefix + ": expected an object");
        }
        static const std::set<std::string> members = {"column", "direction",
                                                       "nulls"};
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (members.count(member.key()) == 0) {
                throw data::BindingError(prefix + ": unknown member '" +
                                         member.key() + "'");
            }
        }
        const auto column = item.find("column");
        if (column == item.end()) {
            throw data::BindingError(prefix + ": column is required");
        }
        widgets::TableSortDescriptor descriptor;
        descriptor.column = binding_string(*column, prefix + ".column");
        const std::string direction = item.value("direction", "asc");
        if (direction == "asc") {
            descriptor.direction = widgets::TableSortDirection::Asc;
        } else if (direction == "desc") {
            descriptor.direction = widgets::TableSortDirection::Desc;
        } else {
            throw data::BindingError(prefix +
                                     ".direction: expected asc or desc");
        }
        const std::string nulls = item.value("nulls", "last");
        if (nulls == "first") {
            descriptor.nulls = widgets::TableNulls::First;
        } else if (nulls == "last") {
            descriptor.nulls = widgets::TableNulls::Last;
        } else {
            throw data::BindingError(prefix +
                                     ".nulls: expected first or last");
        }
        result.push_back(std::move(descriptor));
    }
    return result;
}

json table_sort_json(const widgets::Table& table) {
    json result = json::array();
    for (const widgets::TableSortDescriptor& descriptor : table.sorting()) {
        result.push_back(
            {{"column", descriptor.column},
             {"direction",
              descriptor.direction == widgets::TableSortDirection::Asc
                  ? "asc"
                  : "desc"},
             {"nulls", descriptor.nulls == widgets::TableNulls::First
                           ? "first"
                           : "last"}});
    }
    return result;
}

void expose_builtin_write_adapters(data::WidgetBindingRegistry& registry,
                                   const std::string& id, Widget& widget) {
    if (auto* stack = dynamic_cast<widgets::Stack*>(&widget)) {
        registry.expose(
            id, "axis",
            write_adapter(
                "string",
                [stack] {
                    return stack->axis() == layout::Axis::Horizontal
                               ? json("horizontal")
                               : json("vertical");
                },
                [stack](const json& value) {
                    const std::string axis = binding_string(value, "stack.axis");
                    if (axis != "horizontal" && axis != "vertical") {
                        throw data::BindingError(
                            "stack.axis: expected horizontal or vertical");
                    }
                    stack->set_axis(axis == "horizontal"
                                        ? layout::Axis::Horizontal
                                        : layout::Axis::Vertical);
                }));
        registry.expose(
            id, "gap",
            write_adapter("int", [stack] { return json(stack->gap()); },
                          [stack](const json& value) {
                              const std::int32_t gap =
                                  binding_int32(value, "stack.gap");
                              if (gap < 0) {
                                  throw data::BindingError(
                                      "stack.gap: expected a non-negative integer");
                              }
                              stack->set_gap(gap);
                          }));
        registry.expose(
            id, "cross_fill",
            write_adapter("bool",
                          [stack] { return json(stack->cross_fill()); },
                          [stack](const json& value) {
                              stack->set_cross_fill(
                                  binding_bool(value, "stack.cross_fill"));
                          }));
        registry.expose(
            id, "tracks",
            write_adapter("array",
                          [stack] { return lengths_json(stack->tracks()); },
                          [stack](const json& value) {
                              stack->set_tracks(
                                  binding_lengths(value, "stack.tracks"));
                          }));
    } else if (auto* flex = dynamic_cast<widgets::Flex*>(&widget)) {
        registry.expose(
            id, "axis",
            write_adapter(
                "string",
                [flex] {
                    return flex->axis() == layout::Axis::Horizontal
                               ? json("horizontal")
                               : json("vertical");
                },
                [flex](const json& value) {
                    const std::string axis = binding_string(value, "flex.axis");
                    if (axis != "horizontal" && axis != "vertical") {
                        throw data::BindingError(
                            "flex.axis: expected horizontal or vertical");
                    }
                    flex->set_axis(axis == "horizontal"
                                       ? layout::Axis::Horizontal
                                       : layout::Axis::Vertical);
                }));
        registry.expose(
            id, "gap",
            write_adapter("int", [flex] { return json(flex->gap()); },
                          [flex](const json& value) {
                              const std::int32_t gap =
                                  binding_int32(value, "flex.gap");
                              if (gap < 0) {
                                  throw data::BindingError(
                                      "flex.gap: expected a non-negative integer");
                              }
                              flex->set_gap(gap);
                          }));
        registry.expose(
            id, "justify",
            write_adapter(
                "string",
                [flex] { return json(layout::to_string(flex->justify())); },
                [flex](const json& value) {
                    const std::string justify =
                        binding_string(value, "flex.justify");
                    if (justify == "start") {
                        flex->set_justify(layout::FlexJustify::Start);
                    } else if (justify == "center") {
                        flex->set_justify(layout::FlexJustify::Center);
                    } else if (justify == "end") {
                        flex->set_justify(layout::FlexJustify::End);
                    } else if (justify == "space-between") {
                        flex->set_justify(layout::FlexJustify::SpaceBetween);
                    } else {
                        throw data::BindingError(
                            "flex.justify: expected start, center, end, or space-between");
                    }
                }));
        registry.expose(
            id, "align_items",
            write_adapter(
                "string",
                [flex] { return json(layout::to_string(flex->align_items())); },
                [flex](const json& value) {
                    const std::string align =
                        binding_string(value, "flex.align_items");
                    if (align == "stretch") {
                        flex->set_align_items(layout::FlexAlign::Stretch);
                    } else if (align == "start") {
                        flex->set_align_items(layout::FlexAlign::Start);
                    } else if (align == "center") {
                        flex->set_align_items(layout::FlexAlign::Center);
                    } else if (align == "end") {
                        flex->set_align_items(layout::FlexAlign::End);
                    } else {
                        throw data::BindingError(
                            "flex.align_items: expected stretch, start, center, or end");
                    }
                }));
        registry.expose(
            id, "items",
            write_adapter(
                "array",
                [flex] {
                    json result = json::array();
                    for (const layout::FlexItem& item : flex->items()) {
                        result.push_back({{"grow", item.grow},
                                          {"shrink", item.shrink},
                                          {"align_self",
                                           layout::to_string(item.align_self)}});
                    }
                    return result;
                },
                [flex](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "flex.items: expected an array");
                    }
                    if (value.size() > 4096) {
                        throw data::BindingError(
                            "flex.items: at most 4096 items are allowed");
                    }
                    std::vector<layout::FlexItem> items;
                    items.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const json& item = value[index];
                        const std::string prefix =
                            "flex.items/" + std::to_string(index);
                        if (!item.is_object()) {
                            throw data::BindingError(prefix +
                                                     ": expected an object");
                        }
                        static const std::set<std::string> members = {
                            "align_self", "grow", "shrink"};
                        for (auto member = item.begin(); member != item.end();
                             ++member) {
                            if (members.count(member.key()) == 0) {
                                throw data::BindingError(
                                    prefix + ": unknown member '" +
                                    member.key() + "'");
                            }
                        }
                        const std::int32_t grow =
                            item.contains("grow")
                                ? binding_int32(item.at("grow"), prefix + ".grow")
                                : 0;
                        const std::int32_t shrink =
                            item.contains("shrink")
                                ? binding_int32(item.at("shrink"),
                                                prefix + ".shrink")
                                : 1;
                        const std::string align =
                            item.contains("align_self")
                                ? binding_string(item.at("align_self"),
                                                 prefix + ".align_self")
                                : "auto";
                        layout::FlexAlign alignment = layout::FlexAlign::Auto;
                        if (align == "stretch") {
                            alignment = layout::FlexAlign::Stretch;
                        } else if (align == "start") {
                            alignment = layout::FlexAlign::Start;
                        } else if (align == "center") {
                            alignment = layout::FlexAlign::Center;
                        } else if (align == "end") {
                            alignment = layout::FlexAlign::End;
                        } else if (align != "auto") {
                            throw data::BindingError(
                                prefix +
                                ".align_self: expected auto, stretch, start, center, or end");
                        }
                        items.push_back({grow, shrink, alignment});
                    }
                    flex->set_items(std::move(items));
                }));
    } else if (auto* split = dynamic_cast<widgets::SplitPane*>(&widget)) {
        registry.expose(
            id, "axis",
            write_adapter(
                "string",
                [split] {
                    return split->axis() == layout::Axis::Horizontal
                               ? json("horizontal")
                               : json("vertical");
                },
                [split](const json& value) {
                    const std::string axis =
                        binding_string(value, "split.axis");
                    if (axis != "horizontal" && axis != "vertical") {
                        throw data::BindingError(
                            "split.axis: expected horizontal or vertical");
                    }
                    split->set_axis(axis == "horizontal"
                                        ? layout::Axis::Horizontal
                                        : layout::Axis::Vertical);
                }));
        const auto parse_values = [](const json& value,
                                     const std::string& property) {
            if (!value.is_array()) {
                throw data::BindingError(property + ": expected an array");
            }
            if (value.size() > widgets::kMaxSplitChildren) {
                throw data::BindingError(
                    property + ": at most 4096 entries are allowed");
            }
            std::vector<std::int32_t> result;
            result.reserve(value.size());
            for (std::size_t index = 0; index < value.size(); ++index) {
                const std::int32_t item = binding_int32(
                    value[index], property + "/" + std::to_string(index));
                if (item < 1 || item > layout::kMaxSplitWeight) {
                    throw data::BindingError(
                        property + "/" + std::to_string(index) +
                        ": expected an integer in [1, 1000000]");
                }
                result.push_back(item);
            }
            return result;
        };
        registry.expose(
            id, "weights",
            write_adapter(
                "array", [split] { return json(split->weights()); },
                [split, parse_values](const json& value) {
                    split->set_weights(parse_values(value, "split.weights"));
                }));
        registry.expose(
            id, "minima",
            write_adapter(
                "array", [split] { return json(split->minima()); },
                [split, parse_values](const json& value) {
                    split->set_minima(parse_values(value, "split.minima"));
                }));
    } else if (auto* grid = dynamic_cast<widgets::Grid*>(&widget)) {
        registry.expose(
            id, "rows",
            write_adapter("array", [grid] { return lengths_json(grid->rows()); },
                          [grid](const json& value) {
                              grid->set_rows(binding_lengths(value, "grid.rows"));
                          }));
        registry.expose(
            id, "columns",
            write_adapter(
                "array", [grid] { return lengths_json(grid->columns()); },
                [grid](const json& value) {
                    grid->set_columns(binding_lengths(value, "grid.columns"));
                }));
        registry.expose(
            id, "row_gap",
            write_adapter("int", [grid] { return json(grid->row_gap()); },
                          [grid](const json& value) {
                              const std::int32_t gap =
                                  binding_int32(value, "grid.row_gap");
                              if (gap < 0) {
                                  throw data::BindingError(
                                      "grid.row_gap: expected a non-negative integer");
                              }
                              grid->set_gaps(gap, grid->column_gap());
                          }));
        registry.expose(
            id, "column_gap",
            write_adapter("int", [grid] { return json(grid->column_gap()); },
                          [grid](const json& value) {
                              const std::int32_t gap =
                                  binding_int32(value, "grid.column_gap");
                              if (gap < 0) {
                                  throw data::BindingError(
                                      "grid.column_gap: expected a non-negative integer");
                              }
                              grid->set_gaps(grid->row_gap(), gap);
                          }));
        registry.expose(
            id, "placements",
            write_adapter(
                "array",
                [grid] {
                    json result = json::array();
                    for (const layout::GridPlacement& placement :
                         grid->placements()) {
                        result.push_back(
                            {{"row", placement.row},
                             {"column", placement.column},
                             {"row_span", placement.row_span},
                             {"column_span", placement.column_span}});
                    }
                    return result;
                },
                [grid](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "grid.placements: expected an array");
                    }
                    if (value.size() > 4096) {
                        throw data::BindingError(
                            "grid.placements: at most 4096 placements are allowed");
                    }
                    std::vector<layout::GridPlacement> placements;
                    placements.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const json& item = value[index];
                        const std::string prefix =
                            "grid.placements/" + std::to_string(index);
                        if (!item.is_object()) {
                            throw data::BindingError(prefix +
                                                     ": expected an object");
                        }
                        static const std::set<std::string> members = {
                            "column", "column_span", "row", "row_span"};
                        for (auto member = item.begin(); member != item.end();
                             ++member) {
                            if (members.count(member.key()) == 0) {
                                throw data::BindingError(
                                    prefix + ": unknown member '" +
                                    member.key() + "'");
                            }
                        }
                        if (!item.contains("row") || !item.contains("column")) {
                            throw data::BindingError(
                                prefix + ": row and column are required");
                        }
                        const std::int32_t row =
                            binding_int32(item.at("row"), prefix + ".row");
                        const std::int32_t column = binding_int32(
                            item.at("column"), prefix + ".column");
                        const std::int32_t row_span =
                            item.contains("row_span")
                                ? binding_int32(item.at("row_span"),
                                                prefix + ".row_span")
                                : 1;
                        const std::int32_t column_span =
                            item.contains("column_span")
                                ? binding_int32(item.at("column_span"),
                                                prefix + ".column_span")
                                : 1;
                        if (row < 0 || column < 0 || row_span <= 0 ||
                            column_span <= 0) {
                            throw data::BindingError(
                                prefix +
                                ": row/column must be non-negative and spans positive");
                        }
                        placements.push_back(
                            {static_cast<std::size_t>(row),
                             static_cast<std::size_t>(column),
                             static_cast<std::size_t>(row_span),
                             static_cast<std::size_t>(column_span)});
                    }
                    grid->set_placements(std::move(placements));
                }));
    } else if (auto* dock = dynamic_cast<widgets::Dock*>(&widget)) {
        registry.expose(
            id, "edges",
            write_adapter(
                "array",
                [dock] {
                    json result = json::array();
                    for (const layout::DockEdge edge : dock->edges()) {
                        result.push_back(layout::to_string(edge));
                    }
                    return result;
                },
                [dock](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "dock.edges: expected an array");
                    }
                    std::vector<layout::DockEdge> edges;
                    edges.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const std::string edge = binding_string(
                            value[index],
                            "dock.edges/" + std::to_string(index));
                        if (edge == "top") {
                            edges.push_back(layout::DockEdge::Top);
                        } else if (edge == "bottom") {
                            edges.push_back(layout::DockEdge::Bottom);
                        } else if (edge == "left") {
                            edges.push_back(layout::DockEdge::Left);
                        } else if (edge == "right") {
                            edges.push_back(layout::DockEdge::Right);
                        } else if (edge == "fill") {
                            edges.push_back(layout::DockEdge::Fill);
                        } else {
                            throw data::BindingError(
                                "dock.edges: expected top, bottom, left, right, or fill");
                        }
                    }
                    dock->set_edges(std::move(edges));
                }));
        registry.expose(
            id, "extents",
            write_adapter("array",
                          [dock] { return lengths_json(dock->extents()); },
                          [dock](const json& value) {
                              dock->set_extents(
                                  binding_lengths(value, "dock.extents"));
                          }));
    } else if (auto* overlay = dynamic_cast<widgets::Overlay*>(&widget)) {
        registry.expose(
            id, "placements",
            write_adapter(
                "array",
                [overlay] {
                    json result = json::array();
                    for (const auto& placement : overlay->placements()) {
                        result.push_back({{"x", placement.origin.x},
                                          {"y", placement.origin.y},
                                          {"width", placement.size.width},
                                          {"height", placement.size.height}});
                    }
                    return result;
                },
                [overlay](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "overlay.placements: expected an array");
                    }
                    std::vector<layout::OverlayLayout::Placement> placements;
                    placements.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const json& item = value[index];
                        const std::string prefix =
                            "overlay.placements/" + std::to_string(index);
                        if (!item.is_object()) {
                            throw data::BindingError(prefix +
                                                     ": expected an object");
                        }
                        static const std::set<std::string> members = {
                            "height", "width", "x", "y"};
                        for (auto member = item.begin(); member != item.end();
                             ++member) {
                            if (members.count(member.key()) == 0) {
                                throw data::BindingError(
                                    prefix + ": unknown member '" +
                                    member.key() + "'");
                            }
                        }
                        for (const std::string member :
                             {"x", "y", "width", "height"}) {
                            if (!item.contains(member)) {
                                throw data::BindingError(prefix + "." + member +
                                                         ": required");
                            }
                        }
                        const std::int32_t width = binding_int32(
                            item.at("width"), prefix + ".width");
                        const std::int32_t height = binding_int32(
                            item.at("height"), prefix + ".height");
                        if (width < 0 || height < 0) {
                            throw data::BindingError(
                                prefix + ": width and height must be non-negative");
                        }
                        placements.push_back({
                            Point{binding_int32(item.at("x"), prefix + ".x"),
                                  binding_int32(item.at("y"), prefix + ".y")},
                            Size{width, height}});
                    }
                    overlay->set_placements(std::move(placements));
                }));
    } else if (auto* scroll = dynamic_cast<widgets::ScrollView*>(&widget)) {
        registry.expose(
            id, "scroll_x",
            write_adapter("bool", [scroll] { return json(scroll->scroll_x()); },
                          [scroll](const json& value) {
                              scroll->set_scroll_axes(
                                  binding_bool(value, "scroll-view.scroll_x"),
                                  scroll->scroll_y());
                          }));
        registry.expose(
            id, "scroll_y",
            write_adapter("bool", [scroll] { return json(scroll->scroll_y()); },
                          [scroll](const json& value) {
                              scroll->set_scroll_axes(
                                  scroll->scroll_x(),
                                  binding_bool(value, "scroll-view.scroll_y"));
                          }));
        registry.expose(
            id, "offset_x",
            write_adapter(
                "int",
                [scroll] { return json(scroll->requested_offset_x()); },
                [scroll](const json& value) {
                    const std::int32_t offset =
                        binding_int32(value, "scroll-view.offset_x");
                    if (offset < 0) {
                        throw data::BindingError(
                            "scroll-view.offset_x: expected a non-negative integer");
                    }
                    scroll->scroll_to(offset, scroll->requested_offset_y());
                }));
        registry.expose(
            id, "offset_y",
            write_adapter(
                "int",
                [scroll] { return json(scroll->requested_offset_y()); },
                [scroll](const json& value) {
                    const std::int32_t offset =
                        binding_int32(value, "scroll-view.offset_y");
                    if (offset < 0) {
                        throw data::BindingError(
                            "scroll-view.offset_y: expected a non-negative integer");
                    }
                    scroll->scroll_to(scroll->requested_offset_x(), offset);
                }));
    }

    if (auto* table = dynamic_cast<widgets::Table*>(&widget)) {
        registry.expose(
            id, "columns",
            write_adapter("array", [table] { return table_columns_json(*table); },
                          [table](const json& value) {
                              table->set_columns(
                                  binding_table_columns(value, *table));
                          }));
        registry.expose(
            id, "sort",
            write_adapter("array", [table] { return table_sort_json(*table); },
                          [table](const json& value) {
                              if (!table->set_sort(binding_table_sort(value),
                                                   false)) {
                                  throw data::BindingError(
                                      "table.sort: table rejected descriptors");
                              }
                          }));
        data::PropertyAdapter filter;
        filter.type = "any";
        filter.current = [table] { return table->binding_filter_value(); };
        filter.assign = [table](const json& value, std::string& error) {
            try {
                return table->assign_binding_filter(value, error);
            } catch (const std::exception& failure) {
                error = failure.what();
                return false;
            }
        };
        filter.observe = [table](std::function<void()> observer) {
            return table->add_binding_filter_observer(std::move(observer));
        };
        filter.unobserve = [table](std::uint64_t observer) {
            table->remove_binding_filter_observer(observer);
        };
        registry.expose(id, "filter", std::move(filter));
    }
}

} // namespace

BindingConstructionError::BindingConstructionError(std::string binding_id,
                                                   std::string object_path,
                                                   std::string detail)
    : Error(
          error_message(binding_id, object_path, std::move(detail)), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      binding_id_(std::move(binding_id)),
      object_path_(std::move(object_path)) {}

RuntimeBindingGraph::RuntimeBindingGraph(Application& application,
                                         data::ModelRegistry& models,
                                         data::ProviderManager* providers,
                                         std::shared_ptr<const data::TransformRegistry>
                                             transforms) {
    data::BindingContext context;
    context.providers = providers;
    context.models = &models;
    context.widgets = &widgets_;
    engine_ = std::make_unique<data::BindingEngine>(
        application, std::move(context), std::move(transforms));
}

std::unique_ptr<RuntimeBindingGraph> instantiate_binding_graph(
    const ConstructionPlan& plan, Application& application,
    data::ModelRegistry& models, RuntimeWidgetForest& forest,
    data::ProviderManager* providers,
    std::shared_ptr<const data::TransformRegistry> transforms) {
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto declarations = plan.value.find("declarations");
    if (declarations == plan.value.end() || !declarations->is_object()) {
        fail({}, "/declarations", "plan declarations must be an object");
    }
    const auto bindings = declarations->find("bindings");
    if (bindings == declarations->end() || !bindings->is_array()) {
        fail({}, "/declarations/bindings",
             "plan binding declarations must be an array");
    }
    const auto order = plan.value.find("binding_order");
    if (order == plan.value.end() || !order->is_array()) {
        fail({}, "/binding_order", "plan binding order must be an array");
    }
    const auto widgets = plan.value.find("widgets");
    if (widgets == plan.value.end() || !widgets->is_array()) {
        fail({}, "/widgets", "plan widgets must be an array");
    }

    auto graph = std::unique_ptr<RuntimeBindingGraph>(
        new RuntimeBindingGraph(application, models, providers,
                                std::move(transforms)));
    for (const std::string& id : forest.widget_ids()) {
        Widget* widget = forest.find(id);
        if (widget == nullptr) {
            fail({}, "/widgets", "forest lookup lost widget '" + id + "'");
        }
        graph->widgets().register_widget(id, widget);
        for (const std::string& property_name :
             widget->properties().property_names()) {
            PropertyBase* property =
                widget->properties().find(property_name);
            if (property != nullptr && property->config_eligible()) {
                graph->widgets().expose(
                    id, property_name,
                    data::make_property_adapter(*property));
            }
        }
        expose_builtin_write_adapters(graph->widgets(), id, *widget);
        if (auto* text_view = dynamic_cast<widgets::TextView*>(widget)) {
            graph->widgets().expose(id, "__model_stream",
                                    stream_text_adapter(*text_view));
        }
    }

    struct PlannedBinding {
        const json* value = nullptr;
        std::size_t index = 0;
    };
    std::map<std::string, PlannedBinding> by_id;
    for (std::size_t index = 0; index < bindings->size(); ++index) {
        const json& declaration = (*bindings)[index];
        const std::string path =
            "/declarations/bindings/" + std::to_string(index);
        if (!declaration.is_object()) {
            fail({}, path, "binding declaration must be an object");
        }
        const auto id = declaration.find("id");
        if (id == declaration.end() || !id->is_string() || id->empty()) {
            fail({}, path + "/id", "binding id must be a non-empty string");
        }
        const std::string name = id->get<std::string>();
        if (!by_id.emplace(name, PlannedBinding{&declaration, index}).second) {
            fail(name, path, "duplicate binding declaration id");
        }
    }

    std::set<std::string> constructed;
    std::vector<data::Binding*> live_order;
    live_order.reserve(order->size());
    for (std::size_t index = 0; index < order->size(); ++index) {
        const std::string order_path =
            "/binding_order/" + std::to_string(index);
        if (!(*order)[index].is_string()) {
            fail({}, order_path, "binding order entry must be a string");
        }
        const std::string id = (*order)[index].get<std::string>();
        const auto planned = by_id.find(id);
        if (planned == by_id.end()) {
            fail(id, order_path, "binding order names no declaration");
        }
        if (!constructed.insert(id).second) {
            fail(id, order_path, "duplicate binding order entry");
        }
        const std::string declaration_path =
            "/declarations/bindings/" +
            std::to_string(planned->second.index);
        try {
            data::BindingDeclaration declaration =
                data::BindingDeclaration::from_json(*planned->second.value);
            live_order.push_back(&graph->engine().add(std::move(declaration)));
        } catch (const std::exception& error) {
            fail(id, declaration_path, error.what());
        }
    }
    if (constructed.size() != by_id.size()) {
        for (const auto& [id, planned] : by_id) {
            if (constructed.count(id) == 0) {
                fail(id,
                     "/declarations/bindings/" +
                         std::to_string(planned.index),
                     "binding declaration is absent from binding_order");
            }
        }
    }

    // Widget `model` is syntax sugar for an ordinary one-way binding. Keep it
    // inside BindingEngine so initial delivery, queueing, observer lifetime,
    // and error accounting are identical to explicit declarations.
    for (std::size_t index = 0; index < widgets->size(); ++index) {
        const json& planned_widget = (*widgets)[index];
        const std::string plan_path = "/widgets/" + std::to_string(index);
        if (!planned_widget.is_object() ||
            !planned_widget.contains("config") ||
            !planned_widget.at("config").is_object()) {
            fail({}, plan_path, "planned widget/config must be objects");
        }
        const json& config = planned_widget.at("config");
        const std::string member =
            planned_widget.value("type", "") == "markdown-view" ? "source" : "model";
        if (!config.contains(member)) {
            continue;
        }
        if (!planned_widget.contains("id") ||
            !planned_widget.at("id").is_string() ||
            planned_widget.at("id").get<std::string>().empty() ||
            !planned_widget.contains("type") ||
            !planned_widget.at("type").is_string() ||
            !config.at(member).is_string()) {
            fail({}, plan_path, "model-bound widget plan is malformed");
        }

        const std::string widget_id =
            planned_widget.at("id").get<std::string>();
        const std::string type = planned_widget.at("type").get<std::string>();
        if (type != "progress-bar" && type != "text-view" &&
            type != "markdown-view") {
            continue;
        }
        const std::string object_path =
            planned_widget.value("object_path", plan_path);
        const std::string source = config.at(member).get<std::string>();
        const std::string target =
            "widget:" + widget_id +
            (type == "progress-bar" ? ".value" : ".__model_stream");
        const std::string implicit_id = "widget-model/" + widget_id;

        if (by_id.count(implicit_id) != 0) {
            fail(implicit_id, object_path + "/" + member,
                 "implicit widget-model binding id conflicts with an explicit binding");
        }
        for (const auto& [explicit_id, planned] : by_id) {
            const auto explicit_target = planned.value->find("target");
            if (explicit_target != planned.value->end() &&
                explicit_target->is_string() &&
                explicit_target->get<std::string>() == target) {
                fail(implicit_id, object_path + "/" + member,
                     "model shorthand and explicit binding '" + explicit_id +
                         "' both write " + target);
            }
        }

        data::BindingDeclaration declaration;
        declaration.id = implicit_id;
        declaration.source = source;
        declaration.target = target;
        declaration.type = type == "progress-bar" ? "number" : "object";
        try {
            live_order.push_back(
                &graph->engine().add(std::move(declaration)));
        } catch (const std::exception& error) {
            fail(implicit_id, object_path + "/" + member, error.what());
        }
    }
    for (data::Binding* binding : live_order) {
        binding->synchronize();
    }
    return graph;
}

} // namespace avui::config
