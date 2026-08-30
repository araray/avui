// Agent tool-call inspector (`agent-tool-inspector`) — file 09 §10.3.2,
// AVUI-AGT-013/021. Tool lifecycle input rides the generic bounded event
// adapter; raw arguments and output never cross the model recording boundary.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/data/redaction.hpp>
#include <avui/data/streaming.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {

inline constexpr std::size_t kDefaultToolCallCapacity = 1000;
inline constexpr std::size_t kDefaultToolPreviewBytes = 4096;
inline constexpr std::size_t kDefaultToolDetailBytes = 256 * 1024;
inline constexpr std::size_t kDefaultToolTotalBytes = 16 * 1024 * 1024;

enum class ToolCallStatus : std::uint8_t {
  Running,
  Succeeded,
  Failed,
  Cancelled,
};
const char *to_string(ToolCallStatus status) noexcept;
std::optional<ToolCallStatus>
tool_call_status_from_string(std::string_view value) noexcept;

struct AgentToolInspectorConfig {
  std::size_t capacity = kDefaultToolCallCapacity;
  std::size_t preview_bytes = kDefaultToolPreviewBytes;
  std::size_t detail_bytes = kDefaultToolDetailBytes;
  std::size_t max_total_bytes = kDefaultToolTotalBytes;
};

struct ToolCallRecord {
  std::string call_id;
  std::string tool_name;
  std::string command_address;
  nlohmann::json arguments = nlohmann::json::object();
  bool arguments_redacted = false;
  bool arguments_truncated = false;
  ToolCallStatus status = ToolCallStatus::Running;
  std::int64_t started_ms = 0;
  std::optional<std::int64_t> finished_ms;
  std::string stdout_text;
  std::string stderr_text;
  nlohmann::json result = nullptr;
  bool result_present = false;
  bool stdout_truncated = false;
  bool stderr_truncated = false;
  bool result_truncated = false;
  std::uint64_t stdout_dropped_bytes = 0;
  std::uint64_t stderr_dropped_bytes = 0;
  std::string error_digest;
  std::string trace_id;
};

class AgentToolInspectorModel {
public:
  using Observer = std::function<void()>;

  explicit AgentToolInspectorModel(AgentToolInspectorConfig config = {},
                                   data::RedactionPolicy redaction = {});

  const AgentToolInspectorConfig &config() const noexcept { return config_; }
  const std::deque<ToolCallRecord> &calls() const noexcept { return calls_; }
  const ToolCallRecord *call(std::string_view call_id) const noexcept;
  std::size_t size() const noexcept { return calls_.size(); }
  std::uint64_t revision() const noexcept { return revision_; }
  std::uint64_t dropped_calls() const noexcept { return dropped_calls_; }
  std::uint64_t dropped_bytes() const noexcept { return dropped_bytes_; }
  std::size_t retained_bytes() const noexcept { return retained_bytes_; }

  bool begin_call(std::string call_id, std::string tool_name,
                  std::string command_address, nlohmann::json arguments,
                  std::string trace_id, std::int64_t monotonic_ms);
  bool append_stdout(std::string_view call_id, std::string_view text);
  bool append_stderr(std::string_view call_id, std::string_view text);
  bool set_result(std::string_view call_id, nlohmann::json result);
  bool finish_call(std::string_view call_id, ToolCallStatus status,
                   std::int64_t monotonic_ms, std::string error_digest = {});
  std::int64_t duration_ms(const ToolCallRecord &call,
                           std::int64_t now_ms) const noexcept;
  void clear();

  void set_stream_counters(std::uint64_t dropped, std::uint64_t malformed,
                           std::uint64_t gaps, std::uint64_t missing,
                           std::uint64_t late_dropped);
  std::uint64_t stream_dropped() const noexcept { return stream_dropped_; }
  std::uint64_t stream_malformed() const noexcept { return stream_malformed_; }
  std::uint64_t sequence_gaps() const noexcept { return sequence_gaps_; }
  std::uint64_t missing_sequences() const noexcept {
    return missing_sequences_;
  }
  std::uint64_t late_dropped() const noexcept { return late_dropped_; }

  std::uint64_t add_observer(Observer observer);
  bool remove_observer(std::uint64_t id);
  nlohmann::json inspect() const;

private:
  ToolCallRecord *mutable_call(std::string_view call_id) noexcept;
  static bool legal_transition(ToolCallStatus from, ToolCallStatus to) noexcept;
  std::string bounded_text(std::string safe, bool &truncated,
                           std::uint64_t &dropped) const;
  nlohmann::json bounded_json(nlohmann::json value, bool &truncated) const;
  std::size_t record_bytes(const ToolCallRecord &call) const;
  void enforce_retention();
  void changed();

  AgentToolInspectorConfig config_;
  data::Redactor redactor_;
  std::deque<ToolCallRecord> calls_;
  std::size_t retained_bytes_ = 0;
  std::uint64_t revision_ = 0;
  std::uint64_t dropped_calls_ = 0;
  std::uint64_t dropped_bytes_ = 0;
  std::uint64_t stream_dropped_ = 0;
  std::uint64_t stream_malformed_ = 0;
  std::uint64_t sequence_gaps_ = 0;
  std::uint64_t missing_sequences_ = 0;
  std::uint64_t late_dropped_ = 0;
  std::uint64_t next_observer_id_ = 1;
  std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

// Host-owned seam. Implementations perform the real scope cancellation and
// retry routing, including capability/approval checks. The widget never owns
// or approximates that policy.
class ToolActionService {
public:
  virtual ~ToolActionService() = default;
  virtual bool can_cancel(const ToolCallRecord &call,
                          const commands::CommandContext &context) const = 0;
  virtual bool can_retry(const ToolCallRecord &call,
                         const commands::CommandContext &context) const = 0;
  virtual commands::CommandResult
  cancel(const ToolCallRecord &call,
         const commands::CommandContext &context) = 0;
  virtual commands::CommandResult
  retry(const ToolCallRecord &call,
        const commands::CommandContext &context) = 0;
};

class AgentToolInspectorStream {
public:
  explicit AgentToolInspectorStream(
      AgentToolInspectorModel &model, std::size_t capacity = 10000,
      data::StreamSequencer::Config sequencer = {});
  void feed_event(nlohmann::json event);
  std::size_t drain(std::size_t max_records = 1000);
  void finish();
  const data::EventStreamAdapter &adapter() const noexcept { return adapter_; }

private:
  void process(const nlohmann::json &event);
  void publish_counters();
  AgentToolInspectorModel &model_;
  data::EventStreamAdapter adapter_;
};

class AgentToolInspector final : public DataWidget {
public:
  explicit AgentToolInspector(WidgetConfig config,
                              AgentToolInspectorConfig model_config = {});
  AgentToolInspector(WidgetConfig config, AgentToolInspectorModel &model);
  ~AgentToolInspector() override;

  AgentToolInspectorModel &model() noexcept { return model_; }
  const AgentToolInspectorModel &model() const noexcept { return model_; }
  bool move_cursor(std::int64_t delta);
  bool detail_open() const noexcept { return detail_open_; }
  void set_detail_open(bool open);
  const ToolCallRecord *selected_call() const noexcept;

  std::vector<std::string> style_parts() const override;
  nlohmann::json inspect() const override;
  Size on_measure(layout::LayoutContext &context, Size available) override;
  void on_arrange(layout::LayoutContext &context, Rect content) override;
  void on_mount() override;
  void on_unmount() override;

protected:
  void paint_content(Painter &) const override {}
  void paint_children(Painter &painter) const override;

private:
  AgentToolInspector(WidgetConfig config,
                     std::shared_ptr<AgentToolInspectorModel> owned_model);
  AgentToolInspector(WidgetConfig config,
                     std::shared_ptr<AgentToolInspectorModel> owned_model,
                     AgentToolInspectorModel &model);
  static WidgetConfig inspector_config(WidgetConfig config);
  void rebuild_projection();
  void rebuild_detail();
  void register_commands();
  void detach_services();
  commands::CommandResult act(bool retry,
                              const commands::CommandContext &context);

  std::shared_ptr<AgentToolInspectorModel> owned_model_;
  AgentToolInspectorModel &model_;
  std::shared_ptr<data::TableModel> table_model_;
  std::shared_ptr<TextBuffer> detail_buffer_;
  Table *table_ = nullptr;
  TextView *detail_ = nullptr;
  std::uint64_t model_observer_ = 0;
  bool detail_open_ = false;
  Scheduler *scheduler_ = nullptr;
  std::optional<Scheduler::TimerId> duration_timer_;
  commands::CommandRegistry *commands_ = nullptr;
  ToolActionService *actions_ = nullptr;
  std::vector<std::uint64_t> command_handlers_;
  std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
