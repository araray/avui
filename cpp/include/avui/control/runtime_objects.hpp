// Live writer-owned control-object inspection and listing.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/snapshot_service.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/export.hpp>

namespace avui {
class Application;
class WidgetTree;
namespace commands {
class CommandRegistry;
}
namespace data {
class BindingEngine;
class ModelRegistry;
class ProviderManager;
} // namespace data
namespace tags {
class SelectionManager;
class TagIndex;
} // namespace tags
} // namespace avui

namespace avui::control {

class ApprovalRegistry;
class SessionRegistry;

class ControlObjectResolverError : public Error {
public:
  explicit ControlObjectResolverError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

struct InspectionReport {
  std::string object_class;
  std::string identifier;
  std::string summary;
  std::vector<std::string> child_addresses;

  void validate() const;
  nlohmann::json to_json() const;
};

struct ObjectState {
  std::string object_class;
  std::string identifier;
  std::string address;
  nlohmann::json state = nlohmann::json::object();

  void validate() const;
  nlohmann::json to_json() const;
};

struct WatchSnapshot {
  std::string object_class;
  std::string identifier;
  std::string address;
  nlohmann::json state = nlohmann::json::object();

  void validate() const;
  nlohmann::json to_json() const;
};

struct PropertySetResult {
  nlohmann::json applied_value;
  std::vector<std::string> validation_diagnostics;

  void validate() const;
  nlohmann::json to_json() const;
};

struct FocusSetResult {
  std::string focused_address;
  std::optional<std::string> prior_focus;

  void validate() const;
  nlohmann::json to_json() const;
};

struct ProviderResult {
  std::string run_id;
  std::string status;
  std::vector<std::string> diagnostics;

  void validate() const;
  nlohmann::json to_json() const;
};

struct BindingResult {
  std::uint64_t revision = 0;
  std::string outcome;

  void validate() const;
  nlohmann::json to_json() const;
};

struct ScrollResult {
  std::uint64_t row = 0;
  std::uint32_t column = 0;
  nlohmann::json anchor = nullptr;

  void validate() const;
  nlohmann::json to_json() const;
};

struct SelectionResult {
  nlohmann::json ranges = nlohmann::json::array();
  std::uint32_t member_count = 0;

  void validate() const;
  nlohmann::json to_json() const;
};

// Validate and isolate the closed file-10 InputProjection array. This pure
// helper is shared by pre-queue envelope admission and writer-side execution.
nlohmann::json validate_input_events(const nlohmann::json &events);

struct InputResult {
  std::uint32_t events_delivered = 0;
  std::string target;

  void validate() const;
  nlohmann::json to_json() const;
};

struct LifecycleResult {
  std::string action;
  std::string from_state;
  std::string to_state;

  void validate() const;
  nlohmann::json to_json() const;
};

struct CommandInvocationAdmission {
  std::string capability;
  std::string resource;
  nlohmann::json redacted_arguments = nlohmann::json::object();

  void validate() const;
};

struct CommandInvocationResult {
  std::string status;
  std::string correlation_id;
  nlohmann::json value = nullptr;
  std::optional<std::string> diagnostic;

  void validate() const;
  nlohmann::json to_json() const;
};

struct CommandInvocationStart {
  std::string correlation_id;
  std::optional<CommandInvocationResult> terminal;

  void validate() const;
};

struct RuntimeSnapshotRecord {
  std::string identifier;
  std::uint64_t created_ms = 0;
  std::size_t section_count = 0;
};

class ControlObjectResolver {
public:
  using CommandCompletion = std::function<void(CommandInvocationResult)>;
  using ExportCompletion =
      std::function<void(persistence::ExportOperationResult)>;
  using SnapshotCompletion = std::function<void(SnapshotOperationResult)>;

  virtual ~ControlObjectResolver() = default;

  // These methods are called only by the central runtime queue's writer.
  virtual std::optional<InspectionReport>
  inspect(std::string_view canonical_target) const = 0;
  virtual std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const = 0;
  virtual std::optional<ObjectState>
  get(std::string_view canonical_target) const = 0;
  virtual std::optional<WatchSnapshot>
  watch_snapshot(std::string_view canonical_target) const = 0;
  virtual std::optional<PropertySetResult>
  property_set(std::string_view canonical_target, std::string_view property,
               const nlohmann::json &value) = 0;
  virtual std::optional<FocusSetResult>
  focus_set(std::string_view canonical_target) = 0;
  virtual std::optional<ProviderResult>
  provider_refresh(std::string_view canonical_target,
                   std::string_view run_id) = 0;
  virtual std::optional<BindingResult>
  binding_update(std::string_view canonical_target) = 0;
  virtual std::optional<ScrollResult>
  scroll_to(std::string_view canonical_target, std::optional<std::uint64_t> row,
            std::uint32_t column, std::optional<nlohmann::json> anchor) = 0;
  virtual std::optional<SelectionResult>
  selection_apply(std::string_view canonical_target,
                  const nlohmann::json &ranges) = 0;
  virtual std::optional<InputResult>
  input_inject(std::string_view canonical_target, const nlohmann::json &events,
               std::string_view trace_id) = 0;
  // The only resolver read permitted before queue admission. Implementations
  // must serve it from an immutable or separately synchronized command-policy
  // snapshot and must not call UI-owned predicates, target resolvers, or
  // handlers.
  virtual std::optional<CommandInvocationAdmission>
  command_invocation_admission(std::string_view canonical_target,
                               const nlohmann::json &arguments) const = 0;
  virtual std::optional<CommandInvocationStart>
  command_invoke(std::string_view canonical_target,
                 const nlohmann::json &arguments, std::string_view trace_id,
                 const CommandInvocationAdmission &admission,
                 CommandCompletion completion) = 0;
  virtual bool command_cancel(std::string_view correlation_id,
                              std::string reason) = 0;
  virtual std::optional<persistence::ExportStart> model_export(
      std::string_view canonical_target, persistence::ExportRequest request,
      std::string_view correlation_id, ExportCompletion completion) = 0;
  virtual bool model_export_cancel(std::string_view correlation_id,
                                   std::string reason) = 0;
  virtual std::optional<SnapshotStart>
  snapshot_capture(std::string_view canonical_target,
                   std::string_view correlation_id,
                   SnapshotCompletion completion);
  virtual std::optional<SnapshotStart> snapshot_restore(
      std::string_view canonical_target, std::string_view snapshot_address,
      std::string_view correlation_id, SnapshotCompletion completion);
  virtual bool snapshot_cancel(std::string_view correlation_id,
                               std::string reason);
  virtual std::optional<LifecycleResult>
  lifecycle_control(std::string_view canonical_target, std::string_view action,
                    std::string reason, std::string_view trace_id);
};

struct RuntimeControlObjectSources {
  data::ProviderManager *providers = nullptr;
  data::ModelRegistry *models = nullptr;
  data::BindingEngine *bindings = nullptr;
  commands::CommandRegistry *commands = nullptr;
  tags::TagIndex *tags = nullptr;
  tags::SelectionManager *selections = nullptr;
  ApprovalRegistry *approvals = nullptr;
  SessionRegistry *sessions = nullptr;
  const std::vector<std::string> *diagnostics = nullptr;
  const std::vector<RuntimeSnapshotRecord> *snapshots = nullptr;
  persistence::ExportService *exports = nullptr;
  SnapshotControlService *snapshot_control = nullptr;
};

// Production resolver for the application, its registries, every registered
// View, and the selected View's live widget tree.
class RuntimeControlObjectResolver final : public ControlObjectResolver {
public:
  RuntimeControlObjectResolver(Application &application, WidgetTree &tree,
                               std::string selected_view_id,
                               RuntimeControlObjectSources sources = {});
  void select_view(std::string selected_view_id);

  std::optional<InspectionReport>
  inspect(std::string_view canonical_target) const override;
  std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const override;
  std::optional<ObjectState>
  get(std::string_view canonical_target) const override;
  std::optional<WatchSnapshot>
  watch_snapshot(std::string_view canonical_target) const override;
  std::optional<PropertySetResult>
  property_set(std::string_view canonical_target, std::string_view property,
               const nlohmann::json &value) override;
  std::optional<FocusSetResult>
  focus_set(std::string_view canonical_target) override;
  std::optional<ProviderResult>
  provider_refresh(std::string_view canonical_target,
                   std::string_view run_id) override;
  std::optional<BindingResult>
  binding_update(std::string_view canonical_target) override;
  std::optional<ScrollResult>
  scroll_to(std::string_view canonical_target, std::optional<std::uint64_t> row,
            std::uint32_t column,
            std::optional<nlohmann::json> anchor) override;
  std::optional<SelectionResult>
  selection_apply(std::string_view canonical_target,
                  const nlohmann::json &ranges) override;
  std::optional<InputResult> input_inject(std::string_view canonical_target,
                                          const nlohmann::json &events,
                                          std::string_view trace_id) override;
  std::optional<CommandInvocationAdmission>
  command_invocation_admission(std::string_view canonical_target,
                               const nlohmann::json &arguments) const override;
  std::optional<CommandInvocationStart>
  command_invoke(std::string_view canonical_target,
                 const nlohmann::json &arguments, std::string_view trace_id,
                 const CommandInvocationAdmission &admission,
                 CommandCompletion completion) override;
  bool command_cancel(std::string_view correlation_id,
                      std::string reason) override;
  std::optional<persistence::ExportStart> model_export(
      std::string_view canonical_target, persistence::ExportRequest request,
      std::string_view correlation_id, ExportCompletion completion) override;
  bool model_export_cancel(std::string_view correlation_id,
                           std::string reason) override;
  std::optional<SnapshotStart>
  snapshot_capture(std::string_view canonical_target,
                   std::string_view correlation_id,
                   SnapshotCompletion completion) override;
  std::optional<SnapshotStart> snapshot_restore(
      std::string_view canonical_target, std::string_view snapshot_address,
      std::string_view correlation_id, SnapshotCompletion completion) override;
  bool snapshot_cancel(std::string_view correlation_id,
                       std::string reason) override;
  std::optional<LifecycleResult>
  lifecycle_control(std::string_view canonical_target, std::string_view action,
                    std::string reason, std::string_view trace_id) override;

private:
  std::string view_address(std::string_view identifier) const;
  std::string overlay_address(std::string_view identifier) const;
  std::string object_address(std::string_view object_class,
                             std::string_view identifier) const;
  std::vector<std::string> application_children(bool bounded) const;
  std::vector<std::string> command_ids() const;
  std::vector<std::string> tag_children(std::string_view identifier,
                                        bool bounded) const;
  std::vector<std::string> selection_children(std::string_view identifier,
                                              bool bounded) const;

  Application *application_ = nullptr;
  WidgetTree *tree_ = nullptr;
  RuntimeControlObjectSources sources_;
  std::string selected_view_id_;
  std::string app_address_;
  std::string selected_view_address_;
  std::unique_ptr<persistence::ExportService> owned_exports_;
};

} // namespace avui::control
