// AVUI-PLG-023 regression: every tracked public C++ exception class is
// re-rooted on the structured error base avui::Error (spec 14 §15.1.2;
// hierarchy surface contract spec 13 §14.3.6). The compile-time section
// pins the inheritance closure; the runtime section pins each family's
// Table 15.1 code/category/scope/retry_safe/remediation mapping, which
// must stay stable for the user surface, the diagnostics sink, and the
// future C ABI translation (AVUI-ABI-007/008).
// AVUI-REL-017: dotted codes map to one Table 15.1 row in both runtimes.
//
// Deliberate carve-outs, not asserted here:
//  - avui::plugins::FatalCondition and std::bad_alloc are fatal markers
//    that cross boundaries unwrapped (AVUI-REL-006), never structured
//    errors.
//  - avui::testing::GoldenDiffError and the avui::testing::Harness*
//    errors live in the untracked harness headers under
//    cpp/include/avui/testing/ (parallel batch ownership) and are out of
//    scope for this regression.
#include <avui/ahp/transport.hpp>
#include <avui/ahp/version.hpp>
#include <avui/backend/backend.hpp>
#include <avui/commands/commands.hpp>
#include <avui/config/binding_runtime.hpp>
#include <avui/config/command_runtime.hpp>
#include <avui/config/model_runtime.hpp>
#include <avui/config/persistence_runtime.hpp>
#include <avui/config/provider_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/transform_runtime.hpp>
#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/capability_profile.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/inspector.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/control/recording.hpp>
#include <avui/control/reload_client.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/core/address.hpp>
#include <avui/core/error.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/models.hpp>
#include <avui/data/parsers.hpp>
#include <avui/data/provider.hpp>
#include <avui/data/sample.hpp>
#include <avui/data/transforms.hpp>
#include <avui/host/client.hpp>
#include <avui/host/process.hpp>
#include <avui/host/server.hpp>
#include <avui/i18n/catalog.hpp>
#include <avui/input/keys.hpp>
#include <avui/layout/units.hpp>
#include <avui/mcp/client.hpp>
#include <avui/mcp/projection.hpp>
#include <avui/mcp/protocol.hpp>
#include <avui/mcp/server.hpp>
#include <avui/mcp/transport.hpp>
#include <avui/observability/fields.hpp>
#include <avui/observability/session.hpp>
#include <avui/observability/time_travel.hpp>
#include <avui/persistence/audit_storage.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/persistence/migration.hpp>
#include <avui/persistence/recording.hpp>
#include <avui/persistence/restore.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/ipc.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/runtime/session.hpp>
#include <avui/runtime/transition.hpp>
#include <avui/runtime/view.hpp>
#include <avui/runtime/worker_process.hpp>
#include <avui/runtime/worker_supervisor.hpp>
#include <avui/tags/group_operations.hpp>
#include <avui/tags/selection.hpp>
#include <avui/tags/tag.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget.hpp>

#include <gtest/gtest.h>

#include <string>
#include <type_traits>
#include <utility>
#include <vector>

namespace {

// ---------------------------------------------------------------------------
// Compile-time inheritance closure (AVUI-PLG-023).
// ---------------------------------------------------------------------------

#define AVUI_STATIC_ASSERT_DERIVES(type)                                       \
    static_assert(std::is_base_of<avui::Error, type>::value,                     \
                  #type " must derive the structured error root")

// ahp
AVUI_STATIC_ASSERT_DERIVES(avui::ahp::AhpError);
AVUI_STATIC_ASSERT_DERIVES(avui::ahp::AhpTransportError);
AVUI_STATIC_ASSERT_DERIVES(avui::ahp::AhpWsError);
// backend
AVUI_STATIC_ASSERT_DERIVES(avui::backend::BackendError);
// commands
AVUI_STATIC_ASSERT_DERIVES(avui::commands::CommandError);
// config construction/persistence
AVUI_STATIC_ASSERT_DERIVES(avui::config::BindingConstructionError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::CommandConstructionError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::ModelConstructionError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::ProviderConstructionError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::RuntimeConstructionError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::RuntimeHostError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::RuntimePersistenceError);
AVUI_STATIC_ASSERT_DERIVES(avui::config::TransformConstructionError);
// control
AVUI_STATIC_ASSERT_DERIVES(avui::control::AdapterHostError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::ApprovalError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::AuditError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::CapabilityProfileError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::ConfigReloadTransportError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::ControlEnvelopeError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::ControlObjectResolverError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::InspectorError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::OperationCatalogError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::ProtocolRecordingError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::RememberedPolicyError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::SessionCleanupError);
AVUI_STATIC_ASSERT_DERIVES(avui::control::SessionError);
// root namespace
AVUI_STATIC_ASSERT_DERIVES(avui::AddressError);
AVUI_STATIC_ASSERT_DERIVES(avui::DuplicateIdError);
AVUI_STATIC_ASSERT_DERIVES(avui::EventError);
AVUI_STATIC_ASSERT_DERIVES(avui::IpcCodecError);
AVUI_STATIC_ASSERT_DERIVES(avui::IpcHandshakeError);
AVUI_STATIC_ASSERT_DERIVES(avui::LifecycleError);
AVUI_STATIC_ASSERT_DERIVES(avui::PaintError);
AVUI_STATIC_ASSERT_DERIVES(avui::PropertyError);
AVUI_STATIC_ASSERT_DERIVES(avui::RuntimeSessionError);
AVUI_STATIC_ASSERT_DERIVES(avui::ScopeCleanupError);
AVUI_STATIC_ASSERT_DERIVES(avui::TimerScopeCapacityError);
AVUI_STATIC_ASSERT_DERIVES(avui::TransitionCapacityError);
AVUI_STATIC_ASSERT_DERIVES(avui::ViewLifecycleError);
AVUI_STATIC_ASSERT_DERIVES(avui::ViewModeError);
AVUI_STATIC_ASSERT_DERIVES(avui::ViewRegistryError);
AVUI_STATIC_ASSERT_DERIVES(avui::ViewWorkerProcessError);
AVUI_STATIC_ASSERT_DERIVES(avui::ViewWorkerSupervisorError);
AVUI_STATIC_ASSERT_DERIVES(avui::WidgetError);
// data
AVUI_STATIC_ASSERT_DERIVES(avui::data::BindingError);
AVUI_STATIC_ASSERT_DERIVES(avui::data::ModelError);
AVUI_STATIC_ASSERT_DERIVES(avui::data::ParserError);
AVUI_STATIC_ASSERT_DERIVES(avui::data::ProviderError);
AVUI_STATIC_ASSERT_DERIVES(avui::data::SampleError);
AVUI_STATIC_ASSERT_DERIVES(avui::data::TransformError);
// host
AVUI_STATIC_ASSERT_DERIVES(avui::host::HostClientError);
AVUI_STATIC_ASSERT_DERIVES(avui::host::HostProcessError);
AVUI_STATIC_ASSERT_DERIVES(avui::host::HostServerError);
// i18n / input / layout
AVUI_STATIC_ASSERT_DERIVES(avui::i18n::I18nError);
AVUI_STATIC_ASSERT_DERIVES(avui::input::KeyError);
AVUI_STATIC_ASSERT_DERIVES(avui::layout::UnitError);
// mcp
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::McpClientError);
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::McpProjectionError);
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::McpProtocolError);
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::McpServerError);
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::McpTransportError);
AVUI_STATIC_ASSERT_DERIVES(avui::mcp::WebSocketError);
// observability
AVUI_STATIC_ASSERT_DERIVES(avui::observability::ObservabilityClosedError);
AVUI_STATIC_ASSERT_DERIVES(avui::observability::ObservabilityError);
AVUI_STATIC_ASSERT_DERIVES(avui::observability::TimeTravelError);
// persistence
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::AuditStorageError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::CaptureError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::MigrationError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::RecordingError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::RecordingIOError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::RestoreError);
AVUI_STATIC_ASSERT_DERIVES(avui::persistence::SnapshotError);
// tags
AVUI_STATIC_ASSERT_DERIVES(avui::tags::GroupOperationError);
AVUI_STATIC_ASSERT_DERIVES(avui::tags::SelectionError);
AVUI_STATIC_ASSERT_DERIVES(avui::tags::TagError);

// Typed code() members intentionally hide the base's string code()
// (AVUI-PLG-023 keeps the historical typed surface; the dotted code
// stays reachable via to_error_record()).
#define AVUI_STATIC_ASSERT_ENUM_CODE(type, code_type)                         \
    static_assert(                                                              \
        std::is_same<decltype(std::declval<const type&>().code()),              \
                    code_type>::value,                                          \
        #type "::code() must keep its typed (hiding) code member")

AVUI_STATIC_ASSERT_ENUM_CODE(avui::control::ControlEnvelopeError,
                             avui::control::ControlErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::mcp::McpProtocolError, int);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::observability::TimeTravelError,
                             avui::observability::TimeTravelErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::CaptureError,
                             avui::persistence::CaptureErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::MigrationError,
                             avui::persistence::MigrationErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::RecordingError,
                             avui::persistence::RecordingErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::RecordingIOError,
                             avui::persistence::RecordingErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::RestoreError,
                             avui::persistence::RestoreErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::persistence::SnapshotError,
                             avui::persistence::SnapshotErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::IpcCodecError, avui::IpcErrorCode);
AVUI_STATIC_ASSERT_ENUM_CODE(avui::IpcHandshakeError,
                             avui::IpcHandshakeErrorCode);

// ---------------------------------------------------------------------------
// Runtime mapping pins (Table 15.1 defaults per family).
// ---------------------------------------------------------------------------

using avui::Error;
using avui::ErrorCategory;
using avui::ErrorScope;

TEST(ErrorRerootingTest, WidgetFamilyCarriesWidgetScopeDefaults) {
    const avui::WidgetError widget("broken widget");
    EXPECT_EQ(widget.code(), "runtime.widget_error");
    EXPECT_EQ(widget.category(), ErrorCategory::Runtime);
    EXPECT_EQ(widget.scope(), ErrorScope::Widget);
    EXPECT_FALSE(widget.retry_safe());
    EXPECT_EQ(widget.remediation(),
              "Correct the widget identity, state, or tree operation.");

    const avui::PropertyError property("bad property");
    EXPECT_EQ(property.code(), "runtime.widget_error");
    EXPECT_EQ(property.scope(), ErrorScope::Widget);
    EXPECT_FALSE(property.retry_safe());

    const avui::tags::SelectionError selection("bad selection");
    EXPECT_EQ(selection.code(), "runtime.widget_error");
    EXPECT_EQ(selection.scope(), ErrorScope::Widget);
    EXPECT_EQ(selection.remediation(),
              "Correct the widget identity, state, or tree operation.");

    const avui::tags::GroupOperationError group("bad group op");
    EXPECT_EQ(group.code(), "runtime.widget_error");
    EXPECT_EQ(group.scope(), ErrorScope::Widget);
    EXPECT_FALSE(group.retry_safe());
}

TEST(ErrorRerootingTest, DuplicateIdErrorCarriesDedicatedCode) {
    const avui::DuplicateIdError duplicate("a", "file-one.yaml", "file-two.yaml");
    EXPECT_EQ(duplicate.code(), "runtime.duplicate_widget_id");
    EXPECT_EQ(duplicate.category(), ErrorCategory::Runtime);
    EXPECT_EQ(duplicate.scope(), ErrorScope::Widget);
    EXPECT_FALSE(duplicate.retry_safe());
    EXPECT_EQ(duplicate.remediation(),
              "Correct the widget identity, state, or tree operation.");
}

TEST(ErrorRerootingTest, RenderAndLayoutFamiliesStayInTheirScopes) {
    const avui::PaintError paint("bad paint");
    EXPECT_EQ(paint.code(), "runtime.render_error");
    EXPECT_EQ(paint.category(), ErrorCategory::Runtime);
    EXPECT_EQ(paint.scope(), ErrorScope::Widget);
    EXPECT_EQ(paint.remediation(),
              "Correct the paint operation or render input.");

    const avui::layout::UnitError unit("bad unit");
    EXPECT_EQ(unit.code(), "runtime.layout_error");
    EXPECT_EQ(unit.category(), ErrorCategory::Runtime);
    EXPECT_EQ(unit.scope(), ErrorScope::View);
    EXPECT_FALSE(unit.retry_safe());
    EXPECT_EQ(unit.remediation(), "Correct the layout value or constraints.");

    const avui::ViewModeError mode("unknown mode");
    EXPECT_EQ(mode.code(), "runtime.view_mode_error");
    EXPECT_EQ(mode.scope(), ErrorScope::View);
    EXPECT_EQ(mode.remediation(),
              "Register the named mode or activate a registered one.");
}

TEST(ErrorRerootingTest, CommandAndBindingFamilies) {
    const avui::commands::CommandError command("unknown command");
    EXPECT_EQ(command.code(), "runtime.command_error");
    EXPECT_EQ(command.category(), ErrorCategory::Runtime);
    EXPECT_EQ(command.scope(), ErrorScope::Property);
    EXPECT_FALSE(command.retry_safe());
    EXPECT_EQ(command.remediation(),
              "Correct the command ID, arguments, or invocation context.");

    const avui::data::BindingError binding("bad binding");
    EXPECT_EQ(binding.code(), "runtime.binding_error");
    EXPECT_EQ(binding.category(), ErrorCategory::Runtime);
    EXPECT_EQ(binding.scope(), ErrorScope::Provider);
    EXPECT_FALSE(binding.retry_safe());
    EXPECT_EQ(binding.remediation(),
              "Correct the binding declaration or endpoint.");
}

TEST(ErrorRerootingTest, IoFamiliesRetryOnlyTheProvider) {
    const avui::backend::BackendError backend(
        avui::backend::BackendErrorKind::Recoverable, "present", "no headless");
    EXPECT_EQ(backend.code(), "io.backend_error");
    EXPECT_EQ(backend.category(), ErrorCategory::Io);
    EXPECT_EQ(backend.scope(), ErrorScope::Backend);
    EXPECT_FALSE(backend.retry_safe());
    EXPECT_EQ(backend.remediation(),
              "Inspect backend capabilities and retry with a supported mode.");

    // The provider lifecycle error is the only io family member that is
    // declared retry-safe (state-machine style recoveries).
    const avui::data::ProviderError provider("ready", "operation", "provider-1");
    EXPECT_EQ(provider.code(), "io.provider_error");
    EXPECT_EQ(provider.category(), ErrorCategory::Io);
    EXPECT_EQ(provider.scope(), ErrorScope::Provider);
    EXPECT_TRUE(provider.retry_safe());
    EXPECT_EQ(provider.remediation(),
              "Correct the provider input or retry after recovery.");

    const avui::persistence::AuditStorageError audit("write failed");
    EXPECT_EQ(audit.code(), "io.persistence_error");
    EXPECT_EQ(audit.category(), ErrorCategory::Io);
    EXPECT_EQ(audit.scope(), ErrorScope::Provider);
    EXPECT_FALSE(audit.retry_safe());
    EXPECT_EQ(audit.remediation(),
              "Correct the snapshot or storage operation and retry safely.");

    const avui::config::RuntimePersistenceError persistence("key", "bad value");
    EXPECT_EQ(persistence.code(), "io.persistence_error");
    EXPECT_EQ(persistence.category(), ErrorCategory::Io);
    EXPECT_EQ(persistence.scope(), ErrorScope::Provider);
    EXPECT_EQ(persistence.remediation(),
              "Correct the snapshot or storage operation and retry safely.");
}

TEST(ErrorRerootingTest, LifecycleFamilySharesOneCode) {
    const char* const remediation =
        "Perform the operation from a legal lifecycle state.";

    const avui::RuntimeSessionError session("bad session op");
    EXPECT_EQ(session.code(), "runtime.lifecycle_error");
    EXPECT_EQ(session.category(), ErrorCategory::Runtime);
    EXPECT_EQ(session.scope(), ErrorScope::Property);
    EXPECT_FALSE(session.retry_safe());
    EXPECT_EQ(session.remediation(), remediation);

    const avui::ViewRegistryError registry("view not registered");
    EXPECT_EQ(registry.code(), "runtime.lifecycle_error");
    EXPECT_EQ(registry.scope(), ErrorScope::Property);
    EXPECT_EQ(registry.remediation(), remediation);

    const avui::ViewWorkerSupervisorError supervisor("worker failed");
    EXPECT_EQ(supervisor.code(), "runtime.lifecycle_error");
    EXPECT_EQ(supervisor.scope(), ErrorScope::Property);
    EXPECT_EQ(supervisor.remediation(), remediation);

    const avui::ViewWorkerProcessError process("worker crashed");
    EXPECT_EQ(process.code(), "runtime.lifecycle_error");
    EXPECT_EQ(process.scope(), ErrorScope::Property);
    EXPECT_EQ(process.remediation(), remediation);

    const avui::LifecycleError application(avui::AppState::CREATED, "stop",
                                            "app-1");
    EXPECT_EQ(application.code(), "runtime.lifecycle_error");
    EXPECT_EQ(application.category(), ErrorCategory::Runtime);
    EXPECT_EQ(application.scope(), ErrorScope::Property);
    EXPECT_EQ(application.remediation(), remediation);

    const avui::ViewLifecycleError view("view-1", avui::ViewState::ACTIVE,
                                        avui::ViewState::INACTIVE,
                                        avui::ViewLifecycleMode::InProcess);
    EXPECT_EQ(view.code(), "runtime.lifecycle_error");
    EXPECT_EQ(view.scope(), ErrorScope::Property);
    EXPECT_EQ(view.remediation(), remediation);

    const avui::ScopeCleanupError scope(std::vector<std::exception_ptr>{});
    EXPECT_EQ(scope.code(), "runtime.lifecycle_error");
    EXPECT_EQ(scope.remediation(), remediation);

    const avui::control::SessionCleanupError cleanup(
        std::vector<std::exception_ptr>{});
    EXPECT_EQ(cleanup.code(), "runtime.lifecycle_error");
    EXPECT_EQ(cleanup.remediation(), remediation);
}

TEST(ErrorRerootingTest, ObservabilityFamily) {
    const avui::observability::ObservabilityClosedError closed("record");
    EXPECT_EQ(closed.code(), "observability.closed");
    EXPECT_EQ(closed.category(), ErrorCategory::Runtime);
    EXPECT_EQ(closed.scope(), ErrorScope::Property);
    EXPECT_FALSE(closed.retry_safe());
    EXPECT_EQ(closed.remediation(),
              "Perform the operation from a legal lifecycle state.");

    // Field/argument validation failures in observability are retry-safe
    // once the caller corrects the named argument.
    const avui::observability::ObservabilityError observability("bad field");
    EXPECT_EQ(observability.code(), "validation.failed");
    EXPECT_EQ(observability.category(), ErrorCategory::Config);
    EXPECT_EQ(observability.scope(), ErrorScope::Property);
    EXPECT_TRUE(observability.retry_safe());
    EXPECT_EQ(observability.remediation(),
              "Correct the named argument and retry the operation.");
}

TEST(ErrorRerootingTest, ValidationFamilySharesConfigValidationCode) {
    const char* const remediation =
        "Correct the configuration and retry construction.";

    const avui::data::ModelError model("bad model");
    EXPECT_EQ(model.code(), "config.validation_failed");
    EXPECT_EQ(model.category(), ErrorCategory::Config);
    EXPECT_EQ(model.scope(), ErrorScope::Property);
    EXPECT_FALSE(model.retry_safe());
    EXPECT_EQ(model.remediation(), remediation);

    const avui::data::ParserError parser("bad parse");
    EXPECT_EQ(parser.code(), "config.validation_failed");
    EXPECT_EQ(parser.scope(), ErrorScope::Property);
    EXPECT_EQ(parser.remediation(), remediation);

    const avui::data::SampleError sample("bad sample");
    EXPECT_EQ(sample.code(), "config.validation_failed");
    EXPECT_EQ(sample.remediation(), remediation);

    const avui::data::TransformError transform("bad transform");
    EXPECT_EQ(transform.code(), "config.validation_failed");
    EXPECT_EQ(transform.remediation(), remediation);

    const avui::input::KeyError key("bad key");
    EXPECT_EQ(key.code(), "config.validation_failed");
    EXPECT_EQ(key.category(), ErrorCategory::Config);
    EXPECT_EQ(key.remediation(), remediation);

    const avui::AddressError address(avui::AddressError::Reason::EmptySegment,
                                      "segment is empty");
    EXPECT_EQ(address.code(), "config.validation_failed");
    EXPECT_EQ(address.scope(), ErrorScope::Property);
    EXPECT_EQ(address.remediation(), remediation);

    const avui::EventError event(avui::EventErrorKind::InvalidType,
                                  "bad event type");
    EXPECT_EQ(event.code(), "config.validation_failed");
    EXPECT_EQ(event.remediation(), remediation);

    const avui::tags::TagError tag(avui::tags::TagError::Reason::Empty, "",
                                   "source", "tag is empty");
    EXPECT_EQ(tag.code(), "config.validation_failed");
    EXPECT_EQ(tag.remediation(), remediation);
}

TEST(ErrorRerootingTest, I18nGrammarIsRetrySafe) {
    const avui::i18n::I18nError i18n("bad grammar");
    EXPECT_EQ(i18n.code(), "i18n.grammar");
    EXPECT_EQ(i18n.category(), ErrorCategory::Config);
    EXPECT_EQ(i18n.scope(), ErrorScope::Property);
    EXPECT_TRUE(i18n.retry_safe());
    EXPECT_EQ(i18n.remediation(),
              "Correct the named argument and retry the operation.");
}

TEST(ErrorRerootingTest, ConfigConstructionFamily) {
    const char* const remediation =
        "Correct the configuration and retry construction.";

    const avui::config::BindingConstructionError binding("b", "widgets/1",
                                                          "bad endpoint");
    EXPECT_EQ(binding.code(), "config.error");
    EXPECT_EQ(binding.category(), ErrorCategory::Config);
    EXPECT_EQ(binding.scope(), ErrorScope::Property);
    EXPECT_FALSE(binding.retry_safe());
    EXPECT_EQ(binding.remediation(), remediation);

    const avui::config::CommandConstructionError command("c", "widgets/1",
                                                         "unknown command");
    EXPECT_EQ(command.code(), "config.error");
    EXPECT_EQ(command.remediation(), remediation);

    const avui::config::ModelConstructionError model("m", "widgets/1",
                                                     "unknown model");
    EXPECT_EQ(model.code(), "config.error");
    EXPECT_EQ(model.remediation(), remediation);

    const avui::config::ProviderConstructionError provider(
        "p", "widgets/1", "unknown provider");
    EXPECT_EQ(provider.code(), "config.error");
    EXPECT_EQ(provider.remediation(), remediation);

    const avui::config::RuntimeConstructionError runtime("w", "widgets/1",
                                                         "unknown widget");
    EXPECT_EQ(runtime.code(), "config.error");
    EXPECT_EQ(runtime.remediation(), remediation);

    const avui::config::TransformConstructionError transform(
        "t", "widgets/1", "unknown transform");
    EXPECT_EQ(transform.code(), "config.error");
    EXPECT_EQ(transform.remediation(), remediation);

    const avui::config::RuntimeHostError host("widgets/1", "bad host entry");
    EXPECT_EQ(host.code(), "config.error");
    EXPECT_EQ(host.category(), ErrorCategory::Config);
    EXPECT_EQ(host.scope(), ErrorScope::Property);
    EXPECT_EQ(host.remediation(), remediation);
}

TEST(ErrorRerootingTest, ProtocolFamilySharesOneCode) {
    const char* const remediation =
        "Correct the protocol value or state before retrying.";

    const avui::control::SessionError session("bad session frame");
    EXPECT_EQ(session.code(), "protocol.error");
    EXPECT_EQ(session.category(), ErrorCategory::Protocol);
    EXPECT_EQ(session.scope(), ErrorScope::Property);
    EXPECT_FALSE(session.retry_safe());
    EXPECT_EQ(session.remediation(), remediation);

    const avui::control::AuditError audit("bad audit record");
    EXPECT_EQ(audit.code(), "protocol.error");
    EXPECT_EQ(audit.scope(), ErrorScope::Property);
    EXPECT_EQ(audit.remediation(), remediation);

    const avui::control::InspectorError inspector("bad inspector query");
    EXPECT_EQ(inspector.code(), "protocol.error");
    EXPECT_EQ(inspector.scope(), ErrorScope::Property);
    EXPECT_EQ(inspector.remediation(), Error::kDefaultRemediation);

    const avui::control::OperationCatalogError catalog("bad operation");
    EXPECT_EQ(catalog.code(), "protocol.error");
    EXPECT_EQ(catalog.remediation(), remediation);

    const avui::control::ControlObjectResolverError resolver(
        "unresolvable object");
    EXPECT_EQ(resolver.code(), "protocol.error");
    EXPECT_EQ(resolver.remediation(), remediation);

    const avui::control::AdapterHostError adapter("bad adapter frame");
    EXPECT_EQ(adapter.code(), "protocol.error");
    EXPECT_EQ(adapter.category(), ErrorCategory::Protocol);
    EXPECT_EQ(adapter.scope(), ErrorScope::Property);
    EXPECT_EQ(adapter.remediation(), remediation);

    const avui::ahp::AhpError ahp("bad ahp frame");
    EXPECT_EQ(ahp.code(), "protocol.error");
    EXPECT_EQ(ahp.remediation(), remediation);

    const avui::ahp::AhpTransportError transport("bad ahp transport");
    EXPECT_EQ(transport.code(), "protocol.error");
    EXPECT_EQ(transport.remediation(), remediation);

    const avui::ahp::AhpWsError websocket(1000, "bad ahp websocket");
    EXPECT_EQ(websocket.code(), "protocol.error");
    EXPECT_EQ(websocket.scope(), ErrorScope::Property);

    const avui::mcp::McpClientError client("bad mcp client");
    EXPECT_EQ(client.code(), "protocol.error");
    EXPECT_EQ(client.remediation(), remediation);

    const avui::mcp::McpServerError server("bad mcp server");
    EXPECT_EQ(server.code(), "protocol.error");
    EXPECT_EQ(server.remediation(), remediation);

    const avui::mcp::McpTransportError mcp_transport("bad mcp transport");
    EXPECT_EQ(mcp_transport.code(), "protocol.error");
    EXPECT_EQ(mcp_transport.remediation(), remediation);

    const avui::mcp::McpProjectionError projection("bad mcp projection");
    EXPECT_EQ(projection.code(), "protocol.error");
    EXPECT_EQ(projection.remediation(), remediation);

    const avui::mcp::WebSocketError ws(1000, "bad mcp websocket");
    EXPECT_EQ(ws.code(), "protocol.error");
}

TEST(ErrorRerootingTest, RecordingAndReloadCarryDedicatedCodes) {
    const avui::control::ProtocolRecordingError recording(
        "bad recording frame");
    EXPECT_EQ(recording.code(), "control.protocol_recording");
    EXPECT_EQ(recording.category(), ErrorCategory::Protocol);
    EXPECT_EQ(recording.scope(), ErrorScope::Property);
    EXPECT_FALSE(recording.retry_safe());
    EXPECT_EQ(recording.remediation(), Error::kDefaultRemediation);

    const avui::control::ConfigReloadTransportError reload(
        avui::control::ConfigReloadClientStep::None, "reload failed");
    EXPECT_EQ(reload.code(), "config.reload.failed");
    EXPECT_EQ(reload.category(), ErrorCategory::Protocol);
    EXPECT_EQ(reload.scope(), ErrorScope::Property);
    EXPECT_FALSE(reload.retry_safe());
    EXPECT_EQ(reload.remediation(), Error::kDefaultRemediation);
}

TEST(ErrorRerootingTest, CapabilityFamilyIsFatal) {
    const char* const remediation =
        "Install, declare, and authorize the required capability.";

    const avui::control::ApprovalError approval("approval denied");
    EXPECT_EQ(approval.code(), "capability.unavailable");
    EXPECT_EQ(approval.category(), ErrorCategory::Capability);
    EXPECT_EQ(approval.scope(), ErrorScope::Application);
    EXPECT_FALSE(approval.retry_safe());
    EXPECT_EQ(approval.remediation(), remediation);
    EXPECT_TRUE(approval.is_fatal());

    const avui::control::CapabilityProfileError profile("no profile");
    EXPECT_EQ(profile.code(), "capability.unavailable");
    EXPECT_EQ(profile.scope(), ErrorScope::Application);
    EXPECT_TRUE(profile.is_fatal());
    EXPECT_EQ(profile.remediation(), remediation);

    const avui::control::RememberedPolicyError policy("no remembered policy");
    EXPECT_EQ(policy.code(), "capability.unavailable");
    EXPECT_EQ(policy.scope(), ErrorScope::Application);
    EXPECT_TRUE(policy.is_fatal());
    EXPECT_EQ(policy.remediation(), remediation);
}

TEST(ErrorRerootingTest, CapacityErrorsAreRetrySafe) {
    const avui::TimerScopeCapacityError timer("facade", 1, 1);
    EXPECT_EQ(timer.code(), "runtime.timer_scope_capacity_exhausted");
    EXPECT_EQ(timer.category(), ErrorCategory::Runtime);
    EXPECT_EQ(timer.scope(), ErrorScope::Property);
    EXPECT_TRUE(timer.retry_safe());
    EXPECT_EQ(timer.remediation(),
              "Cancel facade timers that are no longer needed, or move new "
              "scheduling into a narrower scope.");

    const avui::TransitionCapacityError transition(1, 1);
    EXPECT_EQ(transition.code(), "runtime.transition_capacity_exhausted");
    EXPECT_EQ(transition.category(), ErrorCategory::Runtime);
    EXPECT_EQ(transition.scope(), ErrorScope::Property);
    EXPECT_TRUE(transition.retry_safe());
    EXPECT_EQ(transition.remediation(),
              "Wait for running transitions to complete, or cancel them "
              "before starting more.");
}

TEST(ErrorRerootingTest, HostFamilyUsesRootDefaultsAtApplicationScope) {
    const avui::host::HostClientError client("host client failed");
    EXPECT_EQ(client.code(), "runtime.host_client_error");
    EXPECT_EQ(client.category(), ErrorCategory::Runtime);
    EXPECT_EQ(client.scope(), ErrorScope::Application);
    EXPECT_FALSE(client.retry_safe());
    EXPECT_EQ(client.remediation(), Error::kDefaultRemediation);
    EXPECT_TRUE(client.is_fatal());

    const avui::host::HostProcessError process("host process failed");
    EXPECT_EQ(process.code(), "runtime.host_process_error");
    EXPECT_EQ(process.scope(), ErrorScope::Application);
    EXPECT_TRUE(process.is_fatal());
    EXPECT_EQ(process.remediation(), Error::kDefaultRemediation);

    const avui::host::HostServerError server("host server failed");
    EXPECT_EQ(server.code(), "runtime.host_server_error");
    EXPECT_EQ(server.scope(), ErrorScope::Application);
    EXPECT_TRUE(server.is_fatal());
    EXPECT_EQ(server.remediation(), Error::kDefaultRemediation);
}

TEST(ErrorRerootingTest, TypedCodeClassesExposeTheDottedCodeViaTheRecord) {
    // The typed code() members hide the base string accessor; the dotted
    // code stays observable through the Schema 15.1 record projection.
    const avui::persistence::CaptureError capture(
        static_cast<avui::persistence::CaptureErrorCode>(0), "bad capture");
    EXPECT_EQ(capture.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");
    EXPECT_EQ(capture.category(), ErrorCategory::Io);
    EXPECT_EQ(capture.scope(), ErrorScope::Provider);

    const avui::persistence::RestoreError restore(
        static_cast<avui::persistence::RestoreErrorCode>(0), "bad restore");
    EXPECT_EQ(restore.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");

    const avui::persistence::SnapshotError snapshot(
        static_cast<avui::persistence::SnapshotErrorCode>(0), "bad snapshot");
    EXPECT_EQ(snapshot.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");

    const avui::persistence::MigrationError migration(
        static_cast<avui::persistence::MigrationErrorCode>(0),
        "bad migration");
    EXPECT_EQ(migration.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");

    const avui::persistence::RecordingError recording(
        static_cast<avui::persistence::RecordingErrorCode>(0),
        "bad recording");
    EXPECT_EQ(recording.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");

    const avui::persistence::RecordingIOError recording_io("disk full");
    EXPECT_EQ(recording_io.to_error_record().at("code").get<std::string>(),
              "io.persistence_error");

    const avui::control::ControlEnvelopeError envelope(
        static_cast<avui::control::ControlErrorCode>(0), "bad envelope");
    EXPECT_EQ(envelope.to_error_record().at("code").get<std::string>(),
              "protocol.error");
    EXPECT_EQ(envelope.category(), ErrorCategory::Protocol);
    EXPECT_EQ(envelope.scope(), ErrorScope::Property);

    const avui::IpcCodecError codec(static_cast<avui::IpcErrorCode>(0),
                                    "bad frame");
    EXPECT_EQ(codec.to_error_record().at("code").get<std::string>(),
              "protocol.error");
    EXPECT_EQ(codec.remediation(),
              "Correct the protocol value or state before retrying.");

    const avui::IpcHandshakeError handshake(
        static_cast<avui::IpcHandshakeErrorCode>(0), "bad handshake");
    EXPECT_EQ(handshake.to_error_record().at("code").get<std::string>(),
              "protocol.error");

    // avui::mcp::McpProtocolError shares the protocol.error dotted code
    // (pinned above through ControlEnvelopeError/IpcCodecError/
    // IpcHandshakeError) but its ctor is defined in the avui_adapters
    // library, which only builds under AVUI_BUILD_ADAPTERS=ON; this
    // core-linked suite pins it through the link-free static asserts above,
    // and its runtime record parity belongs to avui_adapter_tests.

    const avui::observability::TimeTravelError time_travel(
        static_cast<avui::observability::TimeTravelErrorCode>(0),
        "bad cursor");
    EXPECT_EQ(time_travel.to_error_record().at("code").get<std::string>(),
              "observability.time_travel_error");
    EXPECT_EQ(time_travel.category(), ErrorCategory::Runtime);
    EXPECT_EQ(time_travel.scope(), ErrorScope::Property);
    EXPECT_EQ(time_travel.remediation(), Error::kDefaultRemediation);
}

} // namespace
