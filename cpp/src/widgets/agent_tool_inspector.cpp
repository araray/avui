#include <avui/widgets/agent_tool_inspector.hpp>

#include <algorithm>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxCalls = 100000;
constexpr std::size_t kMaxPreview = 64 * 1024;
constexpr std::size_t kMaxDetail = 4 * 1024 * 1024;
constexpr std::size_t kMaxTotal = 256 * 1024 * 1024;
constexpr std::string_view kRedactionMask = "***REDACTED***";
constexpr std::string_view kCommandPrefix = "command:";

bool contains_redaction(const nlohmann::json &value) {
  if (value.is_string()) {
    const std::string &selected = value.get_ref<const std::string &>();
    return selected.find(kRedactionMask) != std::string::npos ||
           selected.find("[REDACTED]") != std::string::npos;
  }
  if (value.is_array()) {
    return std::any_of(value.begin(), value.end(), contains_redaction);
  }
  if (value.is_object()) {
    return std::any_of(value.begin(), value.end(), [](const auto &item) {
      return contains_redaction(item);
    });
  }
  return false;
}

std::string first_bytes(std::string_view value, std::size_t maximum,
                        bool &truncated) {
  if (value.size() <= maximum) {
    truncated = false;
    return std::string(value);
  }
  std::string output;
  output.reserve(maximum);
  for (const auto &cluster : text::grapheme_clusters(value)) {
    if (output.size() + cluster.byte_length > maximum) {
      break;
    }
    output.append(value.substr(cluster.byte_offset, cluster.byte_length));
  }
  truncated = true;
  return output;
}

std::string display_value(const nlohmann::json &value, bool present,
                          std::size_t maximum) {
  if (!present) {
    return "(empty)";
  }
  std::string selected =
      value.is_string() ? value.get<std::string>() : value.dump();
  if (selected.empty() || selected == "{}" || selected == "null") {
    return "(empty)";
  }
  bool truncated = false;
  selected = first_bytes(selected, maximum, truncated);
  if (truncated) {
    selected += "…";
  }
  return selected;
}

std::string display_text(std::string_view value, bool redacted,
                         std::size_t maximum) {
  if (value.empty()) {
    return "(empty)";
  }
  bool truncated = false;
  std::string selected = first_bytes(value, maximum, truncated);
  if (truncated) {
    selected += "…";
  }
  if (redacted && selected == kRedactionMask) {
    return "[redacted]";
  }
  return selected;
}

std::string canonical_command_address(std::string selected) {
  if (selected.rfind(kCommandPrefix, 0) == 0) {
    const std::string id = selected.substr(kCommandPrefix.size());
    return commands::valid_command_id(id) ? selected : std::string{};
  }
  return commands::valid_command_id(selected)
             ? std::string(kCommandPrefix) + selected
             : std::string{};
}

WidgetConfig child_config(std::string id, std::string type, std::string role) {
  WidgetConfig config;
  config.id = std::move(id);
  config.type_name = std::move(type);
  config.style_role = std::move(role);
  config.focusable = false;
  return config;
}

std::vector<data::ColumnMeta> inspector_columns() {
  return {
      {"call_id", "string", "fixed(12)", true, true, "Call"},
      {"tool", "string", "fixed(14)", true, true, "Tool"},
      {"command", "string", "fixed(22)", true, true, "Command"},
      {"status", "string", "fixed(10)", true, true, "Status"},
      {"duration", "string", "fixed(10)", true, false, "Duration"},
      {"arguments", "string", "auto", false, true, "Arguments"},
      {"stdout", "string", "auto", false, true, "Stdout"},
      {"stderr", "string", "auto", false, true, "Stderr"},
      {"result", "string", "auto", false, true, "Result"},
      {"error", "string", "auto", false, true, "Error"},
      {"trace", "string", "fixed(16)", true, true, "Trace"},
  };
}

} // namespace

const char *to_string(ToolCallStatus status) noexcept {
  switch (status) {
  case ToolCallStatus::Running:
    return "running";
  case ToolCallStatus::Succeeded:
    return "succeeded";
  case ToolCallStatus::Failed:
    return "failed";
  case ToolCallStatus::Cancelled:
    return "cancelled";
  }
  return "running";
}

std::optional<ToolCallStatus>
tool_call_status_from_string(std::string_view value) noexcept {
  if (value == "running")
    return ToolCallStatus::Running;
  if (value == "succeeded")
    return ToolCallStatus::Succeeded;
  if (value == "failed")
    return ToolCallStatus::Failed;
  if (value == "cancelled")
    return ToolCallStatus::Cancelled;
  return std::nullopt;
}

AgentToolInspectorModel::AgentToolInspectorModel(
    AgentToolInspectorConfig config, data::RedactionPolicy redaction)
    : config_(config), redactor_(std::move(redaction)) {
  if (config_.capacity < 1 || config_.capacity > kMaxCalls ||
      config_.preview_bytes < 1 || config_.preview_bytes > kMaxPreview ||
      config_.detail_bytes < config_.preview_bytes ||
      config_.detail_bytes > kMaxDetail ||
      config_.max_total_bytes < config_.detail_bytes ||
      config_.max_total_bytes > kMaxTotal) {
    throw std::invalid_argument(
        "agent-tool-inspector bounds must satisfy capacity [1,100000], "
        "preview [1,65536], preview <= detail <= 4194304, and detail <= "
        "total <= 268435456");
  }
}

const ToolCallRecord *
AgentToolInspectorModel::call(std::string_view call_id) const noexcept {
  const auto found = std::find_if(calls_.begin(), calls_.end(),
                                  [call_id](const ToolCallRecord &value) {
                                    return value.call_id == call_id;
                                  });
  return found == calls_.end() ? nullptr : &*found;
}

ToolCallRecord *
AgentToolInspectorModel::mutable_call(std::string_view call_id) noexcept {
  return const_cast<ToolCallRecord *>(std::as_const(*this).call(call_id));
}

bool AgentToolInspectorModel::legal_transition(ToolCallStatus from,
                                               ToolCallStatus to) noexcept {
  return from == ToolCallStatus::Running && to != ToolCallStatus::Running;
}

std::string
AgentToolInspectorModel::bounded_text(std::string safe, bool &truncated,
                                      std::uint64_t &dropped) const {
  bool selected_truncated = false;
  std::string selected =
      first_bytes(safe, config_.detail_bytes, selected_truncated);
  truncated = truncated || selected_truncated;
  dropped += static_cast<std::uint64_t>(safe.size() - selected.size());
  return selected;
}

nlohmann::json AgentToolInspectorModel::bounded_json(nlohmann::json value,
                                                     bool &truncated) const {
  const std::string serialized = value.dump();
  if (serialized.size() <= config_.detail_bytes) {
    return value;
  }
  bool ignored = false;
  truncated = true;
  return first_bytes(serialized, config_.detail_bytes, ignored);
}

std::size_t
AgentToolInspectorModel::record_bytes(const ToolCallRecord &call) const {
  return call.call_id.size() + call.tool_name.size() +
         call.command_address.size() + call.arguments.dump().size() +
         call.stdout_text.size() + call.stderr_text.size() +
         (call.result_present ? call.result.dump().size() : 0) +
         call.error_digest.size() + call.trace_id.size();
}

void AgentToolInspectorModel::enforce_retention() {
  retained_bytes_ = 0;
  for (const auto &selected : calls_)
    retained_bytes_ += record_bytes(selected);
  while (calls_.size() > 1 && (calls_.size() > config_.capacity ||
                               retained_bytes_ > config_.max_total_bytes)) {
    const std::size_t bytes = record_bytes(calls_.front());
    retained_bytes_ -= bytes;
    dropped_bytes_ += bytes;
    ++dropped_calls_;
    calls_.pop_front();
  }
}

void AgentToolInspectorModel::changed() {
  enforce_retention();
  ++revision_;
  const auto snapshot = observers_;
  for (const auto &[_, observer] : snapshot) {
    if (observer)
      observer();
  }
}

bool AgentToolInspectorModel::begin_call(
    std::string call_id, std::string tool_name, std::string command_address,
    nlohmann::json arguments, std::string trace_id, std::int64_t monotonic_ms) {
  command_address = canonical_command_address(std::move(command_address));
  if (call_id.empty() || tool_name.empty() || command_address.empty() ||
      trace_id.empty() || monotonic_ms < 0 || call(call_id) != nullptr) {
    return false;
  }
  redactor_.redact(arguments);
  ToolCallRecord selected;
  selected.call_id = std::move(call_id);
  selected.tool_name = text::sanitize(tool_name);
  selected.command_address = std::move(command_address);
  selected.arguments_redacted = contains_redaction(arguments);
  selected.arguments =
      bounded_json(std::move(arguments), selected.arguments_truncated);
  selected.trace_id = text::sanitize(trace_id);
  selected.started_ms = monotonic_ms;
  calls_.push_back(std::move(selected));
  changed();
  return true;
}

bool AgentToolInspectorModel::append_stdout(std::string_view call_id,
                                            std::string_view value) {
  ToolCallRecord *selected = mutable_call(call_id);
  if (selected == nullptr || selected->status != ToolCallStatus::Running)
    return false;
  std::string safe = redactor_.redact_text(text::sanitize(value));
  if (selected->stdout_truncated) {
    selected->stdout_dropped_bytes += safe.size();
  } else {
    selected->stdout_text =
        bounded_text(selected->stdout_text + safe, selected->stdout_truncated,
                     selected->stdout_dropped_bytes);
  }
  changed();
  return true;
}

bool AgentToolInspectorModel::append_stderr(std::string_view call_id,
                                            std::string_view value) {
  ToolCallRecord *selected = mutable_call(call_id);
  if (selected == nullptr || selected->status != ToolCallStatus::Running)
    return false;
  std::string safe = redactor_.redact_text(text::sanitize(value));
  if (selected->stderr_truncated) {
    selected->stderr_dropped_bytes += safe.size();
  } else {
    selected->stderr_text =
        bounded_text(selected->stderr_text + safe, selected->stderr_truncated,
                     selected->stderr_dropped_bytes);
  }
  changed();
  return true;
}

bool AgentToolInspectorModel::set_result(std::string_view call_id,
                                         nlohmann::json value) {
  ToolCallRecord *selected = mutable_call(call_id);
  if (selected == nullptr || selected->status != ToolCallStatus::Running)
    return false;
  redactor_.redact(value);
  selected->result = bounded_json(std::move(value), selected->result_truncated);
  selected->result_present = true;
  changed();
  return true;
}

bool AgentToolInspectorModel::finish_call(std::string_view call_id,
                                          ToolCallStatus status,
                                          std::int64_t monotonic_ms,
                                          std::string error_digest) {
  ToolCallRecord *selected = mutable_call(call_id);
  if (selected == nullptr || !legal_transition(selected->status, status) ||
      monotonic_ms < selected->started_ms) {
    return false;
  }
  selected->status = status;
  selected->finished_ms = monotonic_ms;
  selected->error_digest = redactor_.redact_text(text::sanitize(error_digest));
  changed();
  return true;
}

std::int64_t
AgentToolInspectorModel::duration_ms(const ToolCallRecord &selected,
                                     std::int64_t now_ms) const noexcept {
  const std::int64_t end =
      selected.finished_ms.value_or(std::max(selected.started_ms, now_ms));
  return std::max<std::int64_t>(0, end - selected.started_ms);
}

void AgentToolInspectorModel::clear() {
  calls_.clear();
  retained_bytes_ = 0;
  changed();
}

void AgentToolInspectorModel::set_stream_counters(std::uint64_t dropped,
                                                  std::uint64_t malformed,
                                                  std::uint64_t gaps,
                                                  std::uint64_t missing,
                                                  std::uint64_t late_dropped) {
  if (stream_dropped_ == dropped && stream_malformed_ == malformed &&
      sequence_gaps_ == gaps && missing_sequences_ == missing &&
      late_dropped_ == late_dropped)
    return;
  stream_dropped_ = dropped;
  stream_malformed_ = malformed;
  sequence_gaps_ = gaps;
  missing_sequences_ = missing;
  late_dropped_ = late_dropped;
  changed();
}

std::uint64_t AgentToolInspectorModel::add_observer(Observer observer) {
  const std::uint64_t id = next_observer_id_++;
  observers_.emplace_back(id, std::move(observer));
  return id;
}

bool AgentToolInspectorModel::remove_observer(std::uint64_t id) {
  const auto found =
      std::find_if(observers_.begin(), observers_.end(),
                   [id](const auto &entry) { return entry.first == id; });
  if (found == observers_.end())
    return false;
  observers_.erase(found);
  return true;
}

nlohmann::json AgentToolInspectorModel::inspect() const {
  nlohmann::json rows = nlohmann::json::array();
  for (const auto &selected : calls_) {
    rows.push_back({
        {"call_id", selected.call_id},
        {"tool_name", selected.tool_name},
        {"command_address", selected.command_address},
        {"arguments", selected.arguments},
        {"arguments_redacted", selected.arguments_redacted},
        {"arguments_truncated", selected.arguments_truncated},
        {"status", to_string(selected.status)},
        {"started_ms", selected.started_ms},
        {"finished_ms", selected.finished_ms
                            ? nlohmann::json(*selected.finished_ms)
                            : nlohmann::json(nullptr)},
        {"stdout", selected.stdout_text},
        {"stderr", selected.stderr_text},
        {"result",
         selected.result_present ? selected.result : nlohmann::json(nullptr)},
        {"result_present", selected.result_present},
        {"stdout_truncated", selected.stdout_truncated},
        {"stderr_truncated", selected.stderr_truncated},
        {"result_truncated", selected.result_truncated},
        {"error_digest", selected.error_digest},
        {"trace_id", selected.trace_id},
    });
  }
  return {{"revision", revision_},
          {"retained_bytes", retained_bytes_},
          {"dropped_calls", dropped_calls_},
          {"dropped_bytes", dropped_bytes_},
          {"stream_dropped", stream_dropped_},
          {"stream_malformed", stream_malformed_},
          {"sequence_gaps", sequence_gaps_},
          {"missing_sequences", missing_sequences_},
          {"late_dropped", late_dropped_},
          {"calls", std::move(rows)}};
}

AgentToolInspectorStream::AgentToolInspectorStream(
    AgentToolInspectorModel &model, std::size_t capacity,
    data::StreamSequencer::Config sequencer)
    : model_(model),
      adapter_(data::RecordBuffer(capacity, data::EvictionPolicy::DropOldest),
               "sequence", sequencer) {}

void AgentToolInspectorStream::feed_event(nlohmann::json event) {
  adapter_.feed_event(std::move(event));
  publish_counters();
}

void AgentToolInspectorStream::process(const nlohmann::json &event) {
  if (data::is_gap_marker(event))
    return;
  if (!event.is_object() || !event.contains("kind") ||
      !event.at("kind").is_string() || !event.contains("call_id") ||
      !event.at("call_id").is_string())
    return;
  const std::string kind = event.at("kind").get<std::string>();
  const std::string call_id = event.at("call_id").get<std::string>();
  if (kind == "started") {
    if (!event.contains("tool_name") || !event.at("tool_name").is_string() ||
        !event.contains("command_address") ||
        !event.at("command_address").is_string() ||
        !event.contains("trace_id") || !event.at("trace_id").is_string() ||
        !event.contains("monotonic_ms") ||
        !event.at("monotonic_ms").is_number_integer())
      return;
    model_.begin_call(call_id, event.at("tool_name").get<std::string>(),
                      event.at("command_address").get<std::string>(),
                      event.value("arguments", nlohmann::json::object()),
                      event.at("trace_id").get<std::string>(),
                      event.at("monotonic_ms").get<std::int64_t>());
  } else if (kind == "stdout" &&
             event.value("text", nlohmann::json()).is_string()) {
    model_.append_stdout(call_id, event.at("text").get<std::string>());
  } else if (kind == "stderr" &&
             event.value("text", nlohmann::json()).is_string()) {
    model_.append_stderr(call_id, event.at("text").get<std::string>());
  } else if (kind == "result" && event.contains("result")) {
    model_.set_result(call_id, event.at("result"));
  } else if ((kind == "succeeded" || kind == "failed" || kind == "cancelled") &&
             event.value("monotonic_ms", nlohmann::json())
                 .is_number_integer()) {
    const ToolCallStatus status =
        kind == "succeeded" ? ToolCallStatus::Succeeded
        : kind == "failed"  ? ToolCallStatus::Failed
                            : ToolCallStatus::Cancelled;
    model_.finish_call(call_id, status,
                       event.at("monotonic_ms").get<std::int64_t>(),
                       event.value("error_digest", ""));
  }
}

std::size_t AgentToolInspectorStream::drain(std::size_t maximum) {
  std::size_t count = 0;
  while (count < maximum && !adapter_.buffer().empty()) {
    nlohmann::json selected = adapter_.buffer().front().record;
    adapter_.buffer().consume_oldest(1);
    process(selected);
    ++count;
  }
  publish_counters();
  return count;
}

void AgentToolInspectorStream::finish() {
  adapter_.finish();
  while (drain() != 0) {
  }
}

void AgentToolInspectorStream::publish_counters() {
  model_.set_stream_counters(adapter_.buffer().dropped(), adapter_.malformed(),
                             adapter_.sequencer().gaps(),
                             adapter_.sequencer().missing(),
                             adapter_.sequencer().late_dropped());
}

WidgetConfig AgentToolInspector::inspector_config(WidgetConfig config) {
  if (config.type_name.empty() || config.type_name == "Widget")
    config.type_name = "AgentToolInspector";
  if (config.style_role.empty())
    config.style_role = "agent-tool-inspector";
  config.focusable = true;
  return config;
}

AgentToolInspector::AgentToolInspector(WidgetConfig config,
                                       AgentToolInspectorConfig model_config)
    : AgentToolInspector(
          std::move(config),
          std::make_shared<AgentToolInspectorModel>(model_config)) {}

AgentToolInspector::AgentToolInspector(
    WidgetConfig config, std::shared_ptr<AgentToolInspectorModel> owned_model)
    : AgentToolInspector(std::move(config), owned_model, *owned_model) {}

AgentToolInspector::AgentToolInspector(WidgetConfig config,
                                       AgentToolInspectorModel &model)
    : AgentToolInspector(std::move(config), nullptr, model) {}

AgentToolInspector::AgentToolInspector(
    WidgetConfig config, std::shared_ptr<AgentToolInspectorModel> owned_model,
    AgentToolInspectorModel &model)
    : DataWidget(inspector_config(std::move(config))),
      owned_model_(std::move(owned_model)), model_(model),
      table_model_(std::make_shared<data::TableModel>(
          std::string(id()) + ".table", "call_id", inspector_columns(),
          model.config().capacity, data::EvictionPolicy::DropOldest)),
      detail_buffer_(std::make_shared<TextBuffer>(
          TextBuffer::Config{10000, model.config().detail_bytes})) {
  auto table = std::make_unique<Table>(
      child_config(std::string(id()) + ".calls", "Table",
                   "agent-tool-inspector-table"),
      *table_model_);
  table_ = table.get();
  table_->set_selection_mode(TableSelectionMode::Row);
  add_child(std::move(table));
  auto detail = std::make_unique<TextView>(
      child_config(std::string(id()) + ".detail", "TextView",
                   "agent-tool-inspector-detail"),
      detail_buffer_);
  detail_ = detail.get();
  detail_->set_visibility(Visibility::HIDDEN);
  add_child(std::move(detail));
  model_observer_ = model_.add_observer([this] { rebuild_projection(); });
  rebuild_projection();
}

AgentToolInspector::~AgentToolInspector() {
  *alive_ = 1;
  detach_services();
  model_.remove_observer(model_observer_);
  // Children subscribe to the owned model; destroy them before the
  // members (owned_model_) die — see AgentGraph's destructor note.
  destroy_children();
}

bool AgentToolInspector::move_cursor(std::int64_t delta) {
  const bool moved = table_->move_cursor(0, delta);
  if (moved)
    rebuild_detail();
  return moved;
}

const ToolCallRecord *AgentToolInspector::selected_call() const noexcept {
  if (!table_->cursor_key() || !table_->cursor_key()->is_string())
    return nullptr;
  return model_.call(table_->cursor_key()->get<std::string>());
}

void AgentToolInspector::set_detail_open(bool open) {
  if (detail_open_ == open)
    return;
  detail_open_ = open;
  detail_->set_visibility(open ? Visibility::VISIBLE : Visibility::HIDDEN);
  rebuild_detail();
  mark_invalidated(InvalidationClass::Measure);
}

void AgentToolInspector::rebuild_projection() {
  const std::int64_t now = scheduler_ != nullptr ? scheduler_->now_ms() : 0;
  nlohmann::json rows = nlohmann::json::array();
  for (const auto &selected : model_.calls()) {
    const bool stdout_redacted =
        selected.stdout_text.find(kRedactionMask) != std::string::npos;
    const bool stderr_redacted =
        selected.stderr_text.find(kRedactionMask) != std::string::npos;
    rows.push_back({
        {"call_id", selected.call_id},
        {"tool", selected.tool_name},
        {"command", selected.command_address},
        {"status", to_string(selected.status)},
        {"duration", std::to_string(model_.duration_ms(selected, now)) + " ms"},
        {"arguments", display_value(selected.arguments, true,
                                    model_.config().preview_bytes)},
        {"stdout", display_text(selected.stdout_text, stdout_redacted,
                                model_.config().preview_bytes)},
        {"stderr", display_text(selected.stderr_text, stderr_redacted,
                                model_.config().preview_bytes)},
        {"result", display_value(selected.result, selected.result_present,
                                 model_.config().preview_bytes)},
        {"error",
         selected.error_digest.empty() ? "(empty)" : selected.error_digest},
        {"trace", selected.trace_id},
    });
  }
  if (model_.stream_dropped() != 0 || model_.stream_malformed() != 0 ||
      model_.sequence_gaps() != 0 || model_.late_dropped() != 0) {
    rows.push_back({
        {"call_id", "stream-loss"},
        {"tool", "stream"},
        {"command", "(empty)"},
        {"status", "interrupted"},
        {"duration", "(empty)"},
        {"arguments", "(empty)"},
        {"stdout", "(empty)"},
        {"stderr", "(empty)"},
        {"result", "(empty)"},
        {"error",
         "dropped=" + std::to_string(model_.stream_dropped()) +
             " malformed=" + std::to_string(model_.stream_malformed()) +
             " gaps=" + std::to_string(model_.sequence_gaps()) +
             " late=" + std::to_string(model_.late_dropped())},
        {"trace", "(empty)"},
    });
  }
  table_model_->apply_merge(rows, data::MergePolicy::Replace);
  if (rows.empty()) {
    set_presentation_state(PresentationState::Empty,
                           PresentationStateMachine::Context{"No tool calls"});
  } else if (presentation_state() == PresentationState::Empty) {
    set_presentation_state(PresentationState::Normal);
  }
  rebuild_detail();
}

void AgentToolInspector::rebuild_detail() {
  if (!detail_open_)
    return;
  const ToolCallRecord *selected = selected_call();
  if (selected == nullptr) {
    detail_->set_text("No tool call selected");
    return;
  }
  const std::int64_t now =
      scheduler_ != nullptr ? scheduler_->now_ms() : selected->started_ms;
  std::ostringstream out;
  out << "Tool: " << selected->tool_name << '\n'
      << "Call: " << selected->call_id << '\n'
      << "Command: " << selected->command_address << '\n'
      << "Status: " << to_string(selected->status) << '\n'
      << "Duration: " << model_.duration_ms(*selected, now) << " ms\n"
      << "Trace: " << selected->trace_id << "\n\nArguments:\n"
      << display_value(selected->arguments, true, model_.config().detail_bytes)
      << "\n\nStdout:\n"
      << display_text(selected->stdout_text, false,
                      model_.config().detail_bytes)
      << "\n\nStderr:\n"
      << display_text(selected->stderr_text, false,
                      model_.config().detail_bytes)
      << "\n\nResult:\n"
      << display_value(selected->result, selected->result_present,
                       model_.config().detail_bytes)
      << "\n\nError:\n"
      << (selected->error_digest.empty() ? "(empty)" : selected->error_digest);
  detail_->set_text(out.str());
}

std::vector<std::string> AgentToolInspector::style_parts() const {
  return {"table",  "detail",    "running",  "succeeded",
          "failed", "cancelled", "redacted", "stream-loss"};
}

nlohmann::json AgentToolInspector::inspect() const {
  nlohmann::json out = DataWidget::inspect();
  out["model"] = model_.inspect();
  out["detail_open"] = detail_open_;
  out["selected_call"] = selected_call()
                             ? nlohmann::json(selected_call()->call_id)
                             : nlohmann::json(nullptr);
  out["actions_available"] = actions_ != nullptr;
  out["accessibility"] = {
      {"role", "table"}, {"label", "Tool calls"}, {"row_count", model_.size()}};
  return out;
}

Size AgentToolInspector::on_measure(layout::LayoutContext &, Size available) {
  return available;
}

void AgentToolInspector::on_arrange(layout::LayoutContext &context,
                                    Rect content) {
  const std::int32_t detail_height = detail_open_ && content.size.height > 3
                                         ? std::max(1, content.size.height / 3)
                                         : 0;
  const std::int32_t table_height = content.size.height - detail_height;
  table_->arrange(context,
                  Rect{content.origin, Size{content.size.width, table_height}});
  if (detail_open_) {
    detail_->arrange(
        context, Rect{Point{content.origin.x, content.origin.y + table_height},
                      Size{content.size.width, detail_height}});
  }
}

void AgentToolInspector::paint_children(Painter &painter) const {
  if (presentation_state() == PresentationState::Normal) {
    DataWidget::paint_children(painter);
  }
}

commands::CommandResult
AgentToolInspector::act(bool retry, const commands::CommandContext &context) {
  const ToolCallRecord *selected = selected_call();
  if (selected == nullptr || actions_ == nullptr) {
    return commands::CommandResult::failed(
        "agent-tool-inspector: selected call or host action service "
        "unavailable");
  }
  const bool enabled = retry ? actions_->can_retry(*selected, context)
                             : actions_->can_cancel(*selected, context);
  if (!enabled) {
    return commands::CommandResult::failed(
        "agent-tool-inspector: capability or approval unavailable");
  }
  return retry ? actions_->retry(*selected, context)
               : actions_->cancel(*selected, context);
}

void AgentToolInspector::register_commands() {
  if (commands_ == nullptr)
    return;
  const auto ensure = [this](std::string id, std::string title) {
    if (!commands_->is_registered(id))
      commands_->register_command(std::move(id), std::move(title));
  };
  ensure("tool.cancel", "Cancel selected tool call");
  ensure("tool.retry", "Retry selected tool call");
  ensure("tool.cursor.up", "Select previous tool call");
  ensure("tool.cursor.down", "Select next tool call");
  ensure("tool.detail.toggle", "Toggle tool-call detail");
  const std::weak_ptr<int> guard = alive_;
  const auto add = [this, guard](std::string id,
                                 commands::CommandHandler handler,
                                 commands::EnabledPredicate enabled = nullptr) {
    command_handlers_.push_back(commands_->add_handler(
        std::move(id), commands::HandlerTier::WidgetLocal,
        std::string(this->id()),
        [guard,
         enabled = std::move(enabled)](const commands::CommandContext &ctx) {
          return !guard.expired() && (!enabled || enabled(ctx));
        },
        [guard,
         handler = std::move(handler)](const commands::CommandContext &ctx) {
          return guard.expired() ? commands::CommandResult::failed(
                                       "tool inspector destroyed")
                                 : handler(ctx);
        }));
  };
  add(
      "tool.cancel", [this](const auto &ctx) { return act(false, ctx); },
      [this](const auto &ctx) {
        const auto *selected = selected_call();
        return selected && selected->status == ToolCallStatus::Running &&
               actions_ && actions_->can_cancel(*selected, ctx);
      });
  add(
      "tool.retry", [this](const auto &ctx) { return act(true, ctx); },
      [this](const auto &ctx) {
        const auto *selected = selected_call();
        return selected && selected->status != ToolCallStatus::Running &&
               actions_ && actions_->can_retry(*selected, ctx);
      });
  add("tool.cursor.up", [this](const auto &) {
    return move_cursor(-1)
               ? commands::CommandResult::completed()
               : commands::CommandResult::failed("no previous tool call");
  });
  add("tool.cursor.down", [this](const auto &) {
    return move_cursor(1)
               ? commands::CommandResult::completed()
               : commands::CommandResult::failed("no next tool call");
  });
  add("tool.detail.toggle", [this](const auto &) {
    set_detail_open(!detail_open_);
    return commands::CommandResult::completed({{"open", detail_open_}});
  });
}

void AgentToolInspector::on_mount() {
  if (tree() == nullptr)
    return;
  scheduler_ = tree()->scheduler();
  commands_ = tree()->command_registry();
  actions_ = tree()->tool_action_service();
  register_commands();
  if (scheduler_ != nullptr) {
    const std::weak_ptr<int> guard = alive_;
    duration_timer_ = scheduler_->call_every(250, [this, guard] {
      if (!guard.expired() &&
          std::any_of(model_.calls().begin(), model_.calls().end(),
                      [](const auto &call) {
                        return call.status == ToolCallStatus::Running;
                      })) {
        rebuild_projection();
      }
    }, widget_scope());
  }
  rebuild_projection();
}

void AgentToolInspector::detach_services() {
  if (duration_timer_ && scheduler_ != nullptr)
    scheduler_->cancel(*duration_timer_);
  duration_timer_.reset();
  if (commands_ != nullptr) {
    for (std::uint64_t id : command_handlers_)
      commands_->remove_handler(id);
  }
  command_handlers_.clear();
  commands_ = nullptr;
  scheduler_ = nullptr;
  actions_ = nullptr;
}

void AgentToolInspector::on_unmount() { detach_services(); }

} // namespace avui::widgets
