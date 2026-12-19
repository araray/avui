#include <avui/control/runtime_objects.hpp>

#include <avui/control/approval.hpp>
#include <avui/control/session.hpp>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <limits>
#include <set>
#include <utility>

#include <avui/commands/commands.hpp>
#include <avui/core/address.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/provider.hpp>
#include <avui/events/node.hpp>
#include <avui/events/router.hpp>
#include <avui/input/keys.hpp>
#include <avui/persistence/export.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/selection.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

namespace avui::control {
namespace {

[[noreturn]] void fail(const std::string &message) {
  throw ControlObjectResolverError("avui::control::resolver: " + message);
}

bool known_class(std::string_view value) {
  static const std::set<std::string> classes = {
      "app",      "session",  "view",     "overlay",    "widget",
      "provider", "model",    "binding",  "command",    "selection",
      "tag",      "snapshot", "approval", "diagnostic", "semantree"};
  return classes.count(std::string(value)) != 0;
}

bool readable_class(std::string_view value) {
  static const std::set<std::string> classes = {
      "widget",    "provider", "model",      "binding",  "command",
      "selection", "approval", "diagnostic", "semantree"};
  return classes.count(std::string(value)) != 0;
}

bool watchable_class(std::string_view value) {
  static const std::set<std::string> classes = {
      "view", "widget", "provider", "model", "selection", "tag", "semantree"};
  return classes.count(std::string(value)) != 0;
}

persistence::ExportDataset generic_export_dataset(nlohmann::json value) {
  persistence::ExportDataset result;
  if (value.is_object()) {
    for (const auto &[key, selected] : value.items()) {
      (void)selected;
      result.columns.push_back(key);
    }
    result.records.push_back(std::move(value));
  } else {
    result.columns.push_back("value");
    result.records.push_back({{"value", std::move(value)}});
  }
  result.validate();
  return result;
}

persistence::ExportDataset model_export_all(const data::Model &model) {
  persistence::ExportDataset result;
  if (const auto *list = dynamic_cast<const data::KeyedListModel *>(&model)) {
    for (std::size_t index = 0; index < list->size(); ++index) {
      result.records.push_back(list->at(index));
    }
  } else if (const auto *table =
                 dynamic_cast<const data::TableModel *>(&model)) {
    for (const data::ColumnMeta &column : table->columns()) {
      result.columns.push_back(column.name);
    }
    for (std::size_t index = 0; index < table->buffer().size(); ++index) {
      result.records.push_back(table->buffer().at(index).record);
    }
  } else if (const auto *stream =
                 dynamic_cast<const data::StreamModel *>(&model)) {
    for (std::size_t index = 0; index < stream->buffer().size(); ++index) {
      result.records.push_back(stream->buffer().at(index).record);
    }
  } else if (dynamic_cast<const data::TreeModel *>(&model) != nullptr) {
    const nlohmann::json projection = model.to_json();
    for (const auto &node : projection.at("nodes")) {
      nlohmann::json record = node.at("value");
      if (!record.is_object()) {
        record = {{"value", std::move(record)}};
      }
      record["_parent"] = node.at("parent");
      record["_children"] = node.at("children");
      result.records.push_back(std::move(record));
    }
  } else {
    return generic_export_dataset(model.to_json());
  }
  result.validate();
  return result;
}

persistence::ExportDataset
semantic_export_dataset(const nlohmann::json &snapshot) {
  persistence::ExportDataset result;
  std::vector<const nlohmann::json *> pending;
  for (const auto &root : snapshot.at("roots")) {
    pending.push_back(&root);
  }
  while (!pending.empty()) {
    const nlohmann::json *node = pending.front();
    pending.erase(pending.begin());
    if (!node->is_object()) {
      continue;
    }
    const auto source_children = node->find("children");
    if (source_children != node->end() && source_children->is_array()) {
      for (const auto &child : *source_children) {
        pending.push_back(&child);
      }
    }
    nlohmann::json record = *node;
    const auto children = record.find("children");
    if (children != record.end() && children->is_array()) {
      record.erase(children);
    }
    result.records.push_back(std::move(record));
  }
  result.validate();
  return result;
}

void require_text(std::string_view value, std::size_t maximum,
                  std::string_view field);

bool is_scrollable_widget(const Widget &widget) {
  return dynamic_cast<const widgets::ScrollView *>(&widget) != nullptr ||
         dynamic_cast<const widgets::ListView *>(&widget) != nullptr ||
         dynamic_cast<const widgets::Table *>(&widget) != nullptr ||
         dynamic_cast<const widgets::TreeView *>(&widget) != nullptr ||
         dynamic_cast<const widgets::TextView *>(&widget) != nullptr;
}

Widget *first_scrollable_widget(Widget &root) {
  if (is_scrollable_widget(root)) {
    return &root;
  }
  for (std::size_t index = 0; index < root.child_count(); ++index) {
    const auto *child = dynamic_cast<const Widget *>(root.child_node(index));
    if (child == nullptr) {
      continue;
    }
    if (Widget *selected =
            first_scrollable_widget(*const_cast<Widget *>(child))) {
      return selected;
    }
  }
  return nullptr;
}

bool is_selectable_widget(const Widget &widget) {
  if (const auto *list = dynamic_cast<const widgets::ListView *>(&widget)) {
    return list->selection_mode() != widgets::ListSelectionMode::None;
  }
  if (const auto *table = dynamic_cast<const widgets::Table *>(&widget)) {
    return table->selection_mode() != widgets::TableSelectionMode::None;
  }
  if (dynamic_cast<const widgets::TreeView *>(&widget) != nullptr ||
      dynamic_cast<const widgets::TextInput *>(&widget) != nullptr) {
    return true;
  }
  if (const auto *area = dynamic_cast<const widgets::TextArea *>(&widget)) {
    return area->selectable();
  }
  if (const auto *view = dynamic_cast<const widgets::TextView *>(&widget)) {
    return view->selectable();
  }
  return false;
}

Widget *first_selectable_widget(Widget &root) {
  if (is_selectable_widget(root)) {
    return &root;
  }
  for (std::size_t index = 0; index < root.child_count(); ++index) {
    Widget *child = root.child_widget(index);
    if (child == nullptr) {
      continue;
    }
    if (Widget *selected = first_selectable_widget(*child)) {
      return selected;
    }
  }
  return nullptr;
}

std::uint64_t require_unsigned(const nlohmann::json &value,
                               std::uint64_t maximum, std::string_view field) {
  if (value.is_number_unsigned()) {
    const std::uint64_t selected = value.get<std::uint64_t>();
    if (selected <= maximum) {
      return selected;
    }
  } else if (value.is_number_integer()) {
    const std::int64_t selected = value.get<std::int64_t>();
    if (selected >= 0 && static_cast<std::uint64_t>(selected) <= maximum) {
      return static_cast<std::uint64_t>(selected);
    }
  }
  fail(std::string(field) + " must be a bounded unsigned integer");
}

widgets::TextLocation require_text_location(const nlohmann::json &value,
                                            std::string_view field) {
  if (!value.is_object() || value.size() != 2 || !value.contains("lineId") ||
      !value.contains("grapheme")) {
    fail(std::string(field) + " must contain exactly lineId and grapheme");
  }
  return {require_unsigned(value.at("lineId"),
                           std::numeric_limits<std::uint64_t>::max(),
                           std::string(field) + ".lineId"),
          static_cast<std::size_t>(require_unsigned(
              value.at("grapheme"), std::numeric_limits<std::uint32_t>::max(),
              std::string(field) + ".grapheme"))};
}

nlohmann::json text_location_json(widgets::TextLocation value) {
  return {{"lineId", value.line_id}, {"grapheme", value.grapheme}};
}

bool text_location_less(const widgets::TextBuffer &buffer,
                        widgets::TextLocation left,
                        widgets::TextLocation right) {
  const auto left_line = buffer.find_line(left.line_id);
  const auto right_line = buffer.find_line(right.line_id);
  if (!left_line.has_value() || !right_line.has_value()) {
    fail("selection range references an unavailable text line");
  }
  return *left_line < *right_line ||
         (*left_line == *right_line && left.grapheme < right.grapheme);
}

nlohmann::json current_text_range(const widgets::TextArea &area) {
  if (!area.has_selection()) {
    return nlohmann::json::array();
  }
  const auto [start, end] = area.selection();
  return nlohmann::json::array({{{"start", text_location_json(start)},
                                 {"end", text_location_json(end)}}});
}

nlohmann::json current_text_range(const widgets::TextView &view) {
  if (!view.has_selection()) {
    return nlohmann::json::array();
  }
  const auto [start, end] = view.selection();
  return nlohmann::json::array({{{"start", text_location_json(start)},
                                 {"end", text_location_json(end)}}});
}

nlohmann::json apply_widget_selection(Widget &widget,
                                      const nlohmann::json &ranges) {
  if (auto *list = dynamic_cast<widgets::ListView *>(&widget)) {
    std::vector<nlohmann::json> keys;
    keys.reserve(ranges.size());
    for (const auto &range : ranges) {
      if (!range.is_object() || range.size() != 1 || !range.contains("key")) {
        fail("list selection range must contain exactly key");
      }
      keys.push_back(range.at("key"));
    }
    list->replace_selection(std::move(keys));
    nlohmann::json applied = nlohmann::json::array();
    for (const auto &key : list->selection().keys()) {
      applied.push_back({{"key", key}});
    }
    return applied;
  }
  if (auto *tree = dynamic_cast<widgets::TreeView *>(&widget)) {
    std::vector<nlohmann::json> keys;
    keys.reserve(ranges.size());
    for (const auto &range : ranges) {
      if (!range.is_object() || range.size() != 1 || !range.contains("key")) {
        fail("tree selection range must contain exactly key");
      }
      keys.push_back(range.at("key"));
    }
    tree->replace_selection(std::move(keys));
    nlohmann::json applied = nlohmann::json::array();
    for (const auto &key : tree->selection().keys()) {
      applied.push_back({{"key", key}});
    }
    return applied;
  }
  if (auto *table = dynamic_cast<widgets::Table *>(&widget)) {
    if (table->selection_mode() == widgets::TableSelectionMode::Row ||
        table->selection_mode() == widgets::TableSelectionMode::MultiRow) {
      std::vector<nlohmann::json> rows;
      rows.reserve(ranges.size());
      for (const auto &range : ranges) {
        if (!range.is_object() || range.size() != 1 || !range.contains("row")) {
          fail("table row selection range must contain exactly row");
        }
        rows.push_back(range.at("row"));
      }
      table->replace_row_selection(std::move(rows));
      nlohmann::json applied = nlohmann::json::array();
      for (const auto &row : table->row_selection().keys()) {
        applied.push_back({{"row", row}});
      }
      return applied;
    }
    if (table->selection_mode() == widgets::TableSelectionMode::Cell) {
      std::vector<widgets::TableCellKey> cells;
      cells.reserve(ranges.size());
      for (const auto &range : ranges) {
        if (!range.is_object() || range.size() != 2 || !range.contains("row") ||
            !range.contains("column") || !range.at("column").is_string()) {
          fail(
              "table cell selection range must contain exactly row and column");
        }
        const std::string column = range.at("column").get<std::string>();
        require_text(column, 256, "table selection column");
        cells.push_back({range.at("row"), column});
      }
      table->replace_cell_selection(std::move(cells));
      nlohmann::json applied = nlohmann::json::array();
      for (const auto &cell : table->cell_selection()) {
        applied.push_back({{"row", cell.row}, {"column", cell.column}});
      }
      return applied;
    }
    fail("table selection is disabled");
  }
  if (auto *input = dynamic_cast<widgets::TextInput *>(&widget)) {
    if (ranges.empty()) {
      input->clear_selection();
      return nlohmann::json::array();
    }
    const auto &range = ranges.front();
    if (ranges.size() != 1 || !range.is_object() || range.size() != 2 ||
        !range.contains("start") || !range.contains("end")) {
      fail("text-input selection requires exactly one start/end range");
    }
    const std::uint64_t start = require_unsigned(
        range.at("start"), std::numeric_limits<std::uint32_t>::max(),
        "text-input selection start");
    const std::uint64_t end = require_unsigned(
        range.at("end"), std::numeric_limits<std::uint32_t>::max(),
        "text-input selection end");
    if (start > end || end > text::grapheme_count(input->value())) {
      fail("text-input selection range is invalid or unavailable");
    }
    input->set_cursor(text::GraphemeIndex{static_cast<std::size_t>(start)});
    input->set_cursor(text::GraphemeIndex{static_cast<std::size_t>(end)}, true);
    if (!input->has_selection()) {
      return nlohmann::json::array();
    }
    const auto [applied_start, applied_end] = input->selection();
    return nlohmann::json::array(
        {{{"start", applied_start.value()}, {"end", applied_end.value()}}});
  }
  if (auto *area = dynamic_cast<widgets::TextArea *>(&widget)) {
    if (ranges.empty()) {
      area->clear_selection();
      return nlohmann::json::array();
    }
    const auto &range = ranges.front();
    if (ranges.size() != 1 || !range.is_object() || range.size() != 2 ||
        !range.contains("start") || !range.contains("end")) {
      fail("text-area selection requires exactly one start/end range");
    }
    const widgets::TextLocation start =
        require_text_location(range.at("start"), "text-area selection start");
    const widgets::TextLocation end =
        require_text_location(range.at("end"), "text-area selection end");
    const auto start_line = area->buffer().find_line(start.line_id);
    const auto end_line = area->buffer().find_line(end.line_id);
    if (!start_line.has_value() || !end_line.has_value() ||
        start.grapheme >
            text::grapheme_count(area->buffer().plain_line(*start_line)) ||
        end.grapheme >
            text::grapheme_count(area->buffer().plain_line(*end_line)) ||
        text_location_less(area->buffer(), end, start)) {
      fail("text-area selection range is invalid or unavailable");
    }
    area->set_cursor(start);
    area->set_cursor(end, true);
    return current_text_range(*area);
  }
  if (auto *view = dynamic_cast<widgets::TextView *>(&widget)) {
    if (ranges.empty()) {
      view->clear_selection();
      return nlohmann::json::array();
    }
    const auto &range = ranges.front();
    if (ranges.size() != 1 || !range.is_object() || range.size() != 2 ||
        !range.contains("start") || !range.contains("end")) {
      fail("text-view selection requires exactly one start/end range");
    }
    const widgets::TextLocation start =
        require_text_location(range.at("start"), "text-view selection start");
    const widgets::TextLocation end =
        require_text_location(range.at("end"), "text-view selection end");
    view->set_selection(start, end);
    return current_text_range(*view);
  }
  fail("target widget is not selectable");
}

const char *provider_mode(data::ProviderMode value) noexcept {
  return value == data::ProviderMode::Pull ? "pull" : "push";
}

const char *argument_kind(commands::ArgKind value) noexcept {
  switch (value) {
  case commands::ArgKind::String:
    return "string";
  case commands::ArgKind::Integer:
    return "integer";
  case commands::ArgKind::Number:
    return "number";
  case commands::ArgKind::Boolean:
    return "boolean";
  case commands::ArgKind::Object:
    return "object";
  case commands::ArgKind::Array:
    return "array";
  case commands::ArgKind::Any:
    return "any";
  }
  return "any";
}

std::string
binding_reevaluation_outcome(data::Binding::ReevaluationOutcome outcome) {
  switch (outcome) {
  case data::Binding::ReevaluationOutcome::Queued:
    return "queued";
  case data::Binding::ReevaluationOutcome::Applied:
    return "applied";
  case data::Binding::ReevaluationOutcome::NoSourceValue:
    return "no-source-value";
  case data::Binding::ReevaluationOutcome::Backpressured:
    return "backpressured";
  case data::Binding::ReevaluationOutcome::Disabled:
    return "disabled";
  case data::Binding::ReevaluationOutcome::Failed:
    return "failed";
  }
  fail("binding re-evaluation outcome is invalid");
}

nlohmann::json binding_counters(const data::Binding::Counters &value) {
  return {{"updates", value.updates},
          {"errors", value.errors},
          {"null_skips", value.null_skips},
          {"error_samples", value.error_samples},
          {"consecutive_failures", value.consecutive_failures},
          {"worker_submitted", value.worker_submitted},
          {"worker_rejected", value.worker_rejected},
          {"worker_completed", value.worker_completed},
          {"pump_queue_rejected", value.pump_queue_rejected},
          {"pump_recovered", value.pump_recovered},
          {"worker_queue_rejected", value.worker_queue_rejected},
          {"worker_timed_out", value.worker_timed_out},
          {"worker_late_discarded", value.worker_late_discarded}};
}

nlohmann::json
binding_queue_counters(const data::BindingQueue::Counters &value) {
  return {{"pushed", value.pushed},
          {"coalesced", value.coalesced},
          {"dropped_oldest", value.dropped_oldest},
          {"pause_requests", value.pause_requests},
          {"skipped_samples", value.skipped_samples},
          {"delivered", value.delivered}};
}

void require_exact_json(const nlohmann::json &value) {
  if (value.is_binary() || value.is_discarded() ||
      (value.is_number_float() && !std::isfinite(value.get<double>()))) {
    fail("object-state payload must be exact JSON");
  }
  if (value.is_string() &&
      !text::is_valid_utf8(value.get_ref<const std::string &>())) {
    fail("object-state payload must be exact JSON");
  }
  if (value.is_array()) {
    for (const auto &item : value) {
      require_exact_json(item);
    }
  } else if (value.is_object()) {
    for (const auto &[key, item] : value.items()) {
      if (!text::is_valid_utf8(key)) {
        fail("object-state payload must be exact JSON");
      }
      require_exact_json(item);
    }
  }
}

void require_text(std::string_view value, std::size_t maximum,
                  std::string_view field) {
  if (value.empty() || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded non-empty text");
  }
}

CommandInvocationResult
terminal_command_result(const commands::CommandResult &result) {
  CommandInvocationResult converted;
  converted.correlation_id = result.correlation_id;
  switch (result.status) {
  case commands::CommandStatus::Completed:
    converted.status = "completed";
    converted.value = result.value;
    break;
  case commands::CommandStatus::Failed:
    converted.status = "failed";
    converted.diagnostic =
        result.error.empty() ? "command failed" : result.error;
    break;
  case commands::CommandStatus::Cancelled:
    converted.status = "cancelled";
    converted.diagnostic =
        result.error.empty() ? "command cancelled" : result.error;
    break;
  case commands::CommandStatus::Disabled:
    converted.status = "disabled";
    converted.diagnostic =
        result.error.empty() ? "command is disabled" : result.error;
    break;
  case commands::CommandStatus::Pending:
  case commands::CommandStatus::Unknown:
    fail("command result is not terminal");
  }
  converted.validate();
  return converted;
}

std::string bounded_summary(std::string value) {
  const std::u32string decoded = text::decode_to_utf32(value);
  if (decoded.size() <= 1024) {
    return value;
  }
  std::string result;
  for (std::size_t index = 0; index < 1024; ++index) {
    text::encode_one(decoded[index], result);
  }
  return result;
}

void normalize_addresses(std::vector<std::string> &addresses, bool bounded) {
  std::sort(addresses.begin(), addresses.end());
  addresses.erase(std::unique(addresses.begin(), addresses.end()),
                  addresses.end());
  if (bounded && addresses.size() > 10'000) {
    addresses.resize(10'000);
  }
}

void deduplicate_addresses(std::vector<std::string> &addresses, bool bounded) {
  std::set<std::string> seen;
  std::vector<std::string> unique;
  unique.reserve(addresses.size());
  for (std::string &address : addresses) {
    if (seen.insert(address).second) {
      unique.push_back(std::move(address));
    }
  }
  addresses = std::move(unique);
  if (bounded && addresses.size() > 10'000) {
    addresses.resize(10'000);
  }
}

std::vector<std::string> widget_subtree(Widget &root) {
  std::vector<std::string> addresses;
  std::vector<Widget *> stack{&root};
  while (!stack.empty()) {
    Widget *widget = stack.back();
    stack.pop_back();
    addresses.push_back(widget->address());
    for (std::size_t index = widget->child_count(); index-- > 0;) {
      if (Widget *child = widget->child_widget(index); child != nullptr) {
        stack.push_back(child);
      }
    }
  }
  return addresses;
}

} // namespace

std::optional<SnapshotStart>
ControlObjectResolver::snapshot_capture(std::string_view, std::string_view,
                                        SnapshotCompletion) {
  return std::nullopt;
}

std::optional<SnapshotStart>
ControlObjectResolver::snapshot_restore(std::string_view, std::string_view,
                                        std::string_view, SnapshotCompletion) {
  return std::nullopt;
}

bool ControlObjectResolver::snapshot_cancel(std::string_view, std::string) {
  return false;
}

std::optional<LifecycleResult>
ControlObjectResolver::lifecycle_control(std::string_view, std::string_view,
                                         std::string, std::string_view) {
  return std::nullopt;
}

void InspectionReport::validate() const {
  if (!known_class(object_class)) {
    fail("inspection class is unknown");
  }
  require_text(identifier, 256, "inspection id");
  require_text(summary, 1024, "inspection summary");
  if (child_addresses.size() > 10'000) {
    fail("inspection child addresses exceed their bound");
  }
  std::set<std::string> unique;
  for (const std::string &address : child_addresses) {
    try {
      if (text::decode_to_utf32(address).size() > 4096 ||
          canonicalize(address) != address || !unique.insert(address).second) {
        fail("inspection child addresses must be canonical and unique");
      }
    } catch (const AddressError &) {
      fail("inspection child address is invalid");
    }
  }
}

nlohmann::json InspectionReport::to_json() const {
  validate();
  return {{"class", object_class},
          {"id", identifier},
          {"summary", summary},
          {"childAddresses", child_addresses}};
}

void ObjectState::validate() const {
  if (!readable_class(object_class)) {
    fail("object-state class is not readable");
  }
  require_text(identifier, 256, "object-state id");
  require_text(address, 4096, "object-state address");
  try {
    const Address parsed = parse(address);
    if (canonicalize(address) != address ||
        parsed.object_class() != object_class || parsed.chain.empty() ||
        parsed.chain.back().second != identifier) {
      fail("object-state address does not identify its object");
    }
  } catch (const AddressError &) {
    fail("object-state address must be canonical");
  }
  if (!state.is_object()) {
    fail("object-state payload must be an object");
  }
  require_exact_json(state);
}

nlohmann::json ObjectState::to_json() const {
  validate();
  return {{"class", object_class},
          {"id", identifier},
          {"address", address},
          {"state", state}};
}

void WatchSnapshot::validate() const {
  if (!watchable_class(object_class)) {
    fail("watch snapshot class is not watchable");
  }
  require_text(identifier, 256, "watch snapshot id");
  require_text(address, 4096, "watch snapshot address");
  try {
    const Address parsed = parse(address);
    if (canonicalize(address) != address ||
        parsed.object_class() != object_class || parsed.chain.empty() ||
        parsed.chain.back().second != identifier) {
      fail("watch snapshot address does not identify its object");
    }
  } catch (const AddressError &) {
    fail("watch snapshot address must be canonical");
  }
  if (!state.is_object()) {
    fail("watch snapshot payload must be an object");
  }
  require_exact_json(state);
}

nlohmann::json WatchSnapshot::to_json() const {
  validate();
  return {{"class", object_class},
          {"id", identifier},
          {"address", address},
          {"state", state}};
}

void PropertySetResult::validate() const {
  require_exact_json(applied_value);
  if (validation_diagnostics.size() > 64) {
    fail("property-set validation diagnostics exceed their bound");
  }
  for (const std::string &diagnostic : validation_diagnostics) {
    require_text(diagnostic, 1024, "property-set validation diagnostic");
  }
}

nlohmann::json PropertySetResult::to_json() const {
  validate();
  return {{"appliedValue", applied_value},
          {"validationDiagnostics", validation_diagnostics}};
}

void FocusSetResult::validate() const {
  auto require_widget_address = [](std::string_view value) {
    try {
      const Address parsed = parse(value);
      if (canonicalize(value) != value || parsed.object_class() != "widget") {
        fail("focus-set result address must identify a canonical widget");
      }
    } catch (const AddressError &) {
      fail("focus-set result address must identify a canonical widget");
    }
  };
  require_widget_address(focused_address);
  if (prior_focus) {
    require_widget_address(*prior_focus);
  }
}

nlohmann::json FocusSetResult::to_json() const {
  validate();
  return {{"focusedAddress", focused_address},
          {"priorFocus", prior_focus ? nlohmann::json(*prior_focus)
                                     : nlohmann::json(nullptr)}};
}

void ProviderResult::validate() const {
  require_text(run_id, 256, "provider run id");
  if (status != "accepted" && status != "skipped" && status != "failed") {
    fail("provider result status is invalid");
  }
  if (diagnostics.size() > 64) {
    fail("provider result diagnostics exceed the supported bound");
  }
  for (const std::string &diagnostic : diagnostics) {
    require_text(diagnostic, 1024, "provider result diagnostic");
  }
}

nlohmann::json ProviderResult::to_json() const {
  validate();
  return {{"runId", run_id}, {"status", status}, {"diagnostics", diagnostics}};
}

void BindingResult::validate() const {
  static const std::set<std::string> outcomes = {
      "queued",        "applied",  "no-source-value",
      "backpressured", "disabled", "failed"};
  if (revision == 0 || outcomes.find(outcome) == outcomes.end()) {
    fail("binding result is invalid");
  }
}

nlohmann::json BindingResult::to_json() const {
  validate();
  return {{"revision", revision}, {"outcome", outcome}};
}

void ScrollResult::validate() const {
  if (row >
      static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max())) {
    fail("scroll result row is outside int64");
  }
  if (column > 1'000'000) {
    fail("scroll result column is invalid");
  }
  require_exact_json(anchor);
}

nlohmann::json ScrollResult::to_json() const {
  validate();
  return {{"offset", {{"row", row}, {"column", column}}}, {"anchor", anchor}};
}

void SelectionResult::validate() const {
  if (!ranges.is_array() || ranges.size() > 4096) {
    fail("selection result ranges are invalid");
  }
  require_exact_json(ranges);
}

nlohmann::json SelectionResult::to_json() const {
  validate();
  return {{"ranges", ranges}, {"memberCount", member_count}};
}

nlohmann::json validate_input_events(const nlohmann::json &events) {
  if (!events.is_array() || events.empty() || events.size() > 256) {
    fail("input events must be an array containing 1 to 256 projections");
  }
  require_exact_json(events);
  static const std::set<std::string> types = {
      "input.key.pressed",   "input.text",        "input.paste",
      "input.mouse.pressed", "input.mouse.moved", "input.mouse.released",
      "input.mouse.wheel"};
  static const std::set<std::string> known_modifiers = {"alt", "ctrl", "meta",
                                                        "shift"};
  static const std::set<std::string> mouse_buttons = {"none", "left", "middle",
                                                      "right"};
  auto exact_keys = [](const nlohmann::json &value,
                       const std::set<std::string> &keys) {
    if (!value.is_object() || value.size() != keys.size()) {
      return false;
    }
    for (const auto &[key, item] : value.items()) {
      (void)item;
      if (keys.count(key) == 0) {
        return false;
      }
    }
    return true;
  };
  auto unsigned_value = [](const nlohmann::json &value, std::uint64_t maximum) {
    if (value.is_number_unsigned()) {
      return value.get<std::uint64_t>() <= maximum;
    }
    return value.is_number_integer() && value.get<std::int64_t>() >= 0 &&
           static_cast<std::uint64_t>(value.get<std::int64_t>()) <= maximum;
  };

  for (const nlohmann::json &projection : events) {
    if (!exact_keys(projection, {"type", "payload", "modifiers"}) ||
        !projection.at("type").is_string() ||
        types.count(projection.at("type").get<std::string>()) == 0 ||
        !projection.at("payload").is_object() ||
        !projection.at("modifiers").is_array()) {
      fail("input projection shape or type is invalid");
    }
    const std::string type = projection.at("type").get<std::string>();
    std::vector<std::string> modifiers;
    for (const nlohmann::json &item : projection.at("modifiers")) {
      if (!item.is_string()) {
        fail("input projection modifiers must be strings");
      }
      modifiers.push_back(item.get<std::string>());
    }
    if (!std::is_sorted(modifiers.begin(), modifiers.end()) ||
        std::adjacent_find(modifiers.begin(), modifiers.end()) !=
            modifiers.end() ||
        std::any_of(modifiers.begin(), modifiers.end(),
                    [&](const std::string &item) {
                      return known_modifiers.count(item) == 0;
                    })) {
      fail("input projection modifiers must be sorted, unique, and known");
    }
    const nlohmann::json &payload = projection.at("payload");
    if (type == "input.key.pressed") {
      if (!exact_keys(payload, {"key", "repeat", "text"}) ||
          !payload.at("key").is_string() ||
          payload.at("key").get_ref<const std::string &>().empty() ||
          !payload.at("text").is_null() || !payload.at("repeat").is_boolean()) {
        fail("key payload values are invalid");
      }
      try {
        const input::KeyChord chord = input::parse_key_chord(
            payload.at("key").get_ref<const std::string &>());
        if (chord.canonical() != payload.at("key").get<std::string>() ||
            chord.modifiers != modifiers) {
          fail("key chord and modifiers must use the same canonical spelling");
        }
      } catch (const input::KeyError &) {
        fail("key chord is invalid");
      }
      continue;
    }
    if (type == "input.text") {
      if (!exact_keys(payload, {"text"}) || !payload.at("text").is_string()) {
        fail("text payload shape is invalid");
      }
      const std::string &text =
          payload.at("text").get_ref<const std::string &>();
      if (text.empty() || !text::is_valid_utf8(text) ||
          text::decode_to_utf32(text).size() > 4096 ||
          text::grapheme_count(text) != 1) {
        fail("text payload must contain exactly one bounded grapheme");
      }
      continue;
    }
    if (type == "input.paste") {
      if (!exact_keys(payload, {"size", "text", "truncated"}) ||
          !payload.at("text").is_string() ||
          !unsigned_value(payload.at("size"),
                          std::numeric_limits<std::uint32_t>::max()) ||
          !payload.at("truncated").is_boolean()) {
        fail("paste payload values are invalid");
      }
      const std::string &text =
          payload.at("text").get_ref<const std::string &>();
      if (!text::is_valid_utf8(text)) {
        fail("paste text must be valid UTF-8");
      }
      const std::uint64_t size = payload.at("size").get<std::uint64_t>();
      const bool truncated = payload.at("truncated").get<bool>();
      if (size < text.size() || (!truncated && size != text.size())) {
        fail("paste size metadata is inconsistent");
      }
      continue;
    }
    if (!exact_keys(payload,
                    {"button", "capture", "delta_x", "delta_y", "x", "y"}) ||
        !unsigned_value(payload.at("x"), 1'000'000) ||
        !unsigned_value(payload.at("y"), 1'000'000) ||
        !payload.at("button").is_string() ||
        mouse_buttons.count(payload.at("button").get<std::string>()) == 0 ||
        !payload.at("delta_x").is_number_integer() ||
        !payload.at("delta_y").is_number_integer() ||
        !payload.at("capture").is_boolean() ||
        payload.at("capture").get<bool>()) {
      fail("mouse payload values are invalid");
    }
    const std::int64_t delta_x = payload.at("delta_x").get<std::int64_t>();
    const std::int64_t delta_y = payload.at("delta_y").get<std::int64_t>();
    if (delta_x < std::numeric_limits<std::int32_t>::min() ||
        delta_x > std::numeric_limits<std::int32_t>::max() ||
        delta_y < std::numeric_limits<std::int32_t>::min() ||
        delta_y > std::numeric_limits<std::int32_t>::max()) {
      fail("mouse deltas exceed their bound");
    }
    if (type == "input.mouse.wheel") {
      if (payload.at("button") != "none" || (delta_x == 0 && delta_y == 0)) {
        fail("mouse wheel payload is invalid");
      }
    } else if (delta_x != 0 || delta_y != 0) {
      fail("non-wheel mouse deltas must be zero");
    }
  }
  return events;
}

void InputResult::validate() const {
  try {
    const Address parsed = parse(target);
    if (canonicalize(target) != target || (parsed.object_class() != "view" &&
                                           parsed.object_class() != "widget")) {
      fail("input result target is invalid");
    }
  } catch (const AddressError &) {
    fail("input result target is invalid");
  }
}

nlohmann::json InputResult::to_json() const {
  validate();
  return {{"eventsDelivered", events_delivered}, {"target", target}};
}

void LifecycleResult::validate() const {
  static const std::set<std::string> actions = {"pause", "resume", "quarantine",
                                                "stop"};
  static const std::set<std::string> states = {
      "CREATED",     "VALIDATING",  "STARTING",    "RUNNING",    "SUSPENDED",
      "STOPPING",    "FAILED",      "TERMINATED",  "ACTIVE",     "AVAILABLE",
      "UNAVAILABLE", "INACTIVE",    "WIP",         "CONNECTING", "NEGOTIATING",
      "PAUSED",      "QUARANTINED", "DISCONNECTED"};
  if (actions.count(action) == 0 || states.count(from_state) == 0 ||
      states.count(to_state) == 0 || from_state == to_state) {
    fail("lifecycle result is invalid");
  }
}

nlohmann::json LifecycleResult::to_json() const {
  validate();
  return {{"action", action}, {"from", from_state}, {"to", to_state}};
}

void CommandInvocationAdmission::validate() const {
  if (capability != "command.invoke" && capability != "provider.exec") {
    fail("command admission capability is invalid");
  }
  require_text(resource, 4096, "command admission resource");
  if (!redacted_arguments.is_object()) {
    fail("command admission arguments must be an object");
  }
  require_exact_json(redacted_arguments);
}

void CommandInvocationResult::validate() const {
  if (status != "completed" && status != "failed" && status != "cancelled" &&
      status != "disabled") {
    fail("command result status is invalid");
  }
  require_text(correlation_id, 256, "command result correlation id");
  require_exact_json(value);
  if (value.dump().size() > 262'144) {
    fail("command result value exceeds its bound");
  }
  if (status == "completed") {
    if (diagnostic.has_value()) {
      fail("completed command result cannot carry a diagnostic");
    }
  } else {
    if (!value.is_null() || !diagnostic.has_value()) {
      fail("non-completed command result requires only a diagnostic");
    }
    require_text(*diagnostic, 1024, "command result diagnostic");
  }
}

nlohmann::json CommandInvocationResult::to_json() const {
  validate();
  return {{"status", status},
          {"correlationId", correlation_id},
          {"value", value},
          {"diagnostic",
           diagnostic ? nlohmann::json(*diagnostic) : nlohmann::json(nullptr)}};
}

void CommandInvocationStart::validate() const {
  require_text(correlation_id, 256, "command invocation correlation id");
  if (terminal.has_value()) {
    terminal->validate();
    if (terminal->correlation_id != correlation_id) {
      fail("command invocation correlation ids do not match");
    }
  }
}

RuntimeControlObjectResolver::RuntimeControlObjectResolver(
    Application &application, WidgetTree &tree, std::string selected_view_id,
    RuntimeControlObjectSources sources)
    : application_(&application), tree_(&tree), sources_(sources),
      selected_view_id_(std::move(selected_view_id)),
      app_address_("avui://app/" + encode_segment(application.app_id())) {
  require_text(application.app_id(), 256, "application id");
  require_text(selected_view_id_, 256, "selected view id");
  if (!application_->views().contains(selected_view_id_)) {
    fail("selected view is not registered");
  }
  selected_view_address_ = view_address(selected_view_id_);
  if (tree_->address_prefix() != selected_view_address_ + "/widget/") {
    fail("widget tree address scope does not match the selected view");
  }
  if (sources_.snapshots != nullptr) {
    for (const RuntimeSnapshotRecord &record : *sources_.snapshots) {
      require_text(record.identifier, 256, "snapshot id");
      if (record.identifier == "." || record.identifier == ".." ||
          record.section_count > 1024) {
        fail("snapshot record is not addressable or exceeds section bounds");
      }
    }
  }
}

void RuntimeControlObjectResolver::select_view(std::string selected_view_id) {
  require_text(selected_view_id, 256, "selected view id");
  if (!application_->views().contains(selected_view_id)) {
    fail("selected view is not registered");
  }
  const std::string address = view_address(selected_view_id);
  if (tree_->address_prefix() != address + "/widget/") {
    fail("widget tree address scope does not match the selected view");
  }
  selected_view_id_ = std::move(selected_view_id);
  selected_view_address_ = std::move(address);
}

std::optional<PropertySetResult>
RuntimeControlObjectResolver::property_set(std::string_view canonical_target,
                                           std::string_view property_name,
                                           const nlohmann::json &value) {
  const auto report = inspect(canonical_target);
  if (!report || report->object_class != "widget") {
    return std::nullopt;
  }
  Widget *widget = tree_->find(report->identifier);
  if (widget == nullptr || widget->address() != canonical_target) {
    return std::nullopt;
  }
  PropertyBase *property = widget->properties().find(property_name);
  if (property == nullptr) {
    fail("widget does not declare property '" + std::string(property_name) +
         "'");
  }
  const PropertyAssignStatus status = property->assign_json(value);
  if (status == PropertyAssignStatus::Rejected) {
    fail("property '" + std::string(property_name) +
         "' rejected the assignment");
  }
  PropertySetResult result{property->value_json(), {}};
  result.validate();
  return result;
}

std::optional<FocusSetResult>
RuntimeControlObjectResolver::focus_set(std::string_view canonical_target) {
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "view" && report->object_class != "widget")) {
    return std::nullopt;
  }
  focus::FocusManager *manager = tree_->focus_manager();
  if (manager == nullptr || manager->active_scope() == nullptr) {
    fail("focus manager has no active scope");
  }
  const events::Node *prior = manager->focused();
  const events::Node *target = nullptr;
  if (report->object_class == "widget") {
    Widget *widget = tree_->find(report->identifier);
    if (widget == nullptr || widget->address() != canonical_target) {
      return std::nullopt;
    }
    target = widget;
  } else {
    if (report->identifier != selected_view_id_) {
      fail("focus target view is not selected");
    }
    const auto order = manager->traversal_order();
    if (order.empty()) {
      fail("focus target view has no eligible widget");
    }
    target = order.front();
  }
  if (manager->focused() != target &&
      !manager->request_focus(*target, "control-focus-set")) {
    fail("focus request was rejected");
  }
  const events::Node *focused = manager->focused();
  if (focused != target) {
    fail("focus request did not select its target");
  }
  FocusSetResult result{std::string(focused->address()),
                        prior == nullptr
                            ? std::optional<std::string>{}
                            : std::optional<std::string>{prior->address()}};
  result.validate();
  return result;
}

std::optional<ProviderResult> RuntimeControlObjectResolver::provider_refresh(
    std::string_view canonical_target, std::string_view run_id) {
  const auto report = inspect(canonical_target);
  if (!report || report->object_class != "provider" ||
      sources_.providers == nullptr ||
      sources_.providers->lookup(report->identifier) == nullptr) {
    return std::nullopt;
  }
  const data::ProviderRefreshResult refresh =
      sources_.providers->request_refresh(report->identifier);
  std::string status;
  switch (refresh.status) {
  case data::ProviderRefreshStatus::Accepted:
    status = "accepted";
    break;
  case data::ProviderRefreshStatus::Skipped:
    status = "skipped";
    break;
  case data::ProviderRefreshStatus::Failed:
    status = "failed";
    break;
  }
  ProviderResult result{
      std::string(run_id), std::move(status), {refresh.message}};
  result.validate();
  return result;
}

std::optional<BindingResult> RuntimeControlObjectResolver::binding_update(
    std::string_view canonical_target) {
  const auto report = inspect(canonical_target);
  if (!report || report->object_class != "binding" ||
      sources_.bindings == nullptr) {
    return std::nullopt;
  }
  data::Binding *binding = sources_.bindings->lookup(report->identifier);
  if (binding == nullptr || binding->address() != canonical_target) {
    return std::nullopt;
  }
  const data::Binding::Reevaluation reevaluation = binding->reevaluate();
  BindingResult result{reevaluation.revision,
                       binding_reevaluation_outcome(reevaluation.outcome)};
  result.validate();
  return result;
}

std::optional<ScrollResult> RuntimeControlObjectResolver::scroll_to(
    std::string_view canonical_target, std::optional<std::uint64_t> row,
    std::uint32_t column, std::optional<nlohmann::json> anchor) {
  if (row.has_value() == anchor.has_value() || column > 1'000'000) {
    fail("scroll request requires exactly one bounded offset or anchor");
  }
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "view" && report->object_class != "widget")) {
    return std::nullopt;
  }
  Widget *target = nullptr;
  if (report->object_class == "widget") {
    target = tree_->find(report->identifier);
    if (target == nullptr || target->address() != canonical_target) {
      return std::nullopt;
    }
  } else {
    if (report->identifier != selected_view_id_) {
      fail("scroll target view is not selected");
    }
    for (Widget *root : tree_->base_roots()) {
      target = first_scrollable_widget(*root);
      if (target != nullptr) {
        break;
      }
    }
    if (target == nullptr) {
      fail("scroll target view has no scrollable widget");
    }
  }

  ScrollResult result;
  if (auto *scroll = dynamic_cast<widgets::ScrollView *>(target)) {
    if (anchor.has_value()) {
      fail("scroll-view does not expose a stable record anchor");
    }
    const auto requested_row =
        static_cast<std::int32_t>(std::min<std::uint64_t>(
            *row, static_cast<std::uint64_t>(
                      std::numeric_limits<std::int32_t>::max())));
    const auto requested_column =
        static_cast<std::int32_t>(std::min<std::uint32_t>(
            column, static_cast<std::uint32_t>(
                        std::numeric_limits<std::int32_t>::max())));
    scroll->scroll_to(requested_column, requested_row);
    result.row = static_cast<std::uint64_t>(scroll->offset_y());
    result.column = static_cast<std::uint32_t>(scroll->offset_x());
  } else if (auto *list = dynamic_cast<widgets::ListView *>(target)) {
    if (anchor.has_value()) {
      if (!list->scroll_to_anchor(*anchor)) {
        fail("list-view scroll anchor is not visible");
      }
    } else {
      list->scroll_to(*row);
    }
    result.row = list->scroll_row();
    result.anchor = list->scroll_anchor().value_or(nlohmann::json(nullptr));
  } else if (auto *table = dynamic_cast<widgets::Table *>(target)) {
    if (anchor.has_value()) {
      if (!table->scroll_to_anchor(*anchor,
                                   static_cast<std::int32_t>(column))) {
        fail("table scroll anchor is not visible");
      }
    } else {
      table->scroll_to(*row, static_cast<std::int32_t>(column));
    }
    result.row = table->scroll_row();
    result.column = static_cast<std::uint32_t>(table->horizontal_scroll());
    result.anchor = table->scroll_anchor().value_or(nlohmann::json(nullptr));
  } else if (auto *tree = dynamic_cast<widgets::TreeView *>(target)) {
    if (anchor.has_value()) {
      if (!tree->scroll_to_anchor(*anchor)) {
        fail("tree-view scroll anchor is not visible");
      }
    } else {
      tree->scroll_to(*row);
    }
    result.row = tree->scroll_row();
    result.anchor = tree->scroll_anchor().value_or(nlohmann::json(nullptr));
  } else if (auto *text_view = dynamic_cast<widgets::TextView *>(target)) {
    if (anchor.has_value()) {
      if (!text_view->scroll_to_anchor(*anchor, column)) {
        fail("text-view scroll anchor is invalid or unavailable");
      }
    } else {
      text_view->scroll_to_line(*row, column);
    }
    result.row = text_view->scroll_line();
    result.column = text_view->horizontal_scroll();
    result.anchor = text_view->scroll_anchor();
  } else {
    fail("target widget is not scrollable");
  }
  result.validate();
  return result;
}

std::optional<SelectionResult>
RuntimeControlObjectResolver::selection_apply(std::string_view canonical_target,
                                              const nlohmann::json &ranges) {
  if (!ranges.is_array() || ranges.size() > 4096) {
    fail("selection request ranges must be a bounded array");
  }
  require_exact_json(ranges);
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "selection" && report->object_class != "view" &&
       report->object_class != "widget")) {
    return std::nullopt;
  }

  if (report->object_class == "widget") {
    Widget *widget = tree_->find(report->identifier);
    if (widget == nullptr || widget->address() != canonical_target) {
      return std::nullopt;
    }
    if (!is_selectable_widget(*widget)) {
      fail("target widget is not selectable");
    }
    SelectionResult result{apply_widget_selection(*widget, ranges), 1};
    result.validate();
    return result;
  }

  if (report->object_class == "view") {
    if (report->identifier != selected_view_id_) {
      fail("selection target view is not selected");
    }
    Widget *widget = nullptr;
    for (Widget *root : tree_->base_roots()) {
      widget = first_selectable_widget(*root);
      if (widget != nullptr) {
        break;
      }
    }
    if (widget == nullptr) {
      fail("selection target view has no selectable widget");
    }
    SelectionResult result{apply_widget_selection(*widget, ranges), 1};
    result.validate();
    return result;
  }

  if (sources_.selections == nullptr) {
    return std::nullopt;
  }
  tags::SelectionSet *selection =
      sources_.selections->find_by_id(report->identifier);
  if (selection == nullptr || selection->address() != canonical_target) {
    return std::nullopt;
  }
  nlohmann::json applied = nlohmann::json::array();
  std::uint32_t member_count = 0;
  for (const tags::SelectionMember &member : selection->members()) {
    Widget *widget = tree_->find(member.widget);
    if (widget == nullptr || widget->address() != member.address ||
        !is_selectable_widget(*widget)) {
      continue;
    }
    try {
      nlohmann::json member_ranges = apply_widget_selection(*widget, ranges);
      if (member_count == 0) {
        applied = std::move(member_ranges);
      }
      ++member_count;
    } catch (const std::exception &) {
      // Named sets can contain heterogeneous or dangling widgets. Apply to
      // each compatible live member without rolling back successful peers.
    }
  }
  if (!ranges.empty() && member_count == 0) {
    fail("no live selection member accepts the requested ranges");
  }
  SelectionResult result{std::move(applied), member_count};
  result.validate();
  return result;
}

std::optional<InputResult>
RuntimeControlObjectResolver::input_inject(std::string_view canonical_target,
                                           const nlohmann::json &events,
                                           std::string_view trace_id) {
  const nlohmann::json projections = validate_input_events(events);
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "view" && report->object_class != "widget")) {
    return std::nullopt;
  }
  events::Router *router = tree_->router();
  if (router == nullptr) {
    fail("input router is unavailable");
  }

  Widget *exact_widget = nullptr;
  if (report->object_class == "view") {
    if (report->identifier != selected_view_id_ ||
        canonical_target != selected_view_address_) {
      fail("input target view is not selected");
    }
  } else {
    exact_widget = tree_->find(report->identifier);
    if (exact_widget == nullptr ||
        exact_widget->address() != canonical_target) {
      return std::nullopt;
    }
    if (!exact_widget->mounted() ||
        !events::effectively_visible(*exact_widget) ||
        exact_widget->enablement() != Enablement::ENABLED) {
      fail("widget-scoped input target is not eligible for routing");
    }
    const events::Node *predicted_capture = router->pointer_capture();
    for (const nlohmann::json &projection : projections) {
      const std::string type = projection.at("type").get<std::string>();
      if (type == "input.key.pressed" || type == "input.text" ||
          type == "input.paste") {
        const focus::FocusManager *manager = tree_->focus_manager();
        if (manager == nullptr || manager->focused() != exact_widget) {
          fail("widget-scoped keyboard input requires exact current focus");
        }
        continue;
      }
      const nlohmann::json &payload = projection.at("payload");
      const events::HitResult physical = events::hit_test(
          router->roots(), Point{payload.at("x").get<std::int32_t>(),
                                 payload.at("y").get<std::int32_t>()});
      const events::Node *target =
          predicted_capture == nullptr ? physical.target : predicted_capture;
      if (target != exact_widget) {
        fail("widget-scoped mouse input does not resolve to the exact target");
      }
      if (type == "input.mouse.pressed") {
        predicted_capture = target;
      } else if (type == "input.mouse.released") {
        predicted_capture = nullptr;
      }
    }
  }

  EventEmitter emitter([this] { return application_->next_sequence(); },
                       application_->clock(), "control:input");
  for (const nlohmann::json &projection : projections) {
    router->dispatch_input(
        emitter.emit(projection.at("type").get<std::string>(),
                     projection.at("payload"), std::nullopt, EventPhase::Target,
                     projection.at("modifiers").get<std::vector<std::string>>(),
                     std::string(trace_id)));
  }
  InputResult result{static_cast<std::uint32_t>(projections.size()),
                     std::string(canonical_target)};
  result.validate();
  return result;
}

std::optional<CommandInvocationAdmission>
RuntimeControlObjectResolver::command_invocation_admission(
    std::string_view canonical_target, const nlohmann::json &arguments) const {
  if (sources_.commands == nullptr) {
    return std::nullopt;
  }
  Address address;
  try {
    address = parse(canonical_target);
    if (canonicalize(canonical_target) != canonical_target) {
      return std::nullopt;
    }
  } catch (const AddressError &) {
    return std::nullopt;
  }
  if (address.app != application_->app_id() ||
      address.object_class() != "command" || address.chain.empty()) {
    return std::nullopt;
  }
  const std::string &identifier = address.chain.back().second;
  const commands::AgentInvocationPlan plan =
      sources_.commands->prepare_agent_invocation(identifier, arguments);
  CommandInvocationAdmission admission;
  switch (plan.exposure.kind) {
  case commands::CommandExposureKind::Local:
    fail("command is not exposed to external agents");
  case commands::CommandExposureKind::Safe:
    admission.capability = "command.invoke";
    admission.resource = identifier;
    break;
  case commands::CommandExposureKind::Provider:
    admission.capability = "provider.exec";
    admission.resource = object_address("provider", plan.exposure.provider_id);
    break;
  }
  admission.redacted_arguments = plan.redacted_args;
  admission.validate();
  return admission;
}

std::optional<CommandInvocationStart>
RuntimeControlObjectResolver::command_invoke(
    std::string_view canonical_target, const nlohmann::json &arguments,
    std::string_view trace_id, const CommandInvocationAdmission &admission,
    CommandCompletion completion) {
  if (!completion) {
    fail("command completion callback must be callable");
  }
  const auto current =
      command_invocation_admission(canonical_target, arguments);
  if (!current.has_value()) {
    return std::nullopt;
  }
  if (current->capability != admission.capability ||
      current->resource != admission.resource ||
      current->redacted_arguments != admission.redacted_arguments) {
    fail("command exposure or typed arguments changed after admission");
  }

  const auto report = inspect(canonical_target);
  if (!report.has_value() || report->object_class != "command") {
    return std::nullopt;
  }
  if (admission.capability == "provider.exec") {
    if (sources_.providers == nullptr) {
      fail("provider-backed command has no provider registry");
    }
    Address provider_address;
    try {
      provider_address = parse(admission.resource);
    } catch (const AddressError &) {
      fail("provider-backed command has an invalid provider resource");
    }
    if (provider_address.app != application_->app_id() ||
        provider_address.object_class() != "provider" ||
        provider_address.chain.empty() ||
        sources_.providers->lookup(provider_address.chain.back().second) ==
            nullptr) {
      fail("provider-backed command references an unavailable provider");
    }
  }

  commands::CommandContext context;
  context.view_id = selected_view_id_;
  context.trace_id = std::string(trace_id);
  if (const focus::FocusManager *focus = tree_->focus_manager();
      focus != nullptr) {
    context.target = focus->focused();
    if (focus->active_scope() != nullptr) {
      context.scope_id = focus->active_scope()->id;
    }
  }
  const std::string identifier = report->identifier;
  commands::CommandResult result =
      sources_.commands->invoke(identifier, arguments, std::move(context));
  CommandInvocationStart start;
  start.correlation_id = result.correlation_id;
  if (result.status != commands::CommandStatus::Pending) {
    start.terminal = terminal_command_result(result);
    start.validate();
    return start;
  }
  if (!sources_.commands->observe_pending(
          result.correlation_id,
          [completion = std::move(completion)](
              const commands::CommandResult &terminal) mutable {
            CommandInvocationResult converted;
            try {
              converted = terminal_command_result(terminal);
            } catch (...) {
              converted.status = "failed";
              converted.correlation_id = terminal.correlation_id;
              converted.diagnostic = "invalid terminal command result";
              converted.validate();
            }
            completion(std::move(converted));
          })) {
    sources_.commands->cancel(result.correlation_id,
                              "command completion observer unavailable");
    fail("pending command could not be observed");
  }
  start.validate();
  return start;
}

bool RuntimeControlObjectResolver::command_cancel(
    std::string_view correlation_id, std::string reason) {
  return sources_.commands != nullptr &&
         sources_.commands->cancel(std::string(correlation_id),
                                   std::move(reason));
}

std::optional<persistence::ExportStart>
RuntimeControlObjectResolver::model_export(std::string_view canonical_target,
                                           persistence::ExportRequest request,
                                           std::string_view correlation_id,
                                           ExportCompletion completion) {
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "model" && report->object_class != "semantree" &&
       report->object_class != "selection")) {
    return std::nullopt;
  }
  persistence::ExportDataset dataset;
  if (report->object_class == "model") {
    if (sources_.models == nullptr) {
      return std::nullopt;
    }
    const data::Model *model = sources_.models->lookup(report->identifier);
    if (model == nullptr || model->address() != canonical_target) {
      return std::nullopt;
    }
    if (request.scope == persistence::ExportScope::All) {
      dataset = model_export_all(*model);
    } else {
      if (!request.presentation) {
        fail("export-what-I-see requires a presentation address");
      }
      Address presentation;
      try {
        presentation = parse(*request.presentation);
        if (canonicalize(*request.presentation) != *request.presentation) {
          fail("export presentation is not a canonical widget address");
        }
      } catch (const AddressError &) {
        fail("export presentation is not a canonical widget address");
      }
      if (presentation.app != application_->app_id() ||
          presentation.object_class() != "widget" ||
          presentation.chain.empty()) {
        fail("export presentation is not a canonical widget address");
      }
      Widget *widget = tree_->find(presentation.chain.back().second);
      if (widget == nullptr || widget->address() != *request.presentation) {
        fail("export presentation is not live");
      }
      if (const auto *table = dynamic_cast<const widgets::Table *>(widget);
          table != nullptr &&
          (table->lazy_model() == model ||
           (table->lazy_model() == nullptr && &table->model() == model))) {
        for (const widgets::TableColumnSpec &column : table->columns()) {
          if (!column.hidden) {
            dataset.columns.push_back(column.key);
          }
        }
        widgets::LazyTableModel *const lazy = table->lazy_model();
        for (const std::size_t index : table->index_vector()) {
          if (lazy != nullptr) {
            dataset.records.push_back(lazy->record_at(index));
          } else {
            dataset.records.push_back(table->model().buffer().at(index).record);
          }
        }
      } else if (const auto *list =
                     dynamic_cast<const widgets::ListView *>(widget);
                 list != nullptr && &list->model() == model) {
        for (const std::size_t index : list->index_vector()) {
          dataset.records.push_back(list->model().at(index));
        }
      } else if (const auto *tree =
                     dynamic_cast<const widgets::TreeView *>(widget);
                 tree != nullptr && &tree->model() == model) {
        for (const nlohmann::json &key : tree->visible_keys()) {
          const nlohmann::json *value = tree->model().get(key);
          if (value == nullptr) {
            continue;
          }
          nlohmann::json record = *value;
          if (!record.is_object()) {
            record = {{"value", std::move(record)}};
          }
          record["_parent"] = tree->model().parent_of(key) == nullptr
                                  ? nlohmann::json(nullptr)
                                  : *tree->model().parent_of(key);
          dataset.records.push_back(std::move(record));
        }
      } else {
        fail("export presentation does not present the target model");
      }
      dataset.validate();
    }
  } else if (report->object_class == "semantree") {
    const SemanticTree semantic(*tree_);
    if (semantic.address() != canonical_target) {
      return std::nullopt;
    }
    dataset = semantic_export_dataset(semantic.snapshot());
  } else {
    if (sources_.selections == nullptr) {
      return std::nullopt;
    }
    tags::SelectionSet *selection =
        sources_.selections->find_by_id(report->identifier);
    if (selection == nullptr || selection->address() != canonical_target) {
      return std::nullopt;
    }
    const nlohmann::json projection = selection->to_json();
    dataset.records = projection.at("members");
    dataset.validate();
  }
  persistence::ExportService *service = sources_.exports;
  if (service == nullptr) {
    if (!owned_exports_) {
      owned_exports_ = std::make_unique<persistence::ExportService>();
    }
    service = owned_exports_.get();
  }
  return service->start(std::move(request), std::move(dataset),
                        std::string(correlation_id), std::move(completion));
}

bool RuntimeControlObjectResolver::model_export_cancel(
    std::string_view correlation_id, std::string reason) {
  persistence::ExportService *service = sources_.exports;
  if (service == nullptr) {
    service = owned_exports_.get();
  }
  return service != nullptr &&
         service->cancel(correlation_id, std::move(reason));
}

std::optional<SnapshotStart> RuntimeControlObjectResolver::snapshot_capture(
    std::string_view canonical_target, std::string_view correlation_id,
    SnapshotCompletion completion) {
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "app" && report->object_class != "view") ||
      sources_.snapshot_control == nullptr) {
    return std::nullopt;
  }
  return sources_.snapshot_control->capture(std::string(canonical_target),
                                            std::string(correlation_id),
                                            std::move(completion));
}

std::optional<SnapshotStart> RuntimeControlObjectResolver::snapshot_restore(
    std::string_view canonical_target, std::string_view snapshot_address,
    std::string_view correlation_id, SnapshotCompletion completion) {
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "app" && report->object_class != "view") ||
      sources_.snapshot_control == nullptr) {
    return std::nullopt;
  }
  return sources_.snapshot_control->restore(
      std::string(canonical_target), std::string(snapshot_address),
      std::string(correlation_id), std::move(completion));
}

bool RuntimeControlObjectResolver::snapshot_cancel(
    std::string_view correlation_id, std::string reason) {
  return sources_.snapshot_control != nullptr &&
         sources_.snapshot_control->cancel(correlation_id, std::move(reason));
}

std::optional<LifecycleResult> RuntimeControlObjectResolver::lifecycle_control(
    std::string_view canonical_target, std::string_view action,
    std::string reason, std::string_view trace_id) {
  const auto report = inspect(canonical_target);
  if (!report ||
      (report->object_class != "app" && report->object_class != "view" &&
       report->object_class != "session")) {
    return std::nullopt;
  }
  require_text(action, 32, "lifecycle action");
  require_text(reason, 1024, "lifecycle reason");
  require_text(trace_id, 256, "lifecycle trace id");

  LifecycleResult result;
  result.action = std::string(action);
  if (report->object_class == "app") {
    if (action != "stop") {
      fail("application lifecycle supports only stop");
    }
    if (application_->state() == AppState::STOPPING ||
        application_->state() == AppState::TERMINATED) {
      fail("application lifecycle stop requires a non-terminal state");
    }
    result.from_state = to_string(application_->state());
    application_->run_shutdown(std::move(reason));
    result.to_state = to_string(application_->state());
  } else if (report->object_class == "view") {
    if (action != "stop") {
      fail("view lifecycle supports only stop");
    }
    result.from_state =
        to_string(application_->views().state(report->identifier));
    if (report->identifier == selected_view_id_) {
      application_->run_shutdown(std::move(reason));
      result.to_state = "TERMINATED";
    } else {
      application_->views().terminate(report->identifier, std::move(reason));
      result.to_state =
          to_string(application_->views().state(report->identifier));
    }
  } else {
    if (sources_.sessions == nullptr) {
      return std::nullopt;
    }
    const auto current = sources_.sessions->find(report->identifier);
    if (!current || current->address != canonical_target) {
      return std::nullopt;
    }
    result.from_state = to_string(current->state);
    SessionRecord transitioned;
    if (action == "pause") {
      transitioned = sources_.sessions->pause(
          report->identifier, std::string(trace_id), std::move(reason));
    } else if (action == "resume") {
      transitioned = sources_.sessions->resume(
          report->identifier, std::string(trace_id), std::move(reason));
    } else if (action == "quarantine") {
      transitioned = sources_.sessions->quarantine(
          report->identifier, std::string(trace_id), std::move(reason));
    } else if (action == "stop") {
      transitioned = sources_.sessions->disconnect(
          report->identifier, std::string(trace_id), std::move(reason));
    } else {
      fail("session lifecycle action is unknown");
    }
    result.to_state = to_string(transitioned.state);
  }
  result.validate();
  return result;
}

std::string
RuntimeControlObjectResolver::view_address(std::string_view identifier) const {
  return app_address_ + "/view/" + encode_segment(identifier);
}

std::string RuntimeControlObjectResolver::overlay_address(
    std::string_view identifier) const {
  return object_address("overlay", identifier);
}

std::string RuntimeControlObjectResolver::object_address(
    std::string_view object_class, std::string_view identifier) const {
  return app_address_ + "/" + std::string(object_class) + "/" +
         encode_segment(identifier);
}

std::vector<std::string> RuntimeControlObjectResolver::command_ids() const {
  if (sources_.commands == nullptr) {
    return {};
  }
  std::set<std::string> identifiers;
  for (const auto &metadata : sources_.commands->metadata()) {
    identifiers.insert(metadata.id);
  }
  for (const auto &metadata : sources_.commands->alias_metadata()) {
    identifiers.insert(metadata.id);
  }
  return {identifiers.begin(), identifiers.end()};
}

std::vector<std::string>
RuntimeControlObjectResolver::application_children(bool bounded) const {
  std::vector<std::string> addresses;
  for (const std::string &identifier : application_->views().ids()) {
    addresses.push_back(view_address(identifier));
  }
  addresses.push_back(SemanticTree(*tree_).address());
  for (Widget *root : tree_->overlay_roots()) {
    addresses.push_back(overlay_address(root->id()));
  }
  if (sources_.providers != nullptr) {
    for (const std::string &identifier : sources_.providers->provider_ids()) {
      addresses.push_back(object_address("provider", identifier));
    }
  }
  if (sources_.models != nullptr) {
    for (const std::string &identifier : sources_.models->model_ids()) {
      addresses.push_back(object_address("model", identifier));
    }
  }
  if (sources_.bindings != nullptr) {
    for (const std::string &identifier : sources_.bindings->binding_ids()) {
      addresses.push_back(object_address("binding", identifier));
    }
  }
  for (const std::string &identifier : command_ids()) {
    addresses.push_back(object_address("command", identifier));
  }
  if (sources_.tags != nullptr) {
    for (const std::string &identifier : sources_.tags->tag_names()) {
      addresses.push_back(object_address("tag", identifier));
    }
  }
  if (sources_.selections != nullptr) {
    for (const std::string &identifier : sources_.selections->ids()) {
      addresses.push_back(object_address("selection", identifier));
    }
  }
  if (sources_.approvals != nullptr) {
    for (const std::string &identifier : sources_.approvals->identifiers()) {
      addresses.push_back(object_address("approval", identifier));
    }
  }
  if (sources_.sessions != nullptr) {
    for (const std::string &identifier : sources_.sessions->identifiers()) {
      addresses.push_back(object_address("session", identifier));
    }
  }
  if (sources_.diagnostics != nullptr) {
    for (std::size_t index = 0; index < sources_.diagnostics->size(); ++index) {
      addresses.push_back(
          object_address("diagnostic", "d" + std::to_string(index + 1)));
    }
  }
  if (sources_.snapshots != nullptr) {
    for (const RuntimeSnapshotRecord &record : *sources_.snapshots) {
      addresses.push_back(object_address("snapshot", record.identifier));
    }
  }
  normalize_addresses(addresses, bounded);
  return addresses;
}

std::vector<std::string>
RuntimeControlObjectResolver::tag_children(std::string_view identifier,
                                           bool bounded) const {
  std::vector<std::string> children;
  if (sources_.tags == nullptr) {
    return children;
  }
  for (const tags::TaggableNode *node :
       sources_.tags->tag_members(identifier)) {
    Widget *widget = tree_->find(node->id());
    if (widget != nullptr) {
      children.push_back(widget->address());
    }
  }
  deduplicate_addresses(children, bounded);
  return children;
}

std::vector<std::string>
RuntimeControlObjectResolver::selection_children(std::string_view identifier,
                                                 bool bounded) const {
  std::vector<std::string> children;
  if (sources_.selections == nullptr) {
    return children;
  }
  tags::SelectionSet *selection = sources_.selections->find_by_id(identifier);
  if (selection == nullptr) {
    return children;
  }
  for (const tags::SelectionMember &member : selection->members()) {
    children.push_back(member.address);
  }
  deduplicate_addresses(children, bounded);
  return children;
}

std::optional<InspectionReport>
RuntimeControlObjectResolver::inspect(std::string_view canonical_target) const {
  Address address;
  try {
    if (canonicalize(canonical_target) != canonical_target) {
      fail("resolver target must be canonical");
    }
    address = parse(canonical_target);
  } catch (const AddressError &) {
    fail("resolver target is invalid");
  }
  if (address.app != application_->app_id()) {
    return std::nullopt;
  }
  if (address.chain.empty()) {
    std::vector<std::string> children = application_children(true);
    return InspectionReport{"app", application_->app_id(),
                            "application " + application_->app_id() + " [" +
                                std::string(to_string(application_->state())) +
                                "]",
                            std::move(children)};
  }
  if (address.chain.size() == 1 && address.chain[0].first == "view") {
    const std::string &identifier = address.chain[0].second;
    if (!application_->views().contains(identifier)) {
      return std::nullopt;
    }
    std::vector<std::string> children;
    if (identifier == selected_view_id_) {
      for (Widget *root : tree_->base_roots()) {
        children.push_back(root->address());
      }
    }
    return InspectionReport{
        "view", identifier,
        "view " + identifier + " [" +
            std::string(to_string(application_->views().state(identifier))) +
            "; " +
            std::string(
                to_string(application_->views().availability(identifier))) +
            "]",
        std::move(children)};
  }
  if (address.chain.size() == 2 && address.chain[1].first == "widget") {
    bool valid_scope = address.chain[0] ==
                       std::make_pair(std::string("view"), selected_view_id_);
    if (!valid_scope && address.chain[0].first == "overlay") {
      for (Widget *root : tree_->overlay_roots()) {
        if (root->id() == address.chain[0].second) {
          valid_scope = true;
          break;
        }
      }
    }
    if (!valid_scope) {
      return std::nullopt;
    }
    const std::string &identifier = address.chain[1].second;
    Widget *widget = tree_->find(identifier);
    if (widget == nullptr || widget->address() != canonical_target) {
      return std::nullopt;
    }
    std::vector<std::string> children;
    children.reserve(widget->child_count());
    for (std::size_t index = 0; index < widget->child_count(); ++index) {
      Widget *child = widget->child_widget(index);
      if (child != nullptr) {
        children.push_back(child->address());
      }
    }
    return InspectionReport{
        "widget", identifier,
        std::string(widget->type_name()) + " widget " + identifier + " [" +
            std::string(to_string(widget->lifecycle())) + "]",
        std::move(children)};
  }
  if (address.chain.size() != 1) {
    return std::nullopt;
  }
  const std::string &object_class = address.chain[0].first;
  const std::string &identifier = address.chain[0].second;
  if (object_class == "overlay") {
    for (Widget *root : tree_->overlay_roots()) {
      if (root->id() == identifier) {
        return InspectionReport{
            "overlay",
            identifier,
            bounded_summary("overlay " + identifier + " [mounted]"),
            {root->address()}};
      }
    }
    return std::nullopt;
  }
  if (object_class == "semantree") {
    const SemanticTree semantic(*tree_);
    if (identifier != selected_view_id_ ||
        semantic.address() != canonical_target) {
      return std::nullopt;
    }
    const nlohmann::json snapshot = semantic.snapshot();
    std::vector<std::string> children;
    for (Widget *root : tree_->base_roots()) {
      children.push_back(root->address());
    }
    for (Widget *root : tree_->overlay_roots()) {
      children.push_back(root->address());
    }
    return InspectionReport{
        "semantree", identifier,
        bounded_summary(
            "semantic tree " + identifier + " [" +
            std::to_string(snapshot.at("nodeCount").get<std::size_t>()) +
            " nodes]"),
        std::move(children)};
  }
  if (object_class == "provider" && sources_.providers != nullptr) {
    data::Provider *provider = sources_.providers->lookup(identifier);
    if (provider == nullptr || provider->address() != canonical_target) {
      return std::nullopt;
    }
    return InspectionReport{
        "provider",
        identifier,
        bounded_summary("provider " + identifier + " [" +
                        std::string(data::to_string(provider->state())) + "]"),
        {}};
  }
  if (object_class == "model" && sources_.models != nullptr) {
    data::Model *model = sources_.models->lookup(identifier);
    if (model == nullptr || model->address() != canonical_target) {
      return std::nullopt;
    }
    return InspectionReport{
        "model",
        identifier,
        bounded_summary(std::string(data::to_string(model->kind())) +
                        " model " + identifier + " [revision " +
                        std::to_string(model->version()) + "]"),
        {}};
  }
  if (object_class == "binding" && sources_.bindings != nullptr) {
    data::Binding *binding = sources_.bindings->lookup(identifier);
    if (binding == nullptr || binding->address() != canonical_target) {
      return std::nullopt;
    }
    return InspectionReport{
        "binding",
        identifier,
        bounded_summary("binding " + identifier + " [" +
                        (binding->enabled() ? "enabled" : "disabled") + "]"),
        {}};
  }
  if (object_class == "command" && sources_.commands != nullptr) {
    const commands::CommandRegistry::AliasMetadata *alias =
        sources_.commands->alias_metadata(identifier);
    const commands::CommandRegistry::Metadata *metadata =
        sources_.commands->lookup(identifier);
    if (alias == nullptr && metadata == nullptr) {
      return std::nullopt;
    }
    std::string title;
    if (alias != nullptr) {
      if (!alias->title.empty()) {
        title = alias->title;
      } else if (!alias->description.empty()) {
        title = alias->description;
      } else {
        title = "alias of " + alias->target;
      }
    } else {
      title = metadata->title;
    }
    return InspectionReport{
        "command",
        identifier,
        bounded_summary("command " + identifier + " [" + title + "]"),
        {}};
  }
  if (object_class == "tag" && sources_.tags != nullptr) {
    const std::vector<std::string> names = sources_.tags->tag_names();
    if (!std::binary_search(names.begin(), names.end(), identifier)) {
      return std::nullopt;
    }
    std::vector<std::string> children = tag_children(identifier, true);
    return InspectionReport{
        "tag", identifier,
        bounded_summary(
            "tag " + identifier + " [" +
            std::to_string(sources_.tags->tag_cardinality(identifier)) +
            " members]"),
        std::move(children)};
  }
  if (object_class == "selection" && sources_.selections != nullptr) {
    tags::SelectionSet *selection = sources_.selections->find_by_id(identifier);
    if (selection == nullptr || selection->address() != canonical_target) {
      return std::nullopt;
    }
    std::vector<std::string> children = selection_children(identifier, true);
    return InspectionReport{
        "selection", identifier,
        bounded_summary(
            std::string(tags::to_string(selection->mode())) + " selection " +
            identifier + " [revision " + std::to_string(selection->revision()) +
            "; " + std::to_string(selection->members().size()) + " members]"),
        std::move(children)};
  }
  if (object_class == "approval" && sources_.approvals != nullptr) {
    const auto approval = sources_.approvals->find(identifier);
    if (!approval.has_value() || approval->address != canonical_target) {
      return std::nullopt;
    }
    return InspectionReport{
        "approval",
        identifier,
        bounded_summary("approval " + identifier + " [" +
                        to_string(approval->state) + "; risk " +
                        to_string(approval->request.risk) + "]"),
        {}};
  }
  if (object_class == "session" && sources_.sessions != nullptr) {
    const auto session = sources_.sessions->find(identifier);
    if (!session.has_value() || session->address != canonical_target) {
      return std::nullopt;
    }
    return InspectionReport{
        "session",
        identifier,
        bounded_summary(std::string(to_string(session->adapter)) + " session " +
                        identifier + " [" + to_string(session->state) + "; " +
                        std::to_string(session->grants.size()) +
                        " grants; client " + session->identity.name + "]"),
        {}};
  }
  if (object_class == "diagnostic" && sources_.diagnostics != nullptr) {
    if (identifier.size() < 2 || identifier.front() != 'd' ||
        identifier[1] == '0') {
      return std::nullopt;
    }
    std::size_t ordinal = 0;
    const char *begin = identifier.data() + 1;
    const char *end = identifier.data() + identifier.size();
    const auto parsed = std::from_chars(begin, end, ordinal);
    if (parsed.ec != std::errc{} || parsed.ptr != end || ordinal == 0 ||
        ordinal > sources_.diagnostics->size()) {
      return std::nullopt;
    }
    return InspectionReport{"diagnostic",
                            identifier,
                            "diagnostic " + identifier + " [recorded]",
                            {}};
  }
  if (object_class == "snapshot" && sources_.snapshots != nullptr) {
    const auto record =
        std::find_if(sources_.snapshots->begin(), sources_.snapshots->end(),
                     [&identifier](const RuntimeSnapshotRecord &candidate) {
                       return candidate.identifier == identifier;
                     });
    if (record == sources_.snapshots->end()) {
      return std::nullopt;
    }
    return InspectionReport{
        "snapshot",
        identifier,
        bounded_summary("snapshot " + identifier + " [created " +
                        std::to_string(record->created_ms) + "; " +
                        std::to_string(record->section_count) + " sections]"),
        {}};
  }
  return std::nullopt;
}

std::optional<ObjectState>
RuntimeControlObjectResolver::get(std::string_view canonical_target) const {
  const auto report = inspect(canonical_target);
  if (!report || !readable_class(report->object_class)) {
    return std::nullopt;
  }
  const std::string &object_class = report->object_class;
  const std::string &identifier = report->identifier;
  nlohmann::json state = nlohmann::json::object();
  if (object_class == "widget") {
    Widget *widget = tree_->find(identifier);
    if (widget == nullptr || widget->address() != canonical_target) {
      return std::nullopt;
    }
    state = widget->inspect();
  } else if (object_class == "provider") {
    data::Provider *provider = sources_.providers->lookup(identifier);
    if (provider == nullptr || provider->address() != canonical_target) {
      return std::nullopt;
    }
    nlohmann::json last_good = {{"present", provider->has_good_sample()}};
    if (provider->has_good_sample()) {
      last_good["timestampMs"] = provider->last_good_timestamp_ms();
      last_good["value"] = provider->last_good_value();
    }
    state = {{"status", data::to_string(provider->state())},
             {"mode", provider_mode(provider->mode())},
             {"flowPaused", provider->flow_paused()},
             {"counters", provider->counters().to_json()},
             {"lastGood", std::move(last_good)}};
  } else if (object_class == "model") {
    data::Model *model = sources_.models->lookup(identifier);
    if (model == nullptr || model->address() != canonical_target) {
      return std::nullopt;
    }
    state = {{"kind", data::to_string(model->kind())},
             {"revision", model->version()},
             {"notificationCounters", model->notification_counters().to_json()},
             {"value", model->to_json()}};
  } else if (object_class == "binding") {
    data::Binding *binding = sources_.bindings->lookup(identifier);
    if (binding == nullptr || binding->address() != canonical_target) {
      return std::nullopt;
    }
    nlohmann::json errors = nlohmann::json::array();
    for (const data::BindingErrorRecord &error : binding->errors()) {
      errors.push_back(error.to_json());
    }
    state = {
        {"enabled", binding->enabled()},
        {"revision", binding->reevaluation_revision()},
        {"lastReevaluationOutcome",
         binding->last_reevaluation_outcome()
             ? nlohmann::json(binding_reevaluation_outcome(
                   *binding->last_reevaluation_outcome()))
             : nlohmann::json(nullptr)},
        {"declaration", binding->declaration().to_json()},
        {"counters", binding_counters(binding->counters())},
        {"queueCounters", binding_queue_counters(binding->queue_counters())},
        {"errors", std::move(errors)}};
  } else if (object_class == "command") {
    const commands::CommandRegistry::AliasMetadata *alias =
        sources_.commands->alias_metadata(identifier);
    const commands::CommandRegistry::Metadata *metadata =
        sources_.commands->lookup(identifier);
    if (alias != nullptr) {
      state = {{"kind", "alias"},
               {"target", alias->target},
               {"title", alias->title},
               {"description", alias->description}};
    } else if (metadata != nullptr) {
      nlohmann::json arguments = nlohmann::json::array();
      for (const commands::ArgField &field : metadata->arg_schema) {
        arguments.push_back({{"name", field.name},
                             {"kind", argument_kind(field.kind)},
                             {"required", field.required},
                             {"sensitive", field.sensitive}});
      }
      state = {{"kind", "command"},
               {"title", metadata->title},
               {"arguments", std::move(arguments)}};
    } else {
      return std::nullopt;
    }
  } else if (object_class == "selection") {
    tags::SelectionSet *selection = sources_.selections->find_by_id(identifier);
    if (selection == nullptr || selection->address() != canonical_target) {
      return std::nullopt;
    }
    state = selection->to_json();
  } else if (object_class == "approval") {
    const auto approval = sources_.approvals->find(identifier);
    if (!approval || approval->address != canonical_target) {
      return std::nullopt;
    }
    const ApprovalRequest &request = approval->request;
    state = {{"status", to_string(approval->state)},
             {"createdMs", approval->created_ms},
             {"updatedMs", approval->updated_ms},
             {"verdict", approval->verdict
                             ? nlohmann::json(to_string(*approval->verdict))
                             : nlohmann::json(nullptr)},
             {"scope", approval->scope
                           ? nlohmann::json(to_string(*approval->scope))
                           : nlohmann::json(nullptr)},
             {"via", approval->via ? nlohmann::json(to_string(*approval->via))
                                    : nlohmann::json(nullptr)},
             {"rememberedPolicyId",
              approval->remembered_policy_id
                  ? nlohmann::json(*approval->remembered_policy_id)
                  : nlohmann::json(nullptr)},
             {"request",
              {{"capability", request.capability},
               {"operation", request.operation},
               {"target", request.target},
               {"arguments", request.arguments},
               {"origin", request.origin.to_json()},
               {"risk", to_string(request.risk)},
               {"traceId", request.trace_id},
               {"consequences", request.consequences},
               {"previewRef", request.preview_ref},
               {"dataLeaving", request.data_leaving},
               {"timeoutMs", request.timeout_ms},
               {"timeoutDefault", to_string(request.timeout_default)},
               {"sessionId", request.session_id}}}};
  } else if (object_class == "diagnostic") {
    std::size_t ordinal = 0;
    const char *begin = identifier.data() + 1;
    const char *end = identifier.data() + identifier.size();
    const auto parsed = std::from_chars(begin, end, ordinal);
    if (parsed.ec != std::errc{} || parsed.ptr != end || ordinal == 0 ||
        ordinal > sources_.diagnostics->size()) {
      return std::nullopt;
    }
    state = {{"message", sources_.diagnostics->at(ordinal - 1)}};
  } else {
    state = SemanticTree(*tree_).snapshot();
  }
  ObjectState result{object_class, identifier, std::string(canonical_target),
                     std::move(state)};
  result.validate();
  return result;
}

std::optional<WatchSnapshot> RuntimeControlObjectResolver::watch_snapshot(
    std::string_view canonical_target) const {
  const auto report = inspect(canonical_target);
  if (!report || !watchable_class(report->object_class)) {
    return std::nullopt;
  }
  nlohmann::json state = nlohmann::json::object();
  if (report->object_class == "view") {
    nlohmann::json roots = nlohmann::json::array();
    if (report->identifier == selected_view_id_) {
      for (Widget *root : tree_->base_roots()) {
        roots.push_back(root->address());
      }
    }
    state = {
        {"state", to_string(application_->views().state(report->identifier))},
        {"availability",
         to_string(application_->views().availability(report->identifier))},
        {"selected", report->identifier == selected_view_id_},
        {"rootAddresses", std::move(roots)}};
  } else if (report->object_class == "tag") {
    state = {{"indexGeneration", sources_.tags->generation()},
             {"memberAddresses", tag_children(report->identifier, false)}};
  } else {
    const auto readable = get(canonical_target);
    if (!readable) {
      return std::nullopt;
    }
    state = readable->state;
  }
  WatchSnapshot result{report->object_class, report->identifier,
                       std::string(canonical_target), std::move(state)};
  result.validate();
  return result;
}

std::optional<std::vector<std::string>>
RuntimeControlObjectResolver::list(std::string_view canonical_scope) const {
  const auto report = inspect(canonical_scope);
  if (!report) {
    return std::nullopt;
  }
  if (report->object_class == "app") {
    return application_children(false);
  }
  if (report->object_class == "view" &&
      report->identifier == selected_view_id_) {
    std::vector<std::string> addresses;
    for (Widget *root : tree_->base_roots()) {
      std::vector<std::string> subtree = widget_subtree(*root);
      addresses.insert(addresses.end(), subtree.begin(), subtree.end());
    }
    return addresses;
  }
  if (report->object_class == "overlay") {
    for (Widget *root : tree_->overlay_roots()) {
      if (root->id() == report->identifier) {
        return widget_subtree(*root);
      }
    }
    return std::vector<std::string>{};
  }
  if (report->object_class == "tag") {
    return tag_children(report->identifier, false);
  }
  if (report->object_class == "selection") {
    return selection_children(report->identifier, false);
  }
  static const std::set<std::string> empty_list_classes = {
      "view",    "overlay", "provider",  "model",
      "command", "tag",     "selection", "snapshot"};
  if (empty_list_classes.count(report->object_class) != 0) {
    return std::vector<std::string>{};
  }
  return std::nullopt;
}

} // namespace avui::control
