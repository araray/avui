#include <avui/widgets/model_export.hpp>

#include <atomic>
#include <filesystem>
#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <utility>

#include <avui/control/audit.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::widgets {
namespace {

std::atomic<std::uint64_t> next_service_correlation{0};
constexpr std::int64_t kCompletionRecoveryMs = 50;

std::string service_correlation() {
  return "local-export-" +
         std::to_string(next_service_correlation.fetch_add(1) + 1);
}

std::string safe_diagnostic(std::string value) {
  for (char &character : value) {
    if (character == '\0' || character == '\r' || character == '\n') {
      character = ' ';
    }
  }
  if (value.empty()) {
    value = "export failed";
  }
  if (value.size() > 1024) {
    value.resize(1024);
  }
  return value;
}

nlohmann::json audit_payload(const persistence::ExportRequest &request,
                             const persistence::ExportOperationResult &result) {
  nlohmann::json payload = {
      {"destination", request.destination.string()},
      {"format", persistence::to_string(request.format)},
      {"scope", persistence::to_string(request.scope)},
      {"rowCount", result.result ? result.result->row_count : 0},
  };
  if (result.result) {
    payload["result"] = result.result->to_json();
  } else {
    payload["error"] = result.status;
  }
  return payload;
}

void append_audit(control::AuditLog *audit, std::string_view trace_id,
                  std::string_view target,
                  const persistence::ExportRequest &request,
                  const persistence::ExportOperationResult &result) noexcept {
  if (audit == nullptr) {
    return;
  }
  try {
    control::AuditEntry entry;
    entry.session_id = "internal";
    entry.adapter = "host";
    entry.client_identity = control::internal_audit_identity();
    entry.trace_id = std::string(trace_id);
    entry.event = "data.export";
    entry.operation = "model.export";
    entry.target = std::string(target);
    entry.status = result.status == "completed" ? "succeeded" : "failed";
    entry.payload = audit_payload(request, result);
    (void)audit->append(std::move(entry));
  } catch (...) {
    // Export completion and command cleanup must remain terminal even if an
    // externally supplied audit sink has already been closed.
  }
}

commands::CommandResult
command_result(const persistence::ExportOperationResult &terminal) {
  if (terminal.status == "completed" && terminal.result) {
    return commands::CommandResult::completed(terminal.result->to_json());
  }
  return commands::CommandResult::failed(
      safe_diagnostic(terminal.diagnostic.value_or("export failed")));
}

} // namespace

struct WidgetExportController::State {
  struct Active {
    std::string command_correlation;
    std::string target;
    persistence::ExportRequest request;
    std::optional<persistence::ExportOperationResult> terminal;
    Scheduler::TimerId recovery_timer = 0;
  };

  mutable std::mutex mutex;
  Queue *queue = nullptr;
  commands::CommandRegistry *commands = nullptr;
  persistence::ExportService *exports = nullptr;
  control::AuditLog *audit = nullptr;
  Scheduler *scheduler = nullptr;
  Scope *scope = nullptr;
  std::string owner_kind;
  std::map<std::string, Active> active;
  bool attached = false;
};

std::vector<commands::ArgField> model_export_command_schema() {
  return {{"format", commands::ArgKind::String, true},
          {"destination", commands::ArgKind::String, true},
          {"scope", commands::ArgKind::String, true},
          {"force", commands::ArgKind::Boolean, false}};
}

WidgetExportController::WidgetExportController()
    : state_(std::make_shared<State>()) {}

WidgetExportController::~WidgetExportController() {
  detach("widget export controller was destroyed");
}

void WidgetExportController::attach(Queue &queue,
                                    commands::CommandRegistry &commands,
                                    persistence::ExportService &exports,
                                    control::AuditLog &audit,
                                    Scheduler *scheduler, Scope *scope,
                                    std::string owner_kind) {
  if (owner_kind.empty()) {
    throw std::invalid_argument("widget export owner kind cannot be empty");
  }
  if (scheduler != nullptr && scope == nullptr) {
    throw std::invalid_argument(
        "widget export scheduler requires an owning scope");
  }
  std::lock_guard<std::mutex> lock(state_->mutex);
  if (state_->attached || !state_->active.empty()) {
    throw std::logic_error("widget export controller is already attached");
  }
  state_->queue = &queue;
  state_->commands = &commands;
  state_->exports = &exports;
  state_->audit = &audit;
  state_->scheduler = scheduler;
  state_->scope = scope;
  state_->owner_kind = std::move(owner_kind);
  state_->attached = true;
}

commands::CommandResult
WidgetExportController::start(const commands::CommandContext &context,
                              std::string target,
                              DatasetFactory dataset_factory) {
  Queue *queue = nullptr;
  commands::CommandRegistry *commands = nullptr;
  persistence::ExportService *exports = nullptr;
  control::AuditLog *audit = nullptr;
  Scheduler *scheduler = nullptr;
  Scope *scope = nullptr;
  {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (!state_->attached || state_->queue == nullptr ||
        state_->commands == nullptr || state_->exports == nullptr ||
        state_->audit == nullptr) {
      return commands::CommandResult::failed(
          "model.export: export services are unavailable");
    }
    queue = state_->queue;
    commands = state_->commands;
    exports = state_->exports;
    audit = state_->audit;
    scheduler = state_->scheduler;
    scope = state_->scope;
  }
  (void)queue;
  (void)commands;
  if (!dataset_factory) {
    return commands::CommandResult::failed(
        "model.export: dataset factory is unavailable");
  }

  persistence::ExportRequest request;
  try {
    persistence::ExportFormat format;
    persistence::ExportScope scope;
    const std::string format_name =
        context.args.at("format").get<std::string>();
    const std::string scope_name = context.args.at("scope").get<std::string>();
    if (!persistence::export_format_from_string(format_name, format)) {
      throw std::invalid_argument("format is not supported");
    }
    if (!persistence::export_scope_from_string(scope_name, scope)) {
      throw std::invalid_argument(
          "scope must be export-what-I-see or export-all");
    }
    request.format = format;
    request.destination = std::filesystem::path(
        context.args.at("destination").get<std::string>());
    request.scope = scope;
    request.force = context.args.value("force", false);
    request.validate();
  } catch (const std::exception &error) {
    return commands::CommandResult::failed("model.export: " +
                                           safe_diagnostic(error.what()));
  }

  const std::string service_id = service_correlation();
  {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (!state_->attached) {
      return commands::CommandResult::failed(
          "model.export: export services are unavailable");
    }
    state_->active.emplace(service_id, State::Active{context.trace_id, target,
                                                     request, std::nullopt, 0});
  }

  if (scheduler != nullptr) {
    try {
      const std::weak_ptr<State> weak_state = state_;
      const Scheduler::TimerId timer = scheduler->call_every(
          kCompletionRecoveryMs,
          [weak_state, service_id] {
            if (const std::shared_ptr<State> state = weak_state.lock()) {
              finish_ready(state, service_id);
            }
          },
          scope);
      std::lock_guard<std::mutex> lock(state_->mutex);
      const auto active = state_->active.find(service_id);
      if (!state_->attached || active == state_->active.end()) {
        (void)scheduler->cancel(timer);
        return commands::CommandResult::failed(
            "model.export: export services are unavailable");
      }
      active->second.recovery_timer = timer;
    } catch (const std::exception &error) {
      {
        std::lock_guard<std::mutex> lock(state_->mutex);
        state_->active.erase(service_id);
      }
      persistence::ExportOperationResult terminal{
          "failed", service_id, std::nullopt, safe_diagnostic(error.what())};
      terminal.validate();
      append_audit(audit, context.trace_id, target, request, terminal);
      return command_result(terminal);
    }
  }

  persistence::ExportStart started;
  try {
    persistence::ExportDataset dataset = dataset_factory(request.scope);
    dataset.validate();
    const std::weak_ptr<State> weak_state = state_;
    started = exports->start(
        request, std::move(dataset), service_id,
        [weak_state](persistence::ExportOperationResult terminal) mutable {
          const std::shared_ptr<State> state = weak_state.lock();
          if (!state) {
            return;
          }
          Queue *completion_queue = nullptr;
          const std::string correlation = terminal.correlation_id;
          {
            std::lock_guard<std::mutex> lock(state->mutex);
            const auto active = state->active.find(correlation);
            if (!state->attached || active == state->active.end()) {
              return;
            }
            active->second.terminal = std::move(terminal);
            completion_queue = state->queue;
          }
          if (completion_queue == nullptr) {
            return;
          }
          Message message;
          message.lane = Lane::Provider;
          message.coalesce_key = "widget-export-complete:" + correlation;
          message.replace_on_coalesce = true;
          message.fn = [state, correlation] {
            finish_ready(state, correlation);
          };
          if (completion_queue->post(std::move(message)) ==
              PostResult::Rejected) {
            Message recovery;
            recovery.lane = Lane::Internal;
            recovery.fn = [state, correlation] {
              finish_ready(state, correlation);
            };
            (void)completion_queue->post(std::move(recovery));
          }
        });
  } catch (const std::exception &error) {
    Scheduler::TimerId recovery_timer = 0;
    {
      std::lock_guard<std::mutex> lock(state_->mutex);
      const auto active = state_->active.find(service_id);
      if (active != state_->active.end()) {
        recovery_timer = active->second.recovery_timer;
        state_->active.erase(active);
      }
    }
    if (scheduler != nullptr && recovery_timer != 0) {
      (void)scheduler->cancel(recovery_timer);
    }
    persistence::ExportOperationResult terminal{
        "failed", service_id, std::nullopt, safe_diagnostic(error.what())};
    terminal.validate();
    append_audit(audit, context.trace_id, target, request, terminal);
    return command_result(terminal);
  }

  if (started.terminal) {
    Scheduler::TimerId recovery_timer = 0;
    {
      std::lock_guard<std::mutex> lock(state_->mutex);
      const auto active = state_->active.find(service_id);
      if (active != state_->active.end()) {
        recovery_timer = active->second.recovery_timer;
        state_->active.erase(active);
      }
    }
    if (scheduler != nullptr && recovery_timer != 0) {
      (void)scheduler->cancel(recovery_timer);
    }
    append_audit(audit, context.trace_id, target, request, *started.terminal);
    return command_result(*started.terminal);
  }
  return commands::CommandResult::pending();
}

void WidgetExportController::finish_ready(const std::shared_ptr<State> &state,
                                          const std::string &correlation_id) {
  std::optional<State::Active> active;
  commands::CommandRegistry *commands = nullptr;
  control::AuditLog *audit = nullptr;
  Scheduler *scheduler = nullptr;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    const auto found = state->active.find(correlation_id);
    if (!state->attached || found == state->active.end() ||
        !found->second.terminal) {
      return;
    }
    active = std::move(found->second);
    state->active.erase(found);
    commands = state->commands;
    audit = state->audit;
    scheduler = state->scheduler;
  }
  if (scheduler != nullptr && active->recovery_timer != 0) {
    (void)scheduler->cancel(active->recovery_timer);
  }
  append_audit(audit, active->command_correlation, active->target,
               active->request, *active->terminal);
  if (commands != nullptr) {
    (void)commands->complete(active->command_correlation,
                             command_result(*active->terminal));
  }
}

void WidgetExportController::detach(std::string reason) noexcept {
  std::map<std::string, State::Active> active;
  commands::CommandRegistry *commands = nullptr;
  persistence::ExportService *exports = nullptr;
  control::AuditLog *audit = nullptr;
  Scheduler *scheduler = nullptr;
  {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (!state_->attached && state_->active.empty()) {
      return;
    }
    state_->attached = false;
    active = std::move(state_->active);
    state_->active.clear();
    commands = state_->commands;
    exports = state_->exports;
    audit = state_->audit;
    scheduler = state_->scheduler;
    state_->queue = nullptr;
    state_->commands = nullptr;
    state_->exports = nullptr;
    state_->audit = nullptr;
    state_->scheduler = nullptr;
    state_->scope = nullptr;
    state_->owner_kind.clear();
  }
  reason = safe_diagnostic(std::move(reason));
  for (const auto &[service_id, operation] : active) {
    if (scheduler != nullptr && operation.recovery_timer != 0) {
      (void)scheduler->cancel(operation.recovery_timer);
    }
    if (exports != nullptr) {
      (void)exports->cancel(service_id, reason);
    }
    persistence::ExportOperationResult terminal{"cancelled", service_id,
                                                std::nullopt, reason};
    try {
      terminal.validate();
      append_audit(audit, operation.command_correlation, operation.target,
                   operation.request, terminal);
      if (commands != nullptr) {
        (void)commands->complete(operation.command_correlation,
                                 commands::CommandResult::failed(reason));
      }
    } catch (...) {
    }
  }
}

bool WidgetExportController::available() const noexcept {
  std::lock_guard<std::mutex> lock(state_->mutex);
  return state_->attached && state_->queue != nullptr &&
         state_->commands != nullptr && state_->exports != nullptr &&
         state_->audit != nullptr;
}

std::size_t WidgetExportController::active_count() const noexcept {
  std::lock_guard<std::mutex> lock(state_->mutex);
  return state_->active.size();
}

} // namespace avui::widgets
