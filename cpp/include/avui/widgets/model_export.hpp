// Shared widget-local model.export bridge — AVUI-WID-021, AVUI-SER-014…018/028.
#pragma once

#include <cstddef>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/persistence/export.hpp>

namespace avui {
class Queue;
class Scheduler;
class Scope;
namespace control {
class AuditLog;
}
} // namespace avui

namespace avui::widgets {

// Every widget exposing the global model.export command uses this exact
// closed schema, so mount order cannot change the command contract.
std::vector<commands::ArgField> model_export_command_schema();

class WidgetExportController final {
public:
  using DatasetFactory =
      std::function<persistence::ExportDataset(persistence::ExportScope)>;

  WidgetExportController();
  ~WidgetExportController();

  WidgetExportController(const WidgetExportController &) = delete;
  WidgetExportController &operator=(const WidgetExportController &) = delete;

  void attach(Queue &queue, commands::CommandRegistry &commands,
              persistence::ExportService &exports, control::AuditLog &audit,
              Scheduler *scheduler, Scope *scope, std::string owner_kind);
  commands::CommandResult start(const commands::CommandContext &context,
                                std::string target,
                                DatasetFactory dataset_factory);
  void detach(std::string reason) noexcept;

  bool available() const noexcept;
  std::size_t active_count() const noexcept;

private:
  struct State;
  static void finish_ready(const std::shared_ptr<State> &state,
                           const std::string &correlation_id);
  std::shared_ptr<State> state_;
};

} // namespace avui::widgets
