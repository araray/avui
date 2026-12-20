# C++ API reference

Generated from `cpp/api_surface.json` (the classified public-surface
manifest of the CMake install set). Do not edit by hand; regenerate
with `scripts/generate_api_references.py`.

2707 namespace-scope declarations across 229 installed headers: 1710 stable, 986 provisional, 11 internal.

![Application ownership](../assets/diagrams/cpp.svg)

Follow the header link for member signatures, lifetime rules and overloads. This index counts namespace declarations. Check the active build options before linking an optional backend.

[Embedding guide](../guides/embedding-cpp.md) · [Component manual](components.md) · [Quick reference](quick-reference.md)

## `avui/ahp/channel.hpp`

[Open header](../../cpp/include/avui/ahp/channel.hpp)

- `avui::ahp::AcceptedAction` — struct (provisional)
- `avui::ahp::AhpChannelDeclaration` — struct (provisional)
- `avui::ahp::ChannelCatchUp` — struct (provisional)
- `avui::ahp::ChannelLog` — class (provisional)
- `avui::ahp::ChannelSnapshot` — struct (provisional)
- `avui::ahp::PeerMessage` — struct (provisional)
- `avui::ahp::kMaxAhpActionAuditRecords` — value (provisional)
- `avui::ahp::stale_action_error` — function (provisional)

## `avui/ahp/client.hpp`

[Open header](../../cpp/include/avui/ahp/client.hpp)

- `avui::Queue` — class (provisional)
- `avui::ahp::AhpChannelExpectation` — struct (provisional)
- `avui::ahp::AhpChannelStatus` — struct (provisional)
- `avui::ahp::AhpClientCore` — class (provisional)
- `avui::ahp::AhpClientOpenResult` — struct (provisional)
- `avui::ahp::AhpClientOptions` — struct (provisional)
- `avui::ahp::AhpHostHello` — struct (provisional)
- `avui::ahp::AhpRejectionRecord` — struct (provisional)

## `avui/ahp/host.hpp`

[Open header](../../cpp/include/avui/ahp/host.hpp)

- `avui::ahp::AhpActionAuditRecord` — struct (provisional)
- `avui::ahp::AhpHostCore` — class (provisional)
- `avui::ahp::AhpHostOptions` — struct (provisional)
- `avui::ahp::AhpNegotiationResult` — struct (provisional)
- `avui::ahp::AhpPeerHello` — struct (provisional)
- `avui::ahp::AhpPeerView` — struct (provisional)

## `avui/ahp/reducer.hpp`

[Open header](../../cpp/include/avui/ahp/reducer.hpp)

- `avui::ahp::ActionOrigin` — struct (provisional)
- `avui::ahp::ChannelAction` — struct (provisional)
- `avui::ahp::ChannelPrecondition` — alias (provisional)
- `avui::ahp::ChannelReducer` — alias (provisional)
- `avui::ahp::ReducerBounds` — struct (provisional)
- `avui::ahp::json_bytes` — function (provisional)
- `avui::ahp::kHostClientId` — value (provisional)
- `avui::ahp::kMaxActionKindChars` — value (provisional)
- `avui::ahp::kMaxActionPayloadBytes` — value (provisional)
- `avui::ahp::kMaxChannelUriChars` — value (provisional)
- `avui::ahp::kMaxClientIdChars` — value (provisional)
- `avui::ahp::kMaxDiagnosticChars` — value (provisional)
- `avui::ahp::sanitize_identifier_component` — function (provisional)
- `avui::ahp::validate_channel_uri` — function (provisional)

## `avui/ahp/transport.hpp`

[Open header](../../cpp/include/avui/ahp/transport.hpp)

- `avui::ahp::AhpByteStream` — class (provisional)
- `avui::ahp::AhpClientCredentials` — class (provisional)
- `avui::ahp::AhpClientWire` — class (provisional)
- `avui::ahp::AhpConnectionView` — struct (provisional)
- `avui::ahp::AhpCredentialVerifier` — class (provisional)
- `avui::ahp::AhpGrantIssuer` — alias (provisional)
- `avui::ahp::AhpIpcClientTransport` — class (provisional)
- `avui::ahp::AhpIpcFraming` — class (provisional)
- `avui::ahp::AhpIpcHostTransport` — class (provisional)
- `avui::ahp::AhpPeerCredentialCheck` — class (provisional)
- `avui::ahp::AhpStreamConnector` — class (provisional)
- `avui::ahp::AhpStreamListener` — class (provisional)
- `avui::ahp::AhpTlsTerminator` — class (provisional)
- `avui::ahp::AhpTransportError` — class (provisional)
- `avui::ahp::AhpTransportLimits` — struct (provisional)
- `avui::ahp::AhpWsCodec` — class (provisional)
- `avui::ahp::AhpWsError` — class (provisional)
- `avui::ahp::AhpWsEvent` — struct (provisional)
- `avui::ahp::AhpWsEventKind` — enum (provisional)
- `avui::ahp::AhpWsRole` — enum (provisional)
- `avui::ahp::AhpWssClientTransport` — class (provisional)
- `avui::ahp::AhpWssHostTransport` — class (provisional)
- `avui::ahp::ahp_ipc_platform_transport` — function (provisional)
- `avui::ahp::ahp_websocket_accept_key` — function (provisional)
- `avui::ahp::detail::AhpHostPeerRouter` — class (internal)
- `avui::ahp::kAhpRpcAction` — value (provisional)
- `avui::ahp::kAhpRpcGoodbye` — value (provisional)
- `avui::ahp::kAhpRpcInitialize` — value (provisional)
- `avui::ahp::kAhpRpcMessage` — value (provisional)
- `avui::ahp::kAhpRpcSubscribe` — value (provisional)
- `avui::ahp::kAhpRpcUnsubscribe` — value (provisional)

## `avui/ahp/version.hpp`

[Open header](../../cpp/include/avui/ahp/version.hpp)

- `avui::ahp::AhpError` — class (provisional)
- `avui::ahp::SemanticVersion` — struct (provisional)
- `avui::ahp::VersionRange` — struct (provisional)
- `avui::ahp::kAhpProtocolVersion` — value (provisional)
- `avui::ahp::negotiate_version` — function (provisional)

## `avui/backend/ansi_vt.hpp`

[Open header](../../cpp/backends/ansi_vt/include/avui/backend/ansi_vt.hpp)

- `avui::backend::ansi_vt::AnsiVtBackend` — class (stable)
- `avui::backend::ansi_vt::BackendAvailability` — struct (stable)
- `avui::backend::ansi_vt::KeyboardEnhancementPolicy` — struct (stable)
- `avui::backend::ansi_vt::NativeTerminalInspection` — struct (stable)
- `avui::backend::ansi_vt::inspect_native_terminal_environment` — function (stable)
- `avui::backend::ansi_vt::kKittyFlagAssociatedText` — value (stable)
- `avui::backend::ansi_vt::kKittyFlagDisambiguate` — value (stable)
- `avui::backend::ansi_vt::kKittyFlagMask` — value (stable)
- `avui::backend::ansi_vt::kKittyFlagReportAllKeys` — value (stable)
- `avui::backend::ansi_vt::make_native_terminal_backend` — function (stable)

## `avui/backend/ansi_vt/memory_transport.hpp`

[Open header](../../cpp/backends/ansi_vt/include/avui/backend/ansi_vt/memory_transport.hpp)

- `avui::backend::ansi_vt::MemoryTransport` — class (provisional)
- `avui::backend::ansi_vt::MemoryTransportConfig` — struct (provisional)
- `avui::backend::ansi_vt::make_memory_transport` — function (provisional)
- `avui::backend::ansi_vt::sane_memory_terminfo_hints` — function (provisional)

## `avui/backend/ansi_vt/transport.hpp`

[Open header](../../cpp/backends/ansi_vt/include/avui/backend/ansi_vt/transport.hpp)

- `avui::backend::ansi_vt::ReadResult` — struct (stable)
- `avui::backend::ansi_vt::ReadStatus` — enum (stable)
- `avui::backend::ansi_vt::TerminalControl` — enum (stable)
- `avui::backend::ansi_vt::TerminalSuspension` — enum (stable)
- `avui::backend::ansi_vt::TerminalTransport` — class (stable)
- `avui::backend::ansi_vt::make_memory_transport` — function (provisional)
- `avui::backend::ansi_vt::make_native_terminal_transport` — function (stable)
- `avui::backend::ansi_vt::make_posix_terminal_transport` — function (stable)

## `avui/backend/backend.hpp`

[Open header](../../cpp/include/avui/backend/backend.hpp)

- `avui::backend::Backend` — class (stable)
- `avui::backend::BackendError` — class (stable)
- `avui::backend::BackendErrorKind` — enum (stable)
- `avui::backend::InputModes` — struct (stable)
- `avui::backend::operator!=` — function (stable)
- `avui::backend::operator==` — function (stable)

## `avui/backend/capabilities.hpp`

[Open header](../../cpp/include/avui/backend/capabilities.hpp)

- `avui::backend::ActiveProbeResults` — struct (stable)
- `avui::backend::AmbiguousWidth` — enum (stable)
- `avui::backend::CapabilityProfile` — struct (stable)
- `avui::backend::ClipboardMode` — enum (stable)
- `avui::backend::DiscoveryRequest` — struct (stable)
- `avui::backend::EnvHints` — struct (stable)
- `avui::backend::KeyboardProtocol` — enum (stable)
- `avui::backend::MouseMode` — enum (stable)
- `avui::backend::PixelSize` — struct (stable)
- `avui::backend::SizeCapabilities` — struct (stable)
- `avui::backend::TerminfoHints` — struct (stable)
- `avui::backend::apply_bundled_profile` — function (stable)
- `avui::backend::detail::avui_colors_diagnostic_sink` — value (internal)
- `avui::backend::discover_profile` — function (stable)
- `avui::backend::parse_avui_colors` — function (stable)

## `avui/backend/headless.hpp`

[Open header](../../cpp/include/avui/backend/headless.hpp)

- `avui::backend::HeadlessBackend` — class (stable)

## `avui/backend/ncurses.hpp`

[Open header](../../cpp/backends/ncurses/include/avui/backend/ncurses.hpp)

- `avui::backend::ncurses::AvailabilityInfo` — struct (provisional)
- `avui::backend::ncurses::NcursesBackend` — class (provisional)
- `avui::backend::ncurses::inspect_ncurses_availability` — function (provisional)
- `avui::backend::ncurses::make_ncurses_backend` — function (provisional)
- `avui::backend::ncurses::ncurses_backend_compiled` — function (provisional)

## `avui/backend/windows_conpty.hpp`

[Open header](../../cpp/backends/ansi_vt/include/avui/backend/windows_conpty.hpp)

- `avui::backend::ansi_vt::HostedTerminalError` — class (stable)
- `avui::backend::ansi_vt::HostedTerminalErrorKind` — enum (stable)
- `avui::backend::ansi_vt::HostedTerminalRead` — struct (stable)
- `avui::backend::ansi_vt::HostedTerminalReadStatus` — enum (stable)
- `avui::backend::ansi_vt::HostedTerminalSession` — class (stable)
- `avui::backend::ansi_vt::HostedTerminalSpec` — struct (stable)
- `avui::backend::ansi_vt::make_conpty_hosted_terminal` — function (stable)

## `avui/cli/migrate_command.hpp`

[Open header](../../cpp/include/avui/cli/migrate_command.hpp)

- `avui::cli::ConfigMigrateCommandOptions` — struct (stable)
- `avui::cli::ConfigMigrateCommandParse` — struct (stable)
- `avui::cli::ConfigMigrateCommandReport` — struct (stable)
- `avui::cli::dispatch_config_migrate_command` — function (stable)
- `avui::cli::parse_config_migrate_command` — function (stable)
- `avui::cli::run_config_migrate_command` — function (stable)

## `avui/cli/recording_adapter.hpp`

[Open header](../../cpp/include/avui/cli/recording_adapter.hpp)

- `avui::cli::recording::RecordInvocation` — struct (stable)
- `avui::cli::recording::RecordingRunner` — alias (stable)
- `avui::cli::recording::ScrubHooks` — struct (stable)
- `avui::cli::recording::clear_recording_runner` — function (stable)
- `avui::cli::recording::headless_recording_runner` — function (provisional)
- `avui::cli::recording::install_recording_runner` — function (stable)
- `avui::cli::recording::kExitContentFailure` — value (stable)
- `avui::cli::recording::kExitSuccess` — value (stable)
- `avui::cli::recording::kExitUsageFailure` — value (stable)
- `avui::cli::recording::record_command` — function (stable)
- `avui::cli::recording::replay_command` — function (stable)
- `avui::cli::recording::run_recording_command` — function (stable)

## `avui/cli/reload_command.hpp`

[Open header](../../cpp/include/avui/cli/reload_command.hpp)

- `avui::cli::ConfigReloadCommandOptions` — struct (stable)
- `avui::cli::ConfigReloadCommandParse` — struct (stable)
- `avui::cli::ConfigReloadCommandReport` — struct (stable)
- `avui::cli::dispatch_config_reload_command` — function (stable)
- `avui::cli::kConfigReloadCommandSchema` — value (stable)
- `avui::cli::load_config_reload_document` — function (stable)
- `avui::cli::parse_config_reload_command` — function (stable)
- `avui::cli::run_config_reload_command` — function (stable)

## `avui/cli/run_overrides.hpp`

[Open header](../../cpp/include/avui/cli/run_overrides.hpp)

- `avui::cli::ThemeOverrideError` — class (stable)
- `avui::cli::apply_persistence` — function (stable)
- `avui::cli::apply_theme_override` — function (stable)
- `avui::cli::effective_run_profile` — function (stable)
- `avui::cli::parse_run_colors` — function (stable)
- `avui::cli::trusted_capabilities` — function (stable)

## `avui/commands/commands.hpp`

[Open header](../../cpp/include/avui/commands/commands.hpp)

- `avui::commands::AgentInvocationPlan` — struct (stable)
- `avui::commands::ArgField` — struct (stable)
- `avui::commands::ArgKind` — enum (stable)
- `avui::commands::CommandContext` — struct (stable)
- `avui::commands::CommandError` — class (stable)
- `avui::commands::CommandExposure` — struct (stable)
- `avui::commands::CommandExposureKind` — enum (stable)
- `avui::commands::CommandHandler` — alias (stable)
- `avui::commands::CommandInvocationPlan` — struct (stable)
- `avui::commands::CommandRegistry` — class (stable)
- `avui::commands::CommandResult` — struct (stable)
- `avui::commands::CommandStatus` — enum (stable)
- `avui::commands::DisabledReason` — alias (stable)
- `avui::commands::EnabledPredicate` — alias (stable)
- `avui::commands::EnablementResult` — struct (stable)
- `avui::commands::HandlerTier` — enum (stable)
- `avui::commands::to_string` — function (stable)
- `avui::commands::valid_capability_id` — function (stable)
- `avui::commands::valid_command_alias_id` — function (stable)
- `avui::commands::valid_command_id` — function (stable)
- `avui::commands::validate_args` — function (stable)

## `avui/commands/keymap.hpp`

[Open header](../../cpp/include/avui/commands/keymap.hpp)

- `avui::commands::ContextPredicate` — alias (stable)
- `avui::commands::KeyBinding` — struct (stable)
- `avui::commands::KeyContext` — struct (stable)
- `avui::commands::Keymap` — class (stable)
- `avui::commands::KeymapConflict` — struct (stable)
- `avui::commands::KeymapLayer` — enum (stable)
- `avui::commands::to_string` — function (stable)

## `avui/config/binding_runtime.hpp`

[Open header](../../cpp/include/avui/config/binding_runtime.hpp)

- `avui::config::BindingConstructionError` — class (stable)
- `avui::config::RuntimeBindingGraph` — class (stable)
- `avui::config::instantiate_binding_graph` — function (stable)
- `avui::data::ProviderManager` — class (stable)

## `avui/config/command_runtime.hpp`

[Open header](../../cpp/include/avui/config/command_runtime.hpp)

- `avui::config::CommandConstructionError` — class (stable)
- `avui::config::RuntimeCommandGraph` — class (stable)
- `avui::config::RuntimeCommandServices` — struct (stable)
- `avui::config::instantiate_command_graph` — function (stable)

## `avui/config/composition.hpp`

[Open header](../../cpp/include/avui/config/composition.hpp)

- `avui::config::CompositionOptions` — struct (stable)
- `avui::config::interpolate_app` — function (stable)
- `avui::config::load_composed_app` — function (stable)

## `avui/config/migration.hpp`

[Open header](../../cpp/include/avui/config/migration.hpp)

- `avui::config::ConfigMigrationError` — class (stable)
- `avui::config::LegacyDialect` — enum (stable)
- `avui::config::MigrationAction` — struct (stable)
- `avui::config::MigrationConfidence` — enum (stable)
- `avui::config::MigrationPublication` — struct (stable)
- `avui::config::MigrationReport` — struct (stable)
- `avui::config::MigrationResult` — struct (stable)
- `avui::config::detect_legacy_dialect` — function (stable)
- `avui::config::kMigrationReportSchema` — value (stable)
- `avui::config::kMigrationTargetSchema` — value (stable)
- `avui::config::legacy_dialect_name` — function (stable)
- `avui::config::migrate_legacy_document` — function (stable)
- `avui::config::migration_canonical_text` — function (stable)
- `avui::config::migration_confidence_name` — function (stable)
- `avui::config::migration_default_destination` — function (stable)
- `avui::config::normalize_app_document` — function (stable)
- `avui::config::publish_migrated_document` — function (stable)

## `avui/config/model_runtime.hpp`

[Open header](../../cpp/include/avui/config/model_runtime.hpp)

- `avui::config::ModelConstructionError` — class (stable)
- `avui::config::RuntimeModelGraph` — class (stable)
- `avui::config::instantiate_model_graph` — function (stable)

## `avui/config/persistence_runtime.hpp`

[Open header](../../cpp/include/avui/config/persistence_runtime.hpp)

- `avui::WidgetRegistry` — class (stable)
- `avui::config::AgentSessionRestore` — struct (stable)
- `avui::config::ResolvedPersistenceField` — struct (stable)
- `avui::config::RuntimePersistenceDeclarations` — class (stable)
- `avui::config::RuntimePersistenceError` — class (stable)
- `avui::config::RuntimeRestoreState` — struct (stable)
- `avui::config::WidgetStateRestorePolicy` — struct (stable)
- `avui::config::prepare_agent_session_restore` — function (stable)
- `avui::config::prepare_runtime_restore` — function (stable)
- `avui::config::resolve_persistence_declarations` — function (stable)

## `avui/config/provider_runtime.hpp`

[Open header](../../cpp/include/avui/config/provider_runtime.hpp)

- `avui::config::ProviderConstructionError` — class (stable)
- `avui::config::RuntimeProviderGraph` — class (stable)
- `avui::config::RuntimeProviderServices` — struct (stable)
- `avui::config::instantiate_provider_graph` — function (stable)
- `avui::events::ChannelHub` — class (stable)
- `avui::tags::TypeRegistry` — class (stable)

## `avui/config/reload.hpp`

[Open header](../../cpp/include/avui/config/reload.hpp)

- `avui::config::RawReloadChange` — struct (stable)
- `avui::config::ReloadAllowance` — struct (stable)
- `avui::config::ReloadCancelledError` — class (stable)
- `avui::config::ReloadCandidate` — struct (stable)
- `avui::config::ReloadChange` — struct (stable)
- `avui::config::ReloadClassification` — enum (stable)
- `avui::config::ReloadDeniedError` — class (stable)
- `avui::config::ReloadDiagnostic` — struct (stable)
- `avui::config::ReloadHooks` — struct (stable)
- `avui::config::ReloadPlan` — struct (stable)
- `avui::config::ReloadTarget` — struct (stable)
- `avui::config::ReloadTransactionError` — class (stable)
- `avui::config::ReloadValidationError` — class (stable)
- `avui::config::classify_reload_change` — function (stable)
- `avui::config::diff_canonical_documents` — function (stable)
- `avui::config::evaluate_reload_plan` — function (stable)
- `avui::config::execute_reload_plan` — function (stable)
- `avui::config::kMaxReloadChangeEntries` — value (stable)
- `avui::config::kMaxReloadDetailScalars` — value (stable)
- `avui::config::kMaxReloadDiagnostics` — value (stable)
- `avui::config::kMaxReloadPathBytes` — value (stable)
- `avui::config::reload_classification_name` — function (stable)
- `avui::config::reload_from_candidate` — function (stable)

## `avui/config/reload_control_binding.hpp`

[Open header](../../cpp/include/avui/config/reload_control_binding.hpp)

- `avui::config::make_control_reload_executor` — function (stable)
- `avui::config::make_control_reload_previewer` — function (stable)
- `avui::config::revalidate_reload_document` — function (stable)

## `avui/config/repl_adapter_plugins.hpp`

[Open header](../../cpp/include/avui/config/repl_adapter_plugins.hpp)

- `avui::config::NativeReplAdapterPluginEntrypoint` — alias (stable)
- `avui::config::ReplAdapterDescriptor` — struct (stable)
- `avui::config::ReplAdapterDiagnostic` — struct (stable)
- `avui::config::ReplAdapterDiscoveryOptions` — struct (stable)
- `avui::config::ReplAdapterDiscoveryReport` — struct (stable)
- `avui::config::ReplAdapterFactory` — alias (stable)
- `avui::config::ReplAdapterKind` — enum (stable)
- `avui::config::ReplAdapterOrigin` — struct (stable)
- `avui::config::ReplAdapterPackageCatalog` — class (stable)
- `avui::config::ReplAdapterPackageEntrypoint` — alias (stable)
- `avui::config::ReplAdapterPackageRegistration` — struct (stable)
- `avui::config::ReplAdapterPluginLoader` — class (stable)
- `avui::config::ReplAdapterPluginRegistrar` — class (stable)
- `avui::config::ReplAdapterRegistration` — struct (stable)
- `avui::config::ReplAdapterRegistrationResult` — struct (stable)
- `avui::config::ReplAdapterRegistry` — class (stable)
- `avui::config::ReplAdapterValue` — alias (stable)
- `avui::config::ReplCompletionAdapter` — alias (stable)
- `avui::config::ReplEventStreamAdapter` — alias (stable)
- `avui::config::ReplHistoryImportAdapter` — alias (stable)
- `avui::config::ReplLineEditingBridge` — alias (stable)
- `avui::config::kMaxReplAdapterManifestBytes` — value (stable)
- `avui::config::kMaxReplAdapterPluginAdapters` — value (stable)
- `avui::config::kMaxReplAdapterPluginManifests` — value (stable)
- `avui::config::kMaxReplAdapterPluginRoots` — value (stable)
- `avui::config::kMaxReplAdapters` — value (stable)
- `avui::config::kNativeReplAdapterPluginEntrypoint` — value (stable)
- `avui::config::kReplAdapterPluginSchema` — value (stable)
- `avui::config::kReplAdapterPluginSuffix` — value (stable)
- `avui::config::repl_adapter_kind_from_string` — function (stable)
- `avui::config::to_string` — function (stable)

## `avui/config/runtime.hpp`

[Open header](../../cpp/include/avui/config/runtime.hpp)

- `avui::config::RuntimeConstructionError` — class (stable)
- `avui::config::RuntimeView` — struct (stable)
- `avui::config::RuntimeWidgetForest` — class (stable)
- `avui::config::RuntimeWidgetServices` — struct (stable)
- `avui::config::instantiate_widget_forest` — function (stable)
- `avui::data::ModelRegistry` — class (stable)

## `avui/config/runtime_host.hpp`

[Open header](../../cpp/include/avui/config/runtime_host.hpp)

- `avui::WidgetRegistry` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::commands::CommandRegistry` — class (stable)
- `avui::config::DeclarativeRuntimeHost` — class (stable)
- `avui::config::RuntimeBindingGraph` — class (stable)
- `avui::config::RuntimeCommandGraph` — class (stable)
- `avui::config::RuntimeHostConfig` — struct (stable)
- `avui::config::RuntimeHostError` — class (stable)
- `avui::config::RuntimeModelGraph` — class (stable)
- `avui::config::RuntimeProviderGraph` — class (stable)
- `avui::config::RuntimeTransformGraph` — class (stable)
- `avui::config::RuntimeWidgetForest` — class (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::ControlDispatcher` — class (stable)
- `avui::control::SessionRegistry` — class (stable)
- `avui::data::ModelRegistry` — class (stable)
- `avui::focus::FocusManager` — class (stable)
- `avui::render::FramePipeline` — class (stable)
- `avui::style::StyleEngine` — class (stable)
- `avui::tags::SelectionManager` — class (stable)
- `avui::widgets::AgentCompletionRegistry` — class (stable)
- `avui::widgets::AgentTaskActionService` — class (stable)
- `avui::widgets::ApprovalPreviewService` — class (stable)
- `avui::widgets::CanvasRendererRegistry` — class (stable)
- `avui::widgets::ClipboardService` — class (stable)
- `avui::widgets::ComposerExternalEditorService` — class (stable)
- `avui::widgets::DiffReviewActionService` — class (stable)
- `avui::widgets::ItemRendererRegistry` — class (stable)
- `avui::widgets::ModalConfirmationService` — class (stable)
- `avui::widgets::PromptTemplateRegistry` — class (stable)
- `avui::widgets::TextValidatorRegistry` — class (stable)
- `avui::widgets::ToolActionService` — class (stable)

## `avui/config/schema.hpp`

[Open header](../../cpp/include/avui/config/schema.hpp)

- `avui::config::StructuralValidationOptions` — struct (stable)
- `avui::config::app_schema_document` — function (stable)
- `avui::config::app_schema_json` — function (stable)
- `avui::config::lint_catalog_document` — function (stable)
- `avui::config::lint_catalog_json` — function (stable)
- `avui::config::load_structurally_validated_app` — function (stable)
- `avui::config::profile_matrix_document` — function (stable)
- `avui::config::profile_matrix_json` — function (stable)
- `avui::config::validate_app_structure` — function (stable)
- `avui::config::validate_schema_fragment` — function (stable)

## `avui/config/source.hpp`

[Open header](../../cpp/include/avui/config/source.hpp)

- `avui::config::Diagnostic` — struct (stable)
- `avui::config::DiagnosticSeverity` — enum (stable)
- `avui::config::SourceDocument` — struct (stable)
- `avui::config::SourceLimits` — struct (stable)
- `avui::config::SourceLocation` — struct (stable)
- `avui::config::SourceResult` — struct (stable)
- `avui::config::kAppSchema` — value (stable)
- `avui::config::load_app_source` — function (stable)
- `avui::config::load_data_source` — function (stable)
- `avui::config::parse_app_source` — function (stable)
- `avui::config::parse_data_source` — function (stable)
- `avui::config::to_string` — function (stable)

## `avui/config/theme_runtime.hpp`

[Open header](../../cpp/include/avui/config/theme_runtime.hpp)

- `avui::config::ThemeFileWatcher` — class (stable)
- `avui::config::ThemeLoadOptions` — struct (stable)
- `avui::config::ThemeLoadResult` — struct (stable)
- `avui::config::compile_theme_document` — function (stable)
- `avui::config::load_theme_file` — function (stable)

## `avui/config/transform_runtime.hpp`

[Open header](../../cpp/include/avui/config/transform_runtime.hpp)

- `avui::config::RuntimeTransformGraph` — class (stable)
- `avui::config::TransformConstructionError` — class (stable)
- `avui::config::instantiate_transform_graph` — function (stable)

## `avui/config/validation.hpp`

[Open header](../../cpp/include/avui/config/validation.hpp)

- `avui::WidgetRegistry` — class (stable)
- `avui::config::ConstructionPlan` — struct (stable)
- `avui::config::ConstructionPlanOptions` — struct (stable)
- `avui::config::ConstructionResult` — struct (stable)
- `avui::config::DeclarativeCatalog` — struct (stable)
- `avui::config::RegistryValidationOptions` — struct (stable)
- `avui::config::SecurityClassification` — struct (stable)
- `avui::config::SecurityValidationOptions` — struct (stable)
- `avui::config::SemanticValidationOptions` — struct (stable)
- `avui::config::TrustStance` — enum (stable)
- `avui::config::build_app_construction_plan` — function (stable)
- `avui::config::classify_app_security` — function (stable)
- `avui::config::core_declarative_catalog` — function (stable)
- `avui::config::declarative_catalog` — function (stable)
- `avui::config::load_fully_validated_app` — function (stable)
- `avui::config::load_resolved_app` — function (stable)
- `avui::config::load_security_validated_app` — function (stable)
- `avui::config::load_semantically_validated_app` — function (stable)
- `avui::config::plugin_path_world_writable` — function (stable)
- `avui::config::to_string` — function (stable)
- `avui::config::validate_app_references` — function (stable)
- `avui::config::validate_app_registry` — function (stable)
- `avui::config::validate_app_security` — function (stable)
- `avui::config::validate_app_semantics` — function (stable)
- `avui::data::ProviderRegistry` — class (stable)

## `avui/control/adapter_host.hpp`

[Open header](../../cpp/include/avui/control/adapter_host.hpp)

- `avui::Queue` — class (provisional)
- `avui::Scheduler` — class (provisional)
- `avui::control::AdapterDescriptor` — struct (provisional)
- `avui::control::AdapterHost` — class (provisional)
- `avui::control::AdapterHostError` — class (provisional)
- `avui::control::AdapterHostLimits` — struct (provisional)
- `avui::control::AdapterHostSnapshot` — struct (provisional)
- `avui::control::AdapterLifecycleRecord` — struct (provisional)
- `avui::control::AdapterSessionApi` — class (provisional)
- `avui::control::AdapterSessionView` — struct (provisional)
- `avui::control::ApprovalRegistry` — class (provisional)
- `avui::control::AuditLog` — class (provisional)
- `avui::control::ControlAdapter` — class (provisional)
- `avui::control::detail::AdapterHostShared` — struct (internal)
- `avui::control::kDefaultAdapterRequestWindowLimit` — value (provisional)
- `avui::control::kDefaultAdapterRequestWindowMs` — value (provisional)
- `avui::control::kDefaultMaxAdapterSessions` — value (provisional)
- `avui::control::kDefaultMaxAdapterSubscriptions` — value (provisional)
- `avui::control::kMaximumAdapterLifecycleRecords` — value (provisional)

## `avui/control/approval.hpp`

[Open header](../../cpp/include/avui/control/approval.hpp)

- `avui::control::ApprovalError` — class (stable)
- `avui::control::ApprovalOrigin` — struct (stable)
- `avui::control::ApprovalOriginKind` — enum (stable)
- `avui::control::ApprovalRecord` — struct (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::ApprovalRegistryOptions` — struct (stable)
- `avui::control::ApprovalRequest` — struct (stable)
- `avui::control::ApprovalRisk` — enum (stable)
- `avui::control::ApprovalScope` — enum (stable)
- `avui::control::ApprovalState` — enum (stable)
- `avui::control::ApprovalVerdict` — enum (stable)
- `avui::control::ApprovalVia` — enum (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::RememberedPolicyRegistry` — class (stable)
- `avui::control::kDefaultApprovalTimeoutMs` — value (stable)
- `avui::control::kMaximumApprovalTimeoutMs` — value (stable)
- `avui::control::kMaximumPendingApprovals` — value (stable)
- `avui::control::kMaximumRetainedApprovals` — value (stable)
- `avui::control::kMinimumApprovalTimeoutMs` — value (stable)
- `avui::control::to_string` — function (stable)

## `avui/control/audit.hpp`

[Open header](../../cpp/include/avui/control/audit.hpp)

- `avui::control::AuditCapabilityCheck` — struct (stable)
- `avui::control::AuditClientIdentity` — struct (stable)
- `avui::control::AuditCorrelation` — struct (stable)
- `avui::control::AuditEntry` — struct (stable)
- `avui::control::AuditError` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::AuditLogOptions` — struct (stable)
- `avui::control::AuditRecord` — struct (stable)
- `avui::control::AuditRecordSink` — alias (stable)
- `avui::control::audit_record_from_json` — function (stable)
- `avui::control::internal_audit_identity` — function (stable)
- `avui::control::kAuditSchema` — value (stable)
- `avui::control::kDefaultMaximumAuditBytes` — value (stable)
- `avui::control::kDefaultMaximumAuditRecords` — value (stable)
- `avui::control::kMinimumMaximumAuditBytes` — value (stable)

## `avui/control/capability_profile.hpp`

[Open header](../../cpp/include/avui/control/capability_profile.hpp)

- `avui::control::AhpCapabilities` — struct (stable)
- `avui::control::CapabilityDeviation` — struct (stable)
- `avui::control::CapabilityLimits` — struct (stable)
- `avui::control::CapabilityProfileError` — class (stable)
- `avui::control::ControlPlaneCapabilities` — struct (stable)
- `avui::control::ImplementationCapabilityProfile` — struct (stable)
- `avui::control::ImplementationIdentity` — struct (stable)
- `avui::control::McpCapabilities` — struct (stable)
- `avui::control::bind_config_reload_executor` — function (stable)
- `avui::control::config_reload_executor_bound` — function (stable)
- `avui::control::control_grants` — function (stable)
- `avui::control::control_operations` — function (stable)
- `avui::control::current_implementation_capability_profile` — function (stable)
- `avui::control::current_implementation_capability_profile_v2` — function (stable)
- `avui::control::kCapabilityProfile` — value (stable)
- `avui::control::kControlEnvelope` — value (stable)
- `avui::control::kDefaultMaxEnvelopeBytes` — value (stable)
- `avui::control::kDefaultMaximumTimeoutMs` — value (stable)
- `avui::control::kDefaultMinimumTimeoutMs` — value (stable)

## `avui/control/dispatcher.hpp`

[Open header](../../cpp/include/avui/control/dispatcher.hpp)

- `avui::Queue` — class (stable)
- `avui::Scheduler` — class (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::CapabilityPolicyEngine` — class (stable)
- `avui::control::ControlDispatcher` — class (stable)
- `avui::control::ControlDispatcherCounters` — struct (stable)
- `avui::control::ControlObjectResolver` — class (stable)
- `avui::control::ControlOutcome` — struct (stable)
- `avui::control::SessionRegistry` — class (stable)
- `avui::control::StructuredControlError` — struct (stable)

## `avui/control/envelope.hpp`

[Open header](../../cpp/include/avui/control/envelope.hpp)

- `avui::control::ControlEnvelope` — struct (stable)
- `avui::control::ControlEnvelopeError` — class (stable)
- `avui::control::ControlErrorCode` — enum (stable)
- `avui::control::decode_control_envelope` — function (stable)
- `avui::control::encode_control_envelope` — function (stable)
- `avui::control::to_string` — function (stable)

## `avui/control/inspector.hpp`

[Open header](../../cpp/include/avui/control/inspector.hpp)

- `avui::Application` — class (provisional)
- `avui::Widget` — class (provisional)
- `avui::WidgetTree` — class (provisional)
- `avui::control::ApprovalRegistry` — class (provisional)
- `avui::control::AuditLog` — class (provisional)
- `avui::control::AuditRecord` — struct (provisional)
- `avui::control::BindingViewEntry` — struct (provisional)
- `avui::control::ControlDispatcherCounters` — struct (provisional)
- `avui::control::DevInspectorModel` — class (provisional)
- `avui::control::DevInspectorSources` — struct (provisional)
- `avui::control::EventViewEntry` — struct (provisional)
- `avui::control::FocusViewEntry` — struct (provisional)
- `avui::control::HitTestSelection` — struct (provisional)
- `avui::control::InspectorError` — class (provisional)
- `avui::control::InspectorSnapshot` — struct (provisional)
- `avui::control::InvalidationViewEntry` — struct (provisional)
- `avui::control::LayoutViewEntry` — struct (provisional)
- `avui::control::LayoutWhy` — struct (provisional)
- `avui::control::OversightRecord` — struct (provisional)
- `avui::control::ProviderViewEntry` — struct (provisional)
- `avui::control::SessionOversightEntry` — struct (provisional)
- `avui::control::SessionRegistry` — class (provisional)
- `avui::control::StyleViewEntry` — struct (provisional)
- `avui::control::StyleWhy` — struct (provisional)
- `avui::control::StyleWhyStep` — struct (provisional)
- `avui::control::TagViewEntry` — struct (provisional)
- `avui::control::TreeNodeEntry` — struct (provisional)
- `avui::control::inspector_summary` — function (provisional)
- `avui::control::kInspectorSchema` — value (provisional)
- `avui::control::kMaxInspectorBindingEntries` — value (provisional)
- `avui::control::kMaxInspectorEventEntries` — value (provisional)
- `avui::control::kMaxInspectorFocusNodes` — value (provisional)
- `avui::control::kMaxInspectorInvalidationEntries` — value (provisional)
- `avui::control::kMaxInspectorLayoutRecords` — value (provisional)
- `avui::control::kMaxInspectorOversightRecords` — value (provisional)
- `avui::control::kMaxInspectorPrecedenceSteps` — value (provisional)
- `avui::control::kMaxInspectorProviderEntries` — value (provisional)
- `avui::control::kMaxInspectorQueryLength` — value (provisional)
- `avui::control::kMaxInspectorSessions` — value (provisional)
- `avui::control::kMaxInspectorTagEntries` — value (provisional)
- `avui::control::kMaxInspectorTelemetryLabelBytes` — value (provisional)
- `avui::control::kMaxInspectorTelemetryLabels` — value (provisional)
- `avui::control::kMaxInspectorTreeNodes` — value (provisional)
- `avui::data::BindingEngine` — class (provisional)
- `avui::data::ModelRegistry` — class (provisional)
- `avui::data::ProviderManager` — class (provisional)
- `avui::observability::ObservabilitySession` — class (provisional)
- `avui::observability::TagTelemetryEngine` — class (provisional)
- `avui::runtime::RuntimeDiagnostics` — class (provisional)
- `avui::tags::Matcher` — class (provisional)
- `avui::tags::TagIndex` — class (provisional)

## `avui/control/operation_catalog.hpp`

[Open header](../../cpp/include/avui/control/operation_catalog.hpp)

- `avui::control::CancellationMode` — enum (stable)
- `avui::control::CapabilityMode` — enum (stable)
- `avui::control::OperationCatalog` — class (stable)
- `avui::control::OperationCatalogError` — class (stable)
- `avui::control::OperationDescriptor` — struct (stable)
- `avui::control::SideEffectLevel` — enum (stable)
- `avui::control::TimeoutPolicy` — struct (stable)
- `avui::control::kOperationCatalogSchema` — value (stable)
- `avui::control::operation_catalog` — function (stable)
- `avui::control::to_string` — function (stable)

## `avui/control/policy.hpp`

[Open header](../../cpp/include/avui/control/policy.hpp)

- `avui::control::ApprovalTimeoutRule` — struct (stable)
- `avui::control::ApprovalTimeoutRules` — alias (stable)
- `avui::control::CapabilityPolicyDecision` — struct (stable)
- `avui::control::CapabilityPolicyEngine` — class (stable)
- `avui::control::CapabilityPolicyRequest` — struct (stable)
- `avui::control::CapabilityPolicyVerdict` — enum (stable)
- `avui::control::to_string` — function (stable)

## `avui/control/recording.hpp`

[Open header](../../cpp/include/avui/control/recording.hpp)

- `avui::control::AhpRecordEntry` — struct (provisional)
- `avui::control::ApprovalRecordEntry` — struct (provisional)
- `avui::control::EnvelopeRecord` — struct (provisional)
- `avui::control::LoadedProtocolRecording` — struct (provisional)
- `avui::control::ProtocolRecordHeader` — struct (provisional)
- `avui::control::ProtocolRecorder` — class (provisional)
- `avui::control::ProtocolRecordingError` — class (provisional)
- `avui::control::ProtocolReplayReport` — struct (provisional)
- `avui::control::ReplayHooks` — struct (provisional)
- `avui::control::decode_protocol_recording` — function (provisional)
- `avui::control::kAbsoluteMaxProtocolRecordBytes` — value (provisional)
- `avui::control::kDefaultMaxProtocolRecordBytes` — value (provisional)
- `avui::control::kMinimumMaxProtocolRecordBytes` — value (provisional)
- `avui::control::kProtocolRecordSchema` — value (provisional)
- `avui::control::kProtocolReplaySchema` — value (provisional)
- `avui::control::kReplayDiverged` — value (provisional)
- `avui::control::kReplayInvalid` — value (provisional)
- `avui::control::kReplayVerified` — value (provisional)
- `avui::control::load_protocol_recording` — function (provisional)
- `avui::control::replay_protocol` — function (provisional)
- `avui::control::replay_protocol_file` — function (provisional)

## `avui/control/reload_client.hpp`

[Open header](../../cpp/include/avui/control/reload_client.hpp)

- `avui::control::ConfigReloadClientOptions` — struct (stable)
- `avui::control::ConfigReloadClientRequest` — struct (stable)
- `avui::control::ConfigReloadClientResult` — struct (stable)
- `avui::control::ConfigReloadClientStep` — enum (stable)
- `avui::control::ConfigReloadTransport` — class (stable)
- `avui::control::ConfigReloadTransportError` — class (stable)
- `avui::control::build_config_reload_request` — function (stable)
- `avui::control::frame_config_reload_request` — function (stable)
- `avui::control::reload_via_endpoint` — function (stable)
- `avui::control::to_string` — function (stable)
- `avui::control::validate_config_reload_result` — function (stable)

## `avui/control/reload_operation.hpp`

[Open header](../../cpp/include/avui/control/reload_operation.hpp)

- `avui::Queue` — class (stable)
- `avui::Scheduler` — class (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::ConfigReloadAllowance` — struct (stable)
- `avui::control::ConfigReloadArguments` — struct (stable)
- `avui::control::ConfigReloadAuthority` — enum (stable)
- `avui::control::ConfigReloadAuthorizer` — alias (stable)
- `avui::control::ConfigReloadEnvelope` — struct (stable)
- `avui::control::ConfigReloadError` — struct (stable)
- `avui::control::ConfigReloadExecutor` — alias (stable)
- `avui::control::ConfigReloadHooks` — struct (stable)
- `avui::control::ConfigReloadOutcome` — class (stable)
- `avui::control::ConfigReloadPreviewer` — alias (stable)
- `avui::control::ConfigReloadService` — class (stable)
- `avui::control::ConfigReloadServiceCounters` — struct (stable)
- `avui::control::OperationCatalog` — class (stable)
- `avui::control::SessionRegistry` — class (stable)
- `avui::control::config_reload_advertisable` — function (stable)
- `avui::control::config_reload_catalog_entry` — function (stable)
- `avui::control::config_reload_document_digest` — function (stable)
- `avui::control::decode_config_reload_envelope` — function (stable)
- `avui::control::default_config_reload_authorizer` — function (stable)
- `avui::control::kConfigReloadDefaultTimeoutMs` — value (stable)
- `avui::control::kConfigReloadGrant` — value (stable)
- `avui::control::kConfigReloadMaxChangeEntries` — value (stable)
- `avui::control::kConfigReloadMaxDiagnostics` — value (stable)
- `avui::control::kConfigReloadMaxDocumentDepth` — value (stable)
- `avui::control::kConfigReloadMaxEnvelopeBytes` — value (stable)
- `avui::control::kConfigReloadMaxPathBytes` — value (stable)
- `avui::control::kConfigReloadMaximumTimeoutMs` — value (stable)
- `avui::control::kConfigReloadMethod` — value (stable)
- `avui::control::kConfigReloadMinimumTimeoutMs` — value (stable)
- `avui::control::kConfigReloadResultSchema` — value (stable)
- `avui::control::parse_config_reload_arguments` — function (stable)
- `avui::control::validate_config_reload_document` — function (stable)

## `avui/control/remembered_policy.hpp`

[Open header](../../cpp/include/avui/control/remembered_policy.hpp)

- `avui::control::RememberedPolicyDecision` — struct (stable)
- `avui::control::RememberedPolicyError` — class (stable)
- `avui::control::RememberedPolicyOptions` — struct (stable)
- `avui::control::RememberedPolicyRegistry` — class (stable)
- `avui::control::kDefaultRememberedPolicyTtlMs` — value (stable)
- `avui::control::kMaximumRememberedPolicyDecisions` — value (stable)
- `avui::control::kMaximumRememberedPolicyTtlMs` — value (stable)
- `avui::control::kMinimumRememberedPolicyTtlMs` — value (stable)
- `avui::control::remembered_policy_grant_from_string` — function (stable)

## `avui/control/runtime_objects.hpp`

[Open header](../../cpp/include/avui/control/runtime_objects.hpp)

- `avui::Application` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::commands::CommandRegistry` — class (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::BindingResult` — struct (stable)
- `avui::control::CommandInvocationAdmission` — struct (stable)
- `avui::control::CommandInvocationResult` — struct (stable)
- `avui::control::CommandInvocationStart` — struct (stable)
- `avui::control::ControlObjectResolver` — class (stable)
- `avui::control::ControlObjectResolverError` — class (stable)
- `avui::control::FocusSetResult` — struct (stable)
- `avui::control::InputResult` — struct (stable)
- `avui::control::InspectionReport` — struct (stable)
- `avui::control::LifecycleResult` — struct (stable)
- `avui::control::ObjectState` — struct (stable)
- `avui::control::PropertySetResult` — struct (stable)
- `avui::control::ProviderResult` — struct (stable)
- `avui::control::RuntimeControlObjectResolver` — class (stable)
- `avui::control::RuntimeControlObjectSources` — struct (stable)
- `avui::control::RuntimeSnapshotRecord` — struct (stable)
- `avui::control::ScrollResult` — struct (stable)
- `avui::control::SelectionResult` — struct (stable)
- `avui::control::SessionRegistry` — class (stable)
- `avui::control::WatchSnapshot` — struct (stable)
- `avui::control::validate_input_events` — function (stable)
- `avui::data::BindingEngine` — class (stable)
- `avui::data::ModelRegistry` — class (stable)
- `avui::data::ProviderManager` — class (stable)
- `avui::tags::SelectionManager` — class (stable)
- `avui::tags::TagIndex` — class (stable)

## `avui/control/session.hpp`

[Open header](../../cpp/include/avui/control/session.hpp)

- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::control::AuthorizationResult` — enum (stable)
- `avui::control::CapabilityGrant` — struct (stable)
- `avui::control::ClientIdentity` — struct (stable)
- `avui::control::GrantId` — enum (stable)
- `avui::control::IssuedCapabilityToken` — struct (stable)
- `avui::control::SessionActivation` — struct (stable)
- `avui::control::SessionAdapter` — enum (stable)
- `avui::control::SessionCleanupError` — class (stable)
- `avui::control::SessionCleanupHooks` — struct (stable)
- `avui::control::SessionError` — class (stable)
- `avui::control::SessionRecord` — struct (stable)
- `avui::control::SessionRegistry` — class (stable)
- `avui::control::SessionState` — enum (stable)
- `avui::control::kDefaultCapabilityTokenTtlMs` — value (stable)
- `avui::control::kDefaultSessionTimeoutMs` — value (stable)
- `avui::control::kMaximumCapabilityTokenTtlMs` — value (stable)
- `avui::control::kMaximumControlSessions` — value (stable)
- `avui::control::kMinimumCapabilityTokenTtlMs` — value (stable)
- `avui::control::to_string` — function (stable)

## `avui/control/snapshot_service.hpp`

[Open header](../../cpp/include/avui/control/snapshot_service.hpp)

- `avui::Queue` — class (stable)
- `avui::ThreadExecutor` — class (stable)
- `avui::control::SnapshotControlHooks` — struct (stable)
- `avui::control::SnapshotControlService` — class (stable)
- `avui::control::SnapshotOperationResult` — struct (stable)
- `avui::control::SnapshotReference` — struct (stable)
- `avui::control::SnapshotRestoreResult` — struct (stable)
- `avui::control::SnapshotStart` — struct (stable)
- `avui::persistence::SnapshotStore` — class (stable)

## `avui/core/address.hpp`

[Open header](../../cpp/include/avui/core/address.hpp)

- `avui::Address` — struct (stable)
- `avui::AddressError` — class (stable)
- `avui::canonicalize` — function (stable)
- `avui::decode_segment` — function (stable)
- `avui::encode_segment` — function (stable)
- `avui::parse` — function (stable)
- `avui::to_string` — function (stable)
- `avui::validate` — function (stable)

## `avui/core/error.hpp`

[Open header](../../cpp/include/avui/core/error.hpp)

- `avui::Error` — class (stable)
- `avui::ErrorCategory` — enum (stable)
- `avui::ErrorCause` — struct (stable)
- `avui::ErrorConfigSource` — struct (stable)
- `avui::ErrorSanitization` — struct (stable)
- `avui::ErrorScope` — enum (stable)
- `avui::error_category_from_string` — function (stable)
- `avui::error_category_name` — function (stable)
- `avui::error_scope_abi_category` — function (stable)
- `avui::error_scope_from_string` — function (stable)
- `avui::error_scope_name` — function (stable)

## `avui/core/geometry.hpp`

[Open header](../../cpp/include/avui/core/geometry.hpp)

- `avui::Point` — struct (stable)
- `avui::Rect` — struct (stable)
- `avui::Size` — struct (stable)
- `avui::operator!=` — function (stable)
- `avui::operator==` — function (stable)

## `avui/core/persistence.hpp`

[Open header](../../cpp/include/avui/core/persistence.hpp)

- `avui::PersistenceField` — struct (stable)
- `avui::Sensitivity` — enum (stable)
- `avui::WidgetPersistedField` — struct (stable)
- `avui::WidgetStatePhase` — enum (stable)
- `avui::to_string` — function (stable)

## `avui/core/state.hpp`

[Open header](../../cpp/include/avui/core/state.hpp)

- `avui::Availability` — enum (stable)
- `avui::Enablement` — enum (stable)
- `avui::Focus` — enum (stable)
- `avui::Lifecycle` — enum (stable)
- `avui::Visibility` — enum (stable)
- `avui::to_string` — function (stable)

## `avui/data/backpressure.hpp`

[Open header](../../cpp/include/avui/data/backpressure.hpp)

- `avui::data::BindingOverflow` — enum (stable)
- `avui::data::BindingPush` — enum (stable)
- `avui::data::BindingQueue` — class (stable)
- `avui::data::BindingQueueConfig` — struct (stable)
- `avui::data::LineBatcher` — class (stable)
- `avui::data::UpdateMode` — enum (stable)
- `avui::data::binding_overflow_from_string` — function (stable)
- `avui::data::update_mode_from_string` — function (stable)

## `avui/data/binding.hpp`

[Open header](../../cpp/include/avui/data/binding.hpp)

- `avui::Application` — class (stable)
- `avui::DataWidget` — class (stable)
- `avui::Queue` — class (stable)
- `avui::Scope` — class (stable)
- `avui::Widget` — class (stable)
- `avui::data::Binding` — class (stable)
- `avui::data::BindingContext` — struct (stable)
- `avui::data::BindingDeclaration` — struct (stable)
- `avui::data::BindingDirection` — enum (stable)
- `avui::data::BindingEngine` — class (stable)
- `avui::data::BindingError` — class (stable)
- `avui::data::BindingErrorRecord` — struct (stable)
- `avui::data::BindingRef` — struct (stable)
- `avui::data::BindingServices` — struct (stable)
- `avui::data::CompiledTransform` — struct (stable)
- `avui::data::ErrorPolicy` — enum (stable)
- `avui::data::NullPolicy` — enum (stable)
- `avui::data::PropertyAdapter` — struct (stable)
- `avui::data::Provider` — class (stable)
- `avui::data::ProviderManager` — class (stable)
- `avui::data::ResolvedBinding` — struct (stable)
- `avui::data::SourceLocation` — struct (stable)
- `avui::data::WidgetBindingRegistry` — class (stable)
- `avui::data::binding_direction_from_string` — function (stable)
- `avui::data::error_policy_from_string` — function (stable)
- `avui::data::identity_to_json` — function (stable)
- `avui::data::json_to_bool` — function (stable)
- `avui::data::json_to_double` — function (stable)
- `avui::data::json_to_int64` — function (stable)
- `avui::data::json_to_string` — function (stable)
- `avui::data::kBindingPumpRecoveryMs` — value (stable)
- `avui::data::make_property_adapter` — function (stable)
- `avui::data::null_policy_from_string` — function (stable)
- `avui::data::parse_binding_ref` — function (stable)
- `avui::data::resolve_binding` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/buffers.hpp`

[Open header](../../cpp/include/avui/data/buffers.hpp)

- `avui::data::BufferedRecord` — struct (stable)
- `avui::data::EvictionPolicy` — enum (stable)
- `avui::data::IngestResult` — enum (stable)
- `avui::data::RecordBuffer` — class (stable)
- `avui::data::eviction_policy_from_string` — function (stable)
- `avui::data::is_summary_marker` — function (stable)
- `avui::data::make_summary_marker` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/command.hpp`

[Open header](../../cpp/include/avui/data/command.hpp)

- `avui::data::CommandProvider` — class (stable)
- `avui::data::CommandSpec` — struct (stable)
- `avui::data::CommandStreamCounters` — struct (stable)
- `avui::data::CommandStreamProvider` — class (stable)
- `avui::data::ExecFn` — alias (stable)
- `avui::data::OverlapCounters` — struct (stable)
- `avui::data::ShellWarningSink` — alias (stable)
- `avui::data::StreamShared` — struct (stable)
- `avui::data::SystemMetric` — enum (stable)
- `avui::data::SystemProvider` — class (stable)
- `avui::data::SystemSpec` — struct (stable)
- `avui::data::system_metric_from_string` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/exec.hpp`

[Open header](../../cpp/include/avui/data/exec.hpp)

- `avui::data::ExecOutcome` — enum (stable)
- `avui::data::ExecResult` — struct (stable)
- `avui::data::ExecSpec` — struct (stable)
- `avui::data::OutputChunkSink` — alias (stable)
- `avui::data::ProcessCancellation` — class (stable)
- `avui::data::SandboxHookRegistry` — class (stable)
- `avui::data::StderrDisposition` — enum (stable)
- `avui::data::StderrLogSink` — alias (stable)
- `avui::data::TokenizeError` — struct (stable)
- `avui::data::run_process` — function (stable)
- `avui::data::shlex_quote` — function (stable)
- `avui::data::shlex_split` — function (stable)
- `avui::data::stderr_disposition_from_string` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/freshness.hpp`

[Open header](../../cpp/include/avui/data/freshness.hpp)

- `avui::data::FreshnessAttachment` — class (stable)
- `avui::data::FreshnessEvaluation` — struct (stable)
- `avui::data::evaluate_freshness` — function (stable)
- `avui::data::presentation_for_evaluation` — function (stable)

## `avui/data/manager.hpp`

[Open header](../../cpp/include/avui/data/manager.hpp)

- `avui::data::ProviderManager` — class (stable)
- `avui::data::ProviderManagerCounters` — struct (stable)
- `avui::data::SampleDisposition` — enum (stable)
- `avui::data::kProviderFanoutRecoveryMs` — value (stable)
- `avui::data::kProviderOrderedFanoutBatch` — value (stable)
- `avui::data::kProviderOrderedFanoutCapacity` — value (stable)
- `avui::data::kProviderStateFanoutCapacity` — value (stable)

## `avui/data/models.hpp`

[Open header](../../cpp/include/avui/data/models.hpp)

- `avui::Application` — class (stable)
- `avui::Queue` — class (stable)
- `avui::Scheduler` — class (stable)
- `avui::data::ColumnMeta` — struct (stable)
- `avui::data::KeySource` — class (stable)
- `avui::data::KeyedListModel` — class (stable)
- `avui::data::MergeOutcome` — struct (stable)
- `avui::data::MergePolicy` — enum (stable)
- `avui::data::Model` — class (stable)
- `avui::data::ModelError` — class (stable)
- `avui::data::ModelKind` — enum (stable)
- `avui::data::ModelNotificationCounters` — struct (stable)
- `avui::data::ModelRegistry` — class (stable)
- `avui::data::ObjectModel` — class (stable)
- `avui::data::PathSegment` — struct (stable)
- `avui::data::RecordModel` — class (stable)
- `avui::data::ScalarModel` — class (stable)
- `avui::data::SelectionModel` — class (stable)
- `avui::data::StreamModel` — class (stable)
- `avui::data::TableModel` — class (stable)
- `avui::data::TreeModel` — class (stable)
- `avui::data::ValidationModel` — class (stable)
- `avui::data::json_path_get` — function (stable)
- `avui::data::json_path_set` — function (stable)
- `avui::data::json_type_matches` — function (stable)
- `avui::data::json_type_name` — function (stable)
- `avui::data::kModelNotificationRecoveryMs` — value (stable)
- `avui::data::merge_policy_from_string` — function (stable)
- `avui::data::split_path` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/parsers.hpp`

[Open header](../../cpp/include/avui/data/parsers.hpp)

- `avui::data::IncrementalParserSanitizer` — class (stable)
- `avui::data::ParseOutcome` — struct (stable)
- `avui::data::ParserError` — class (stable)
- `avui::data::ParserPipeline` — class (stable)
- `avui::data::ParserSpec` — struct (stable)
- `avui::data::RecordParser` — class (stable)
- `avui::data::decode_utf8` — function (stable)
- `avui::data::default_keep_raw` — function (stable)
- `avui::data::is_parser_kind` — function (stable)
- `avui::data::kDefaultMaxParseBytes` — value (stable)
- `avui::data::kMaxParseBytes` — value (stable)
- `avui::data::kMaxParserTabWidth` — value (stable)
- `avui::data::make_error_record` — function (stable)
- `avui::data::parse_bytes` — function (stable)
- `avui::data::parser_preserves_lexical_tabs` — function (stable)
- `avui::data::sanitize_for_parsing` — function (stable)

## `avui/data/provider.hpp`

[Open header](../../cpp/include/avui/data/provider.hpp)

- `avui::data::BackoffKind` — enum (stable)
- `avui::data::CoalesceMode` — enum (stable)
- `avui::data::OverlapPolicy` — enum (stable)
- `avui::data::PollResult` — struct (stable)
- `avui::data::Provider` — class (stable)
- `avui::data::ProviderConfig` — struct (stable)
- `avui::data::ProviderContext` — struct (stable)
- `avui::data::ProviderCounters` — struct (stable)
- `avui::data::ProviderError` — class (stable)
- `avui::data::ProviderMode` — enum (stable)
- `avui::data::ProviderRefreshResult` — struct (stable)
- `avui::data::ProviderRefreshStatus` — enum (stable)
- `avui::data::ProviderState` — enum (stable)
- `avui::data::ProviderStateChange` — struct (stable)
- `avui::data::RetryConfig` — struct (stable)
- `avui::data::json_spelling` — function (stable)
- `avui::data::legal_provider_transition` — function (stable)
- `avui::data::provider_reason::kGoodSample` — value (stable)
- `avui::data::provider_reason::kInitError` — value (stable)
- `avui::data::provider_reason::kMaxFailures` — value (stable)
- `avui::data::provider_reason::kProbe` — value (stable)
- `avui::data::provider_reason::kProbeSuccess` — value (stable)
- `avui::data::provider_reason::kReady` — value (stable)
- `avui::data::provider_reason::kRecoverableFailure` — value (stable)
- `avui::data::provider_reason::kRecovery` — value (stable)
- `avui::data::provider_reason::kRestart` — value (stable)
- `avui::data::provider_reason::kScopeCancelled` — value (stable)
- `avui::data::provider_reason::kStaleAfter` — value (stable)
- `avui::data::provider_reason::kStart` — value (stable)
- `avui::data::provider_reason::kStopRequest` — value (stable)
- `avui::data::provider_reason::kTeardownComplete` — value (stable)
- `avui::data::provider_state_from_string` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/providers.hpp`

[Open header](../../cpp/include/avui/data/providers.hpp)

- `avui::data::CallableProvider` — class (stable)
- `avui::data::CallableProviderCounters` — struct (stable)
- `avui::data::ChannelProvider` — class (stable)
- `avui::data::ChannelProviderCounters` — struct (stable)
- `avui::data::CombinedProvider` — class (stable)
- `avui::data::FileAcquisition` — struct (stable)
- `avui::data::FileMode` — enum (stable)
- `avui::data::FileProvider` — class (stable)
- `avui::data::FileProviderCounters` — struct (stable)
- `avui::data::FileSpec` — struct (stable)
- `avui::data::StaticProvider` — class (stable)
- `avui::data::TestProvider` — class (stable)
- `avui::data::TestStep` — struct (stable)
- `avui::data::TimerProvider` — class (stable)
- `avui::data::kChannelBufferCapacity` — value (stable)
- `avui::data::kChannelDrainRecords` — value (stable)
- `avui::data::kChannelFlushRecoveryMs` — value (stable)

## `avui/data/redaction.hpp`

[Open header](../../cpp/include/avui/data/redaction.hpp)

- `avui::data::ExplicitValueStreamRedactor` — class (stable)
- `avui::data::RedactionPolicy` — struct (stable)
- `avui::data::Redactor` — class (stable)

## `avui/data/regex_lite.hpp`

[Open header](../../cpp/include/avui/data/regex_lite.hpp)

- `avui::data::BudgetRegex` — class (stable)

## `avui/data/registry.hpp`

[Open header](../../cpp/include/avui/data/registry.hpp)

- `avui::data::ProviderFactoryServices` — struct (stable)
- `avui::data::ProviderRegistration` — struct (stable)
- `avui::data::ProviderRegistrationResult` — struct (stable)
- `avui::data::ProviderRegistry` — class (stable)
- `avui::data::command_spec_from_provider_config` — function (stable)
- `avui::data::make_core_provider_registry` — function (stable)
- `avui::data::valid_provider_type_name` — function (stable)

## `avui/data/sample.hpp`

[Open header](../../cpp/include/avui/data/sample.hpp)

- `avui::data::Sample` — struct (stable)
- `avui::data::SampleError` — class (stable)
- `avui::data::SampleQuality` — enum (stable)
- `avui::data::sample_quality_from_string` — function (stable)
- `avui::data::to_string` — function (stable)

## `avui/data/streaming.hpp`

[Open header](../../cpp/include/avui/data/streaming.hpp)

- `avui::data::EventStreamAdapter` — class (stable)
- `avui::data::LatePolicy` — enum (stable)
- `avui::data::LineStreamAdapter` — class (stable)
- `avui::data::StreamSequencer` — class (stable)
- `avui::data::TokenStreamAdapter` — class (stable)
- `avui::data::is_gap_marker` — function (stable)
- `avui::data::late_policy_from_string` — function (stable)
- `avui::data::make_gap_marker` — function (stable)

## `avui/data/transforms.hpp`

[Open header](../../cpp/include/avui/data/transforms.hpp)

- `avui::data::TransformCompileError` — struct (stable)
- `avui::data::TransformError` — class (stable)
- `avui::data::TransformExpression` — class (stable)
- `avui::data::TransformFn` — alias (stable)
- `avui::data::TransformGrammarLimits` — struct (stable)
- `avui::data::TransformPlacement` — enum (stable)
- `avui::data::TransformRegistry` — class (stable)
- `avui::data::TransformResult` — struct (stable)
- `avui::data::compile_transform` — function (stable)
- `avui::data::eval_transform` — function (stable)
- `avui::data::transform_function_whitelist` — function (stable)

## `avui/events/channels.hpp`

[Open header](../../cpp/include/avui/events/channels.hpp)

- `avui::events::ChannelHub` — class (stable)

## `avui/events/node.hpp`

[Open header](../../cpp/include/avui/events/node.hpp)

- `avui::events::HitResult` — struct (stable)
- `avui::events::Node` — class (stable)
- `avui::events::PointerPolicy` — enum (stable)
- `avui::events::chain_to` — function (stable)
- `avui::events::effectively_visible` — function (stable)
- `avui::events::hit_test` — function (stable)
- `avui::events::preorder` — function (stable)
- `avui::events::to_string` — function (stable)
- `avui::events::within_subtree` — function (stable)

## `avui/events/router.hpp`

[Open header](../../cpp/include/avui/events/router.hpp)

- `avui::events::EventContext` — class (stable)
- `avui::events::Router` — class (stable)

## `avui/focus/focus_manager.hpp`

[Open header](../../cpp/include/avui/focus/focus_manager.hpp)

- `avui::focus::Direction` — enum (stable)
- `avui::focus::FocusManager` — class (stable)
- `avui::focus::OutsidePressPolicy` — enum (stable)
- `avui::focus::ScopeConfig` — struct (stable)
- `avui::focus::TrapState` — enum (stable)
- `avui::focus::TrapTransition` — struct (stable)
- `avui::focus::to_string` — function (stable)

## `avui/host/client.hpp`

[Open header](../../cpp/include/avui/host/client.hpp)

- `avui::host::HostClient` — class (provisional)
- `avui::host::HostClientConfig` — struct (provisional)
- `avui::host::HostClientCounters` — struct (provisional)
- `avui::host::HostClientError` — class (provisional)
- `avui::host::HostClientExit` — struct (provisional)
- `avui::host::HostClientState` — enum (provisional)
- `avui::host::HostSpawner` — alias (provisional)
- `avui::host::HostTransport` — class (provisional)
- `avui::host::HostTransportCallbacks` — struct (provisional)
- `avui::host::to_string` — function (provisional)

## `avui/host/process.hpp`

[Open header](../../cpp/include/avui/host/process.hpp)

- `avui::host::HostChannelMode` — enum (provisional)
- `avui::host::HostProcessConfig` — struct (provisional)
- `avui::host::HostProcessError` — class (provisional)
- `avui::host::host_server_channel_from_environment` — function (provisional)
- `avui::host::kHostChannelModeEnv` — value (provisional)
- `avui::host::kHostIpcFd` — value (provisional)
- `avui::host::kHostIpcFdEnv` — value (provisional)
- `avui::host::kHostParentPidEnv` — value (provisional)
- `avui::host::kHostPeerIdEnv` — value (provisional)
- `avui::host::make_posix_host_spawner` — function (provisional)

## `avui/host/protocol.hpp`

[Open header](../../cpp/include/avui/host/protocol.hpp)

- `avui::host::HostOperationError` — struct (provisional)
- `avui::host::HostOperationResult` — struct (provisional)
- `avui::host::decode_host_heartbeat_nonce` — function (provisional)
- `avui::host::decode_host_op_outcome` — function (provisional)
- `avui::host::decode_host_op_request` — function (provisional)
- `avui::host::encode_host_op_outcome` — function (provisional)
- `avui::host::encode_host_op_request` — function (provisional)
- `avui::host::host_all_grant_capabilities` — function (provisional)
- `avui::host::host_grants_from_capabilities` — function (provisional)
- `avui::host::host_lost_error` — function (provisional)
- `avui::host::host_outcome_is_terminal` — function (provisional)
- `avui::host::kHostGrantCapabilityPrefix` — value (provisional)
- `avui::host::kHostLostErrorCategory` — value (provisional)
- `avui::host::kHostLostErrorCode` — value (provisional)
- `avui::host::kHostProtocolVersion` — value (provisional)
- `avui::host::make_host_heartbeat_frame` — function (provisional)

## `avui/host/server.hpp`

[Open header](../../cpp/include/avui/host/server.hpp)

- `avui::host::HostServer` — class (provisional)
- `avui::host::HostServerCallbacks` — struct (provisional)
- `avui::host::HostServerChannel` — class (provisional)
- `avui::host::HostServerChannelCallbacks` — struct (provisional)
- `avui::host::HostServerConfig` — struct (provisional)
- `avui::host::HostServerCounters` — struct (provisional)
- `avui::host::HostServerError` — class (provisional)
- `avui::host::HostServerState` — enum (provisional)
- `avui::host::to_string` — function (provisional)

## `avui/i18n/catalog.hpp`

[Open header](../../cpp/include/avui/i18n/catalog.hpp)

- `avui::i18n::Catalog` — class (provisional)
- `avui::i18n::CatalogChain` — class (provisional)
- `avui::i18n::I18nError` — class (provisional)
- `avui::i18n::Message` — struct (provisional)
- `avui::i18n::Placeholder` — struct (provisional)
- `avui::i18n::PlaceholderType` — enum (provisional)
- `avui::i18n::detail::TextSegment` — struct (internal)
- `avui::i18n::detail::parse_segments` — function (internal)
- `avui::i18n::parse_placeholders` — function (provisional)
- `avui::i18n::placeholder_type_from_name` — function (provisional)
- `avui::i18n::placeholder_type_name` — function (provisional)

## `avui/i18n/format.hpp`

[Open header](../../cpp/include/avui/i18n/format.hpp)

- `avui::i18n::Argument` — struct (provisional)
- `avui::i18n::FormatDiagnostic` — struct (provisional)
- `avui::i18n::FormatOptions` — struct (provisional)
- `avui::i18n::FormatResult` — struct (provisional)
- `avui::i18n::Formatter` — class (provisional)
- `avui::i18n::MessageArguments` — alias (provisional)
- `avui::i18n::format_diagnostic_kind_name` — function (provisional)

## `avui/i18n/formatting.hpp`

[Open header](../../cpp/include/avui/i18n/formatting.hpp)

- `avui::i18n::AsciiLocalization` — class (provisional)
- `avui::i18n::LocalizationService` — class (provisional)
- `avui::i18n::PluralCategory` — enum (provisional)
- `avui::i18n::ascii_fold` — function (provisional)
- `avui::i18n::ascii_number` — function (provisional)
- `avui::i18n::plural_category_from_name` — function (provisional)
- `avui::i18n::plural_category_name` — function (provisional)

## `avui/i18n/locale.hpp`

[Open header](../../cpp/include/avui/i18n/locale.hpp)

- `avui::i18n::Locale` — class (provisional)

## `avui/input/completion.hpp`

[Open header](../../cpp/include/avui/input/completion.hpp)

- `avui::input::CompletionCandidate` — struct (stable)
- `avui::input::CompletionOutcome` — struct (stable)
- `avui::input::CompletionRegistry` — class (stable)
- `avui::input::CompletionRequest` — struct (stable)
- `avui::input::CompletionResult` — struct (stable)
- `avui::input::CompletionService` — class (stable)
- `avui::input::CompletionSession` — class (stable)
- `avui::input::kCompletionDeadlineCode` — value (stable)
- `avui::input::kCompletionProviderFailedCode` — value (stable)
- `avui::input::kDefaultCompletionBudgetMs` — value (stable)
- `avui::input::kDefaultCompletionLimit` — value (stable)
- `avui::input::kMaxCompletionBudgetMs` — value (stable)
- `avui::input::kMaxCompletionDetailBytes` — value (stable)
- `avui::input::kMaxCompletionLimit` — value (stable)
- `avui::input::kMaxCompletionOwnerIdBytes` — value (stable)
- `avui::input::kMaxCompletionProviderIdBytes` — value (stable)
- `avui::input::kMaxCompletionQueryBytes` — value (stable)
- `avui::input::kMaxCompletionRequestId` — value (stable)
- `avui::input::kMaxCompletionResultCandidates` — value (stable)
- `avui::input::kMaxCompletionTextBytes` — value (stable)

## `avui/input/keys.hpp`

[Open header](../../cpp/include/avui/input/keys.hpp)

- `avui::input::KeyChord` — struct (stable)
- `avui::input::KeyError` — class (stable)
- `avui::input::is_known_key_base` — function (stable)
- `avui::input::kModifierOrder` — value (stable)
- `avui::input::make_chord` — function (stable)
- `avui::input::normalize_key_base` — function (stable)
- `avui::input::parse_key_chord` — function (stable)

## `avui/input/normalizer.hpp`

[Open header](../../cpp/include/avui/input/normalizer.hpp)

- `avui::input::InputNormalizer` — class (stable)
- `avui::input::NormalizeResult` — struct (stable)
- `avui::input::NormalizerConfig` — struct (stable)

## `avui/layout/box.hpp`

[Open header](../../cpp/include/avui/layout/box.hpp)

- `avui::layout::BoxModel` — struct (stable)
- `avui::layout::BoxRects` — struct (stable)
- `avui::layout::CollapsePresentation` — enum (stable)
- `avui::layout::CollapseTracker` — class (stable)
- `avui::layout::EdgeSizes` — struct (stable)
- `avui::layout::inset` — function (stable)
- `avui::layout::operator!=` — function (stable)
- `avui::layout::operator==` — function (stable)
- `avui::layout::resolve_box` — function (stable)

## `avui/layout/containers.hpp`

[Open header](../../cpp/include/avui/layout/containers.hpp)

- `avui::layout::DockEdge` — enum (provisional)
- `avui::layout::DockLayout` — struct (provisional)
- `avui::layout::FlexAlign` — enum (provisional)
- `avui::layout::FlexItem` — struct (provisional)
- `avui::layout::FlexJustify` — enum (provisional)
- `avui::layout::FlexLayout` — struct (provisional)
- `avui::layout::FrameLayout` — struct (provisional)
- `avui::layout::GridLayout` — struct (provisional)
- `avui::layout::GridPlacement` — struct (provisional)
- `avui::layout::OverlayLayout` — struct (provisional)
- `avui::layout::ScrollLayout` — struct (provisional)
- `avui::layout::SplitPaneLayout` — struct (provisional)
- `avui::layout::StackLayout` — struct (provisional)
- `avui::layout::ViewStackLayout` — struct (provisional)
- `avui::layout::kMaxSplitMinimum` — value (provisional)
- `avui::layout::kMaxSplitWeight` — value (provisional)
- `avui::layout::kSplitDividerExtent` — value (provisional)
- `avui::layout::operator!=` — function (provisional)
- `avui::layout::operator==` — function (provisional)
- `avui::layout::to_string` — function (provisional)

## `avui/layout/distribute.hpp`

[Open header](../../cpp/include/avui/layout/distribute.hpp)

- `avui::layout::Distribution` — struct (stable)
- `avui::layout::Track` — struct (stable)
- `avui::layout::distribute` — function (stable)
- `avui::layout::kFillWeight` — value (stable)

## `avui/layout/engine.hpp`

[Open header](../../cpp/include/avui/layout/engine.hpp)

- `avui::layout::LayoutEngine` — class (stable)
- `avui::layout::LayoutResult` — struct (stable)
- `avui::layout::OscillationDiagnostic` — struct (stable)
- `avui::layout::OscillationParticipant` — struct (stable)
- `avui::layout::PassSample` — struct (stable)
- `avui::layout::operator==` — function (stable)

## `avui/layout/fallback.hpp`

[Open header](../../cpp/include/avui/layout/fallback.hpp)

- `avui::layout::below_min_size` — function (stable)
- `avui::layout::centered_message_rect` — function (stable)
- `avui::layout::kDefaultMinSize` — value (stable)
- `avui::layout::kTooSmallMessage` — value (stable)

## `avui/layout/inspect.hpp`

[Open header](../../cpp/include/avui/layout/inspect.hpp)

- `avui::layout::LayoutRecord` — struct (stable)
- `avui::layout::LayoutRecorder` — class (stable)
- `avui::layout::to_json` — function (stable)

## `avui/layout/node.hpp`

[Open header](../../cpp/include/avui/layout/node.hpp)

- `avui::layout::Axis` — enum (stable)
- `avui::layout::InvalidationCause` — enum (stable)
- `avui::layout::LayoutContext` — struct (stable)
- `avui::layout::LayoutNode` — class (stable)
- `avui::layout::LayoutRecorder` — class (stable)
- `avui::layout::cross_axis` — function (stable)
- `avui::layout::extent_on` — function (stable)
- `avui::layout::pos_on` — function (stable)
- `avui::layout::to_string` — function (stable)

## `avui/layout/overflow.hpp`

[Open header](../../cpp/include/avui/layout/overflow.hpp)

- `avui::layout::EllipsisPlacement` — enum (stable)
- `avui::layout::OverflowDecision` — struct (stable)
- `avui::layout::OverflowPolicy` — enum (stable)
- `avui::layout::operator!=` — function (stable)
- `avui::layout::operator==` — function (stable)
- `avui::layout::overflow_policy_from_string` — function (stable)
- `avui::layout::resolve_overflow` — function (stable)
- `avui::layout::to_string` — function (stable)

## `avui/layout/units.hpp`

[Open header](../../cpp/include/avui/layout/units.hpp)

- `avui::layout::Bound` — struct (stable)
- `avui::layout::Length` — struct (stable)
- `avui::layout::LengthKind` — enum (stable)
- `avui::layout::UnitError` — class (stable)
- `avui::layout::kMaxCellsValue` — value (stable)
- `avui::layout::kMaxFrWeight` — value (stable)
- `avui::layout::kMaxPercentValue` — value (stable)
- `avui::layout::length_from_json` — function (stable)
- `avui::layout::operator!=` — function (stable)
- `avui::layout::operator==` — function (stable)
- `avui::layout::parse_length` — function (stable)
- `avui::layout::resolve_absolute` — function (stable)
- `avui::layout::resolve_bound` — function (stable)
- `avui::layout::to_json` — function (stable)
- `avui::layout::to_string` — function (stable)

## `avui/mcp/client.hpp`

[Open header](../../cpp/include/avui/mcp/client.hpp)

- `avui::mcp::ImportedPrompt` — struct (provisional)
- `avui::mcp::ImportedResource` — struct (provisional)
- `avui::mcp::ImportedTool` — struct (provisional)
- `avui::mcp::McpClientAdapter` — class (provisional)
- `avui::mcp::McpClientCore` — class (provisional)
- `avui::mcp::McpClientError` — class (provisional)
- `avui::mcp::McpClientStatus` — class (provisional)
- `avui::mcp::McpImportPolicy` — class (provisional)
- `avui::mcp::McpImportSurface` — struct (provisional)
- `avui::mcp::McpServerDescriptor` — struct (provisional)
- `avui::mcp::McpTransport` — alias (provisional)
- `avui::mcp::kImportRiskCatalog` — value (provisional)

## `avui/mcp/projection.hpp`

[Open header](../../cpp/include/avui/mcp/projection.hpp)

- `avui::mcp::CommandToolField` — struct (provisional)
- `avui::mcp::CommandToolSource` — struct (provisional)
- `avui::mcp::McpPageSlice` — alias (provisional)
- `avui::mcp::McpProjectionError` — class (provisional)
- `avui::mcp::McpPromptArgument` — struct (provisional)
- `avui::mcp::McpPromptTemplate` — struct (provisional)
- `avui::mcp::McpRegistryGeneration` — class (provisional)
- `avui::mcp::McpServerExposure` — struct (provisional)
- `avui::mcp::annotations_for` — function (provisional)
- `avui::mcp::command_tool_descriptor` — function (provisional)
- `avui::mcp::decode_page_cursor` — function (provisional)
- `avui::mcp::encode_page_cursor` — function (provisional)
- `avui::mcp::expand_prompt` — function (provisional)
- `avui::mcp::kMcpResourceClasses` — value (provisional)
- `avui::mcp::kNonToolOperations` — value (provisional)
- `avui::mcp::kOperationToolPrefix` — value (provisional)
- `avui::mcp::kToolAddressDescription` — value (provisional)
- `avui::mcp::operation_tool_descriptor` — function (provisional)
- `avui::mcp::page_slice` — function (provisional)
- `avui::mcp::prompt_descriptor` — function (provisional)
- `avui::mcp::render_result_text` — function (provisional)
- `avui::mcp::resource_descriptor` — function (provisional)
- `avui::mcp::resource_read_operation` — function (provisional)
- `avui::mcp::resource_watch_admitted` — function (provisional)
- `avui::mcp::tool_result_payload` — function (provisional)

## `avui/mcp/protocol.hpp`

[Open header](../../cpp/include/avui/mcp/protocol.hpp)

- `avui::mcp::McpLimits` — struct (provisional)
- `avui::mcp::McpProtocolError` — class (provisional)
- `avui::mcp::control_error_data` — function (provisional)
- `avui::mcp::decode_message` — function (provisional)
- `avui::mcp::decode_message_bytes` — function (provisional)
- `avui::mcp::error_from_control` — function (provisional)
- `avui::mcp::error_from_protocol_failure` — function (provisional)
- `avui::mcp::error_response` — function (provisional)
- `avui::mcp::is_notification` — function (provisional)
- `avui::mcp::kJsonRpcInternalError` — value (provisional)
- `avui::mcp::kJsonRpcInvalidParams` — value (provisional)
- `avui::mcp::kJsonRpcInvalidRequest` — value (provisional)
- `avui::mcp::kJsonRpcMethodNotFound` — value (provisional)
- `avui::mcp::kJsonRpcParseError` — value (provisional)
- `avui::mcp::kJsonRpcRequestCancelled` — value (provisional)
- `avui::mcp::kJsonRpcServerError` — value (provisional)
- `avui::mcp::kMcpBaseline` — value (provisional)
- `avui::mcp::kMcpCompat` — value (provisional)
- `avui::mcp::kMcpJsonRpcVersion` — value (provisional)
- `avui::mcp::negotiate_version` — function (provisional)
- `avui::mcp::request_id` — function (provisional)
- `avui::mcp::request_protocol_version` — function (provisional)
- `avui::mcp::result_response` — function (provisional)
- `avui::mcp::session_metadata` — function (provisional)

## `avui/mcp/server.hpp`

[Open header](../../cpp/include/avui/mcp/server.hpp)

- `avui::mcp::CancelRequest` — alias (provisional)
- `avui::mcp::CommandSourceProvider` — alias (provisional)
- `avui::mcp::GrantIssuer` — alias (provisional)
- `avui::mcp::McpServerAdapter` — class (provisional)
- `avui::mcp::McpServerCore` — class (provisional)
- `avui::mcp::McpServerError` — class (provisional)
- `avui::mcp::McpServerInfo` — struct (provisional)
- `avui::mcp::NotificationSink` — alias (provisional)
- `avui::mcp::PumpFn` — alias (provisional)
- `avui::mcp::RejectSession` — alias (provisional)

## `avui/mcp/transport.hpp`

[Open header](../../cpp/include/avui/mcp/transport.hpp)

- `avui::mcp::ClientCredentialProvider` — class (provisional)
- `avui::mcp::HttpRequestHead` — struct (provisional)
- `avui::mcp::McpConnectionView` — struct (provisional)
- `avui::mcp::McpHttpServerConfig` — struct (provisional)
- `avui::mcp::McpServerCore` — class (provisional)
- `avui::mcp::McpStdioServerTransport` — class (provisional)
- `avui::mcp::McpStreamableHttpClientTransport` — class (provisional)
- `avui::mcp::McpStreamableHttpServerTransport` — class (provisional)
- `avui::mcp::McpTransportError` — class (provisional)
- `avui::mcp::McpTransportLimits` — struct (provisional)
- `avui::mcp::PeerCredentialVerifier` — class (provisional)
- `avui::mcp::TlsTerminator` — class (provisional)
- `avui::mcp::TransportByteStream` — class (provisional)
- `avui::mcp::TransportConnector` — class (provisional)
- `avui::mcp::TransportListener` — class (provisional)
- `avui::mcp::WebSocketCodec` — class (provisional)
- `avui::mcp::WebSocketError` — class (provisional)
- `avui::mcp::WsEventKind` — enum (provisional)
- `avui::mcp::WsInboundEvent` — struct (provisional)
- `avui::mcp::WsRole` — enum (provisional)
- `avui::mcp::encode_http_response` — function (provisional)
- `avui::mcp::http_content_length` — function (provisional)
- `avui::mcp::parse_http_request_head` — function (provisional)
- `avui::mcp::verify_spawned_server_binary` — function (provisional)
- `avui::mcp::websocket_accept_key` — function (provisional)

## `avui/messages.hpp`

[Open header](../../cpp/include/avui/messages.hpp)

- `avui::messages::default_catalog_path` — function (stable)
- `avui::messages::english_catalog` — function (stable)
- `avui::messages::english_chain` — function (stable)
- `avui::messages::localization_service` — function (stable)
- `avui::messages::translate` — function (stable)
- `avui::messages::translate_with` — function (stable)

## `avui/observability/exporters.hpp`

[Open header](../../cpp/include/avui/observability/exporters.hpp)

- `avui::observability::attach_audit_sink` — function (stable)
- `avui::observability::kJsonlAuditExporterName` — value (stable)
- `avui::observability::kMaxExportPathBytes` — value (stable)
- `avui::observability::make_jsonl_audit_sink` — function (stable)
- `avui::observability::register_builtin_audit_exporters` — function (stable)

## `avui/observability/fields.hpp`

[Open header](../../cpp/include/avui/observability/fields.hpp)

- `avui::observability::ObservabilityError` — class (stable)
- `avui::observability::prepare_log_fields` — function (stable)
- `avui::observability::sanitize_single_line` — function (stable)
- `avui::observability::truncate_utf8` — function (stable)

## `avui/observability/frame_stats.hpp`

[Open header](../../cpp/include/avui/observability/frame_stats.hpp)

- `avui::observability::FrameRecord` — struct (stable)
- `avui::observability::FrameStatsWindow` — class (stable)
- `avui::observability::frame_stages` — function (stable)
- `avui::observability::kDefaultFrameWindowCapacity` — value (stable)
- `avui::observability::kMaxFrameWindowCapacity` — value (stable)
- `avui::observability::prepare_frame_durations` — function (stable)

## `avui/observability/logs.hpp`

[Open header](../../cpp/include/avui/observability/logs.hpp)

- `avui::observability::LogCategory` — enum (stable)
- `avui::observability::LogLevel` — enum (stable)
- `avui::observability::LogRecord` — struct (stable)
- `avui::observability::LogRing` — class (stable)
- `avui::observability::build_log_record` — function (stable)
- `avui::observability::default_log_level` — function (stable)
- `avui::observability::kDefaultLogRingCapacity` — value (stable)
- `avui::observability::kLogFieldCountMax` — value (stable)
- `avui::observability::kLogFieldKeyMaxBytes` — value (stable)
- `avui::observability::kLogFieldValueMaxBytes` — value (stable)
- `avui::observability::kLogMessageMaxBytes` — value (stable)
- `avui::observability::kMaxLogRingCapacity` — value (stable)
- `avui::observability::level_rank` — function (stable)
- `avui::observability::log_categories` — function (stable)
- `avui::observability::log_category_from_string` — function (stable)
- `avui::observability::log_level_from_string` — function (stable)
- `avui::observability::prepare_message` — function (stable)
- `avui::observability::sampling_categories` — function (stable)
- `avui::observability::to_string` — function (stable)

## `avui/observability/metrics.hpp`

[Open header](../../cpp/include/avui/observability/metrics.hpp)

- `avui::Clock` — class (stable)
- `avui::observability::MetricDescriptor` — struct (stable)
- `avui::observability::MetricKind` — enum (stable)
- `avui::observability::MetricRegistry` — class (stable)
- `avui::observability::bucket_profiles` — function (stable)
- `avui::observability::closed_dimension_values` — function (stable)
- `avui::observability::find_metric` — function (stable)
- `avui::observability::kCounterMax` — value (stable)
- `avui::observability::kDefaultMetricWindowMs` — value (stable)
- `avui::observability::kDimensionOverflow` — value (stable)
- `avui::observability::kDimensionValueMaxBytes` — value (stable)
- `avui::observability::kMaxDimensionValues` — value (stable)
- `avui::observability::kMaxMetricWindowMs` — value (stable)
- `avui::observability::kMinMetricWindowMs` — value (stable)
- `avui::observability::metric_catalog` — function (stable)
- `avui::observability::to_string` — function (stable)

## `avui/observability/model_metrics.hpp`

[Open header](../../cpp/include/avui/observability/model_metrics.hpp)

- `avui::observability::ModelMetricsAdapter` — class (stable)
- `avui::observability::kMaxTrackedModels` — value (stable)

## `avui/observability/overlay.hpp`

[Open header](../../cpp/include/avui/observability/overlay.hpp)

- `avui::Clock` — class (provisional)
- `avui::observability::OverlayFocusEntry` — struct (provisional)
- `avui::observability::OverlayFrame` — struct (provisional)
- `avui::observability::OverlayHitTarget` — struct (provisional)
- `avui::observability::OverlayKind` — enum (provisional)
- `avui::observability::OverlayNodeIdentity` — struct (provisional)
- `avui::observability::OverlayRegion` — struct (provisional)
- `avui::observability::OverlayRepaintWindow` — class (provisional)
- `avui::observability::OverlayWidthAnomaly` — struct (provisional)
- `avui::observability::collect_clip_rectangles` — function (provisional)
- `avui::observability::collect_damaged_regions` — function (provisional)
- `avui::observability::collect_focusability` — function (provisional)
- `avui::observability::collect_hit_targets` — function (provisional)
- `avui::observability::collect_layout_boxes` — function (provisional)
- `avui::observability::collect_width_anomalies` — function (provisional)
- `avui::observability::collect_z_order` — function (provisional)
- `avui::observability::kDefaultRepaintWindowCapacity` — value (provisional)
- `avui::observability::kHeatLevelMax` — value (provisional)
- `avui::observability::kMaxAnomalyReportsPerFrame` — value (provisional)
- `avui::observability::kMaxNodesPerFrame` — value (provisional)
- `avui::observability::kMaxOverlayLabelBytes` — value (provisional)
- `avui::observability::kMaxRepaintWindowCapacity` — value (provisional)
- `avui::observability::overlay_frame_to_json` — function (provisional)
- `avui::observability::overlay_kind_from_string` — function (provisional)
- `avui::observability::overlay_repaint_window_to_json` — function (provisional)
- `avui::observability::to_string` — function (provisional)
- `avui::operator<` — function (provisional)

## `avui/observability/overlay_render.hpp`

[Open header](../../cpp/include/avui/observability/overlay_render.hpp)

- `avui::observability::OverlayConfig` — struct (provisional)
- `avui::observability::OverlayPresentation` — enum (provisional)
- `avui::observability::apply_overlays` — function (provisional)
- `avui::observability::overlay_presentation_for` — function (provisional)

## `avui/observability/session.hpp`

[Open header](../../cpp/include/avui/observability/session.hpp)

- `avui::Clock` — class (stable)
- `avui::observability::LogSink` — class (stable)
- `avui::observability::ObservabilityClosedError` — class (stable)
- `avui::observability::ObservabilityConfig` — struct (stable)
- `avui::observability::ObservabilitySession` — class (stable)
- `avui::observability::kObservabilitySchema` — value (stable)

## `avui/observability/telemetry.hpp`

[Open header](../../cpp/include/avui/observability/telemetry.hpp)

- `avui::observability::TagTelemetryEngine` — class (stable)
- `avui::observability::TelemetryQuery` — struct (stable)
- `avui::observability::TelemetryQueryError` — struct (stable)
- `avui::observability::kEventsMetric` — value (stable)
- `avui::observability::kFramePaintMsMetric` — value (stable)
- `avui::observability::kInvalidationsMetric` — value (stable)
- `avui::observability::kMaxOverlayLabelBytes` — value (stable)
- `avui::observability::kMaxOverlayLabels` — value (stable)
- `avui::observability::kMaxProjectedQueries` — value (stable)
- `avui::observability::kMaxTelemetryQueries` — value (stable)
- `avui::observability::kProviderErrorsMetric` — value (stable)
- `avui::observability::kQueryErrorHistoryMax` — value (stable)
- `avui::observability::kQueryIdentityMaxBytes` — value (stable)
- `avui::observability::kTelemetryMetrics` — value (stable)
- `avui::observability::kTelemetryProjectionSchema` — value (stable)
- `avui::observability::kTelemetrySchema` — value (stable)
- `avui::observability::overlay_projection` — function (stable)
- `avui::observability::projection_summary` — function (stable)
- `avui::observability::query_projection` — function (stable)

## `avui/observability/time_travel.hpp`

[Open header](../../cpp/include/avui/observability/time_travel.hpp)

- `avui::observability::FrameEvidence` — struct (provisional)
- `avui::observability::ScrubState` — struct (provisional)
- `avui::observability::TimeTravelBuffer` — class (provisional)
- `avui::observability::TimeTravelError` — class (provisional)
- `avui::observability::TimeTravelErrorCode` — enum (provisional)
- `avui::observability::TimeTravelOptions` — struct (provisional)
- `avui::observability::kDefaultTimeTravelEventCapacity` — value (provisional)
- `avui::observability::kDefaultTimeTravelFrameCapacity` — value (provisional)
- `avui::observability::kDefaultTimeTravelProviderDeltaCapacity` — value (provisional)
- `avui::observability::kScrubStateSchema` — value (provisional)
- `avui::observability::to_string` — function (provisional)

## `avui/observability/traces.hpp`

[Open header](../../cpp/include/avui/observability/traces.hpp)

- `avui::observability::TraceBuffer` — class (stable)
- `avui::observability::TraceContext` — struct (stable)
- `avui::observability::TraceEntry` — struct (stable)
- `avui::observability::TraceIdSource` — alias (stable)
- `avui::observability::TraceStage` — enum (stable)
- `avui::observability::kDefaultTraceBufferCapacity` — value (stable)
- `avui::observability::kDefaultTraceSampleRate` — value (stable)
- `avui::observability::kMaxSampleRate` — value (stable)
- `avui::observability::kMaxTraceBufferCapacity` — value (stable)
- `avui::observability::kTraceIdMaxBytes` — value (stable)
- `avui::observability::make_sequenced_trace_id_source` — function (stable)
- `avui::observability::prepare_trace_id` — function (stable)
- `avui::observability::to_string` — function (stable)
- `avui::observability::trace_stage_from_string` — function (stable)

## `avui/persistence/audit_storage.hpp`

[Open header](../../cpp/include/avui/persistence/audit_storage.hpp)

- `avui::persistence::AuditSegmentStore` — class (stable)
- `avui::persistence::AuditStorageConfig` — struct (stable)
- `avui::persistence::AuditStorageError` — class (stable)
- `avui::persistence::kAuditLogSchema` — value (stable)
- `avui::persistence::kDefaultMaximumAuditSegmentBytes` — value (stable)
- `avui::persistence::kDefaultMaximumAuditSegmentRecords` — value (stable)
- `avui::persistence::kMinimumMaximumAuditSegmentBytes` — value (stable)

## `avui/persistence/capture.hpp`

[Open header](../../cpp/include/avui/persistence/capture.hpp)

- `avui::persistence::CaptureContext` — struct (stable)
- `avui::persistence::CaptureError` — class (stable)
- `avui::persistence::CaptureErrorCode` — enum (stable)
- `avui::persistence::PersistenceObject` — struct (stable)
- `avui::persistence::RedactionResult` — struct (stable)
- `avui::persistence::Redactor` — alias (stable)
- `avui::persistence::capture_declared_fields` — function (stable)
- `avui::persistence::capture_snapshot_section` — function (stable)
- `avui::persistence::to_string` — function (stable)
- `avui::persistence::validate_declared_value` — function (stable)

## `avui/persistence/crash_report.hpp`

[Open header](../../cpp/include/avui/persistence/crash_report.hpp)

- `avui::persistence::CrashReportContext` — struct (stable)
- `avui::persistence::CrashReportSummary` — struct (stable)
- `avui::persistence::build_crash_report` — function (stable)
- `avui::persistence::kCrashReportSchema` — value (stable)
- `avui::persistence::kCrashTracebackTransform` — value (stable)
- `avui::persistence::kDefaultMaxCrashReportBytes` — value (stable)
- `avui::persistence::kDiagnosticsExportSchema` — value (stable)
- `avui::persistence::kMaxExceptionChain` — value (stable)
- `avui::persistence::kMaxRecentEvents` — value (stable)
- `avui::persistence::load_crash_report` — function (stable)
- `avui::persistence::render_crash_chain` — function (stable)
- `avui::persistence::resolve_crash_report_path` — function (stable)
- `avui::persistence::summarize_crash_report` — function (stable)
- `avui::persistence::write_crash_report` — function (stable)
- `avui::persistence::write_crash_text_export` — function (stable)
- `avui::persistence::write_diagnostics_export` — function (stable)

## `avui/persistence/export.hpp`

[Open header](../../cpp/include/avui/persistence/export.hpp)

- `avui::ThreadExecutor` — class (stable)
- `avui::persistence::ExportDataset` — struct (stable)
- `avui::persistence::ExportFormat` — enum (stable)
- `avui::persistence::ExportOperationResult` — struct (stable)
- `avui::persistence::ExportRedactionSummary` — struct (stable)
- `avui::persistence::ExportRequest` — struct (stable)
- `avui::persistence::ExportResult` — struct (stable)
- `avui::persistence::ExportScope` — enum (stable)
- `avui::persistence::ExportService` — class (stable)
- `avui::persistence::ExportStart` — struct (stable)
- `avui::persistence::export_format_from_string` — function (stable)
- `avui::persistence::export_scope_from_string` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/migration.hpp`

[Open header](../../cpp/include/avui/persistence/migration.hpp)

- `avui::persistence::MigrationDiagnostic` — struct (stable)
- `avui::persistence::MigrationDiagnosticCode` — enum (stable)
- `avui::persistence::MigrationError` — class (stable)
- `avui::persistence::MigrationErrorCode` — enum (stable)
- `avui::persistence::MigrationResult` — struct (stable)
- `avui::persistence::SectionMigrationRegistry` — class (stable)
- `avui::persistence::SectionMigrator` — alias (stable)
- `avui::persistence::SectionValidator` — alias (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/recording.hpp`

[Open header](../../cpp/include/avui/persistence/recording.hpp)

- `avui::persistence::ApplicationRecorder` — class (stable)
- `avui::persistence::FileRecordingWriter` — class (stable)
- `avui::persistence::LoadedRecording` — struct (stable)
- `avui::persistence::ReconstructionSection` — struct (stable)
- `avui::persistence::ReconstructionSpec` — struct (stable)
- `avui::persistence::RecordingError` — class (stable)
- `avui::persistence::RecordingErrorCode` — enum (stable)
- `avui::persistence::RecordingIOError` — class (stable)
- `avui::persistence::RecordingMetadata` — struct (stable)
- `avui::persistence::RecordingOptions` — struct (stable)
- `avui::persistence::RecordingWriter` — class (stable)
- `avui::persistence::SemanticSnapshot` — struct (stable)
- `avui::persistence::decode_recording` — function (stable)
- `avui::persistence::kDefaultMaxRecordingBytes` — value (stable)
- `avui::persistence::kMinimumMaxRecordingBytes` — value (stable)
- `avui::persistence::kRecordingMetadataSchema` — value (stable)
- `avui::persistence::kRecordingSchema` — value (stable)
- `avui::persistence::load_recording` — function (stable)
- `avui::persistence::recording_configuration_digest` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/replay.hpp`

[Open header](../../cpp/include/avui/persistence/replay.hpp)

- `avui::backend::HeadlessBackend` — class (stable)
- `avui::config::DeclarativeRuntimeHost` — class (stable)
- `avui::persistence::DeclarativeReplayRuntime` — class (stable)
- `avui::persistence::RecordingScrubber` — class (stable)
- `avui::persistence::ReplayBlueprint` — struct (stable)
- `avui::persistence::ReplayConstruction` — struct (stable)
- `avui::persistence::ReplayMode` — enum (stable)
- `avui::persistence::ReplayResult` — struct (stable)
- `avui::persistence::ReplayRuntime` — class (stable)
- `avui::persistence::ReplayRuntimeFactory` — alias (stable)
- `avui::persistence::ReplaySampleGate` — class (stable)
- `avui::persistence::kMaxDiffText` — value (stable)
- `avui::persistence::kMaxDriverIterations` — value (stable)
- `avui::persistence::kMaxQuietCycles` — value (stable)
- `avui::persistence::kMaxReasonText` — value (stable)
- `avui::persistence::kReconstructionSupportedSchema` — value (stable)
- `avui::persistence::kReplayMetadataSchema` — value (stable)
- `avui::persistence::make_declarative_replay_runtime` — function (stable)
- `avui::persistence::replay_mode_from_string` — function (stable)
- `avui::persistence::replay_outcome::kDiverged` — value (stable)
- `avui::persistence::replay_outcome::kDivergedStored` — value (stable)
- `avui::persistence::replay_outcome::kInvalidRecording` — value (stable)
- `avui::persistence::replay_outcome::kNoFrames` — value (stable)
- `avui::persistence::replay_outcome::kReconstructionUnavailable` — value (stable)
- `avui::persistence::replay_outcome::kVerified` — value (stable)
- `avui::persistence::replay_outcome::kVerifiedStored` — value (stable)
- `avui::persistence::replay_recording` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/restore.hpp`

[Open header](../../cpp/include/avui/persistence/restore.hpp)

- `avui::persistence::RestoreDiagnostic` — struct (stable)
- `avui::persistence::RestoreDiagnosticCode` — enum (stable)
- `avui::persistence::RestoreError` — class (stable)
- `avui::persistence::RestoreErrorCode` — enum (stable)
- `avui::persistence::RestoreField` — struct (stable)
- `avui::persistence::RestoreObject` — struct (stable)
- `avui::persistence::RestorePhase` — enum (stable)
- `avui::persistence::RestorePlan` — struct (stable)
- `avui::persistence::plan_restore` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/snapshot.hpp`

[Open header](../../cpp/include/avui/persistence/snapshot.hpp)

- `avui::persistence::SnapshotEnvelope` — struct (stable)
- `avui::persistence::SnapshotError` — class (stable)
- `avui::persistence::SnapshotErrorCode` — enum (stable)
- `avui::persistence::SnapshotSection` — struct (stable)
- `avui::persistence::decode_snapshot` — function (stable)
- `avui::persistence::encode_snapshot` — function (stable)
- `avui::persistence::kDefaultMaxSnapshotBytes` — value (stable)
- `avui::persistence::kSnapshotSchema` — value (stable)
- `avui::persistence::sha256_digest` — function (stable)
- `avui::persistence::snapshot_digest` — function (stable)
- `avui::persistence::snapshot_from_json` — function (stable)
- `avui::persistence::snapshot_to_json` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/storage.hpp`

[Open header](../../cpp/include/avui/persistence/storage.hpp)

- `avui::persistence::LoadResult` — struct (stable)
- `avui::persistence::LoadSource` — enum (stable)
- `avui::persistence::MultiInstancePolicy` — enum (stable)
- `avui::persistence::SnapshotPaths` — struct (stable)
- `avui::persistence::SnapshotSaveCoalescer` — class (stable)
- `avui::persistence::SnapshotStorageConfig` — struct (stable)
- `avui::persistence::SnapshotStore` — class (stable)
- `avui::persistence::SnapshotWriteCallback` — alias (stable)
- `avui::persistence::StorageDiagnostic` — struct (stable)
- `avui::persistence::StorageDiagnosticCode` — enum (stable)
- `avui::persistence::StorageEnvironment` — struct (stable)
- `avui::persistence::StorageFaultInjector` — alias (stable)
- `avui::persistence::StorageFaultStep` — enum (stable)
- `avui::persistence::StoragePlatform` — enum (stable)
- `avui::persistence::WriteResult` — struct (stable)
- `avui::persistence::WriteStatus` — enum (stable)
- `avui::persistence::kDefaultWriteIntervalMs` — value (stable)
- `avui::persistence::kMinimumMaxSnapshotBytes` — value (stable)
- `avui::persistence::kMinimumWriteIntervalMs` — value (stable)
- `avui::persistence::resolve_snapshot_paths` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/persistence/widget_state.hpp`

[Open header](../../cpp/include/avui/persistence/widget_state.hpp)

- `avui::WidgetRegistration` — struct (stable)
- `avui::persistence::WidgetStateCaptureObject` — struct (stable)
- `avui::persistence::WidgetStateCaptureResult` — struct (stable)
- `avui::persistence::WidgetStateDiagnostic` — struct (stable)
- `avui::persistence::WidgetStateDiagnosticCode` — enum (stable)
- `avui::persistence::WidgetStateOutcomes` — struct (stable)
- `avui::persistence::WidgetStateRegistryLookup` — alias (stable)
- `avui::persistence::WidgetStateRestore` — struct (stable)
- `avui::persistence::capture_widget_state_section` — function (stable)
- `avui::persistence::kDefaultMaxWidgetStateBytes` — value (stable)
- `avui::persistence::kMaxWidgetStateDepth` — value (stable)
- `avui::persistence::kMaxWidgetStateEntries` — value (stable)
- `avui::persistence::kMinimumMaxWidgetStateBytes` — value (stable)
- `avui::persistence::kWidgetStateSchema` — value (stable)
- `avui::persistence::kWidgetStateSection` — value (stable)
- `avui::persistence::kWidgetStateSectionVersion` — value (stable)
- `avui::persistence::plan_widget_state_restore` — function (stable)
- `avui::persistence::to_string` — function (stable)

## `avui/plugins/container.hpp`

[Open header](../../cpp/include/avui/plugins/container.hpp)

- `avui::plugins::ServiceCloseReport` — struct (provisional)
- `avui::plugins::ServiceContainer` — class (provisional)
- `avui::plugins::ServiceOverrideDiagnostic` — struct (provisional)
- `avui::plugins::ServiceRegistration` — struct (provisional)
- `avui::plugins::ServiceResolver` — class (provisional)
- `avui::plugins::ServiceScope` — enum (provisional)
- `avui::plugins::fail_service` — function (provisional)
- `avui::plugins::kDefaultMaxResolutionDepth` — value (provisional)
- `avui::plugins::kDefaultMaxServicesPerScope` — value (provisional)
- `avui::plugins::kMaxResolutionDepthBound` — value (provisional)
- `avui::plugins::kMaxServiceContextKeys` — value (provisional)
- `avui::plugins::kMaxServiceKeyBytes` — value (provisional)
- `avui::plugins::kMaxServiceSummaryBytes` — value (provisional)
- `avui::plugins::kMaxServicesPerScopeBound` — value (provisional)
- `avui::plugins::kServiceBoundCode` — value (provisional)
- `avui::plugins::kServiceClosedCode` — value (provisional)
- `avui::plugins::kServiceConstructionFailedCode` — value (provisional)
- `avui::plugins::kServiceCycleCode` — value (provisional)
- `avui::plugins::kServiceDepthCode` — value (provisional)
- `avui::plugins::kServiceDisposalCode` — value (provisional)
- `avui::plugins::kServiceDuplicateCode` — value (provisional)
- `avui::plugins::kServiceErrorCode` — value (provisional)
- `avui::plugins::kServiceInvalidInstanceCode` — value (provisional)
- `avui::plugins::kServiceLifetimeCode` — value (provisional)
- `avui::plugins::kServiceMissingCode` — value (provisional)
- `avui::plugins::kServiceScopeMismatchCode` — value (provisional)
- `avui::plugins::make_registration` — function (provisional)
- `avui::plugins::service_scope_name` — function (provisional)
- `avui::plugins::service_scope_rank` — function (provisional)

## `avui/plugins/entry.hpp`

[Open header](../../cpp/include/avui/plugins/entry.hpp)

- `avui::plugins::ApiStability` — enum (provisional)
- `avui::plugins::EntryDeprecation` — struct (provisional)
- `avui::plugins::EntryOrigin` — struct (provisional)
- `avui::plugins::EntryStatus` — enum (provisional)
- `avui::plugins::FactoryStatus` — enum (provisional)
- `avui::plugins::RegistryEntry` — struct (provisional)
- `avui::plugins::RegistryKind` — enum (provisional)
- `avui::plugins::TrustIsolation` — enum (provisional)
- `avui::plugins::ViolationClasses` — struct (provisional)
- `avui::plugins::api_stability_spelling` — function (provisional)
- `avui::plugins::entry_from_json` — function (provisional)
- `avui::plugins::entry_status_spelling` — function (provisional)
- `avui::plugins::entry_to_json` — function (provisional)
- `avui::plugins::factory_status_spelling` — function (provisional)
- `avui::plugins::kMaxCapabilityBytes` — value (provisional)
- `avui::plugins::kMaxCapabilityItems` — value (provisional)
- `avui::plugins::kMaxConfigSchemaBytes` — value (provisional)
- `avui::plugins::kMaxDeprecationCodeBytes` — value (provisional)
- `avui::plugins::kMaxDocumentBytes` — value (provisional)
- `avui::plugins::kMaxDocumentDepth` — value (provisional)
- `avui::plugins::kMaxFrameworkBytes` — value (provisional)
- `avui::plugins::kMaxNameBytes` — value (provisional)
- `avui::plugins::kMaxOriginPackageBytes` — value (provisional)
- `avui::plugins::kMaxOriginPathBytes` — value (provisional)
- `avui::plugins::kMaxOriginUriBytes` — value (provisional)
- `avui::plugins::kMaxSafeTextBytes` — value (provisional)
- `avui::plugins::kRegistryEntrySchema` — value (provisional)
- `avui::plugins::origin_spelling` — function (provisional)
- `avui::plugins::registry_kind_from_spelling` — function (provisional)
- `avui::plugins::registry_kind_prefix` — function (provisional)
- `avui::plugins::registry_kind_spelling` — function (provisional)
- `avui::plugins::safe_text` — function (provisional)
- `avui::plugins::trust_isolation_spelling` — function (provisional)
- `avui::plugins::valid_capability_name` — function (provisional)
- `avui::plugins::valid_config_schema_id` — function (provisional)
- `avui::plugins::valid_deprecation_code` — function (provisional)
- `avui::plugins::valid_entry_name` — function (provisional)
- `avui::plugins::valid_entry_name_for_kind` — function (provisional)
- `avui::plugins::valid_framework_range` — function (provisional)
- `avui::plugins::valid_semver` — function (provisional)
- `avui::plugins::validate_entry_document` — function (provisional)

## `avui/plugins/lifecycle.hpp`

[Open header](../../cpp/include/avui/plugins/lifecycle.hpp)

- `avui::plugins::HookOutcome` — struct (provisional)
- `avui::plugins::HookTarget` — struct (provisional)
- `avui::plugins::LifecycleCoordinator` — class (provisional)
- `avui::plugins::LifecycleRunReport` — struct (provisional)
- `avui::plugins::is_lifecycle_hook_name` — function (provisional)
- `avui::plugins::kDefaultHookTimeoutSeconds` — value (provisional)
- `avui::plugins::kDefaultLifecycleMaxTargets` — value (provisional)
- `avui::plugins::kHookBoundCode` — value (provisional)
- `avui::plugins::kHookFailedCode` — value (provisional)
- `avui::plugins::kHookInvalidCode` — value (provisional)
- `avui::plugins::kHookTimeoutCode` — value (provisional)
- `avui::plugins::kLifecycleHookOnAppStart` — value (provisional)
- `avui::plugins::kLifecycleHookOnAppStop` — value (provisional)
- `avui::plugins::kLifecycleHookOnCompatCheck` — value (provisional)
- `avui::plugins::kLifecycleHookOnRegister` — value (provisional)
- `avui::plugins::kLifecycleHookOnReload` — value (provisional)
- `avui::plugins::kLifecycleHookOnValidate` — value (provisional)
- `avui::plugins::kMaxLifecycleTargetBound` — value (provisional)
- `avui::plugins::kStartRolledBackCode` — value (provisional)

## `avui/plugins/manager.hpp`

[Open header](../../cpp/include/avui/plugins/manager.hpp)

- `avui::plugins::AdmissionPolicy` — struct (provisional)
- `avui::plugins::DiscoveredEntries` — struct (provisional)
- `avui::plugins::EntryProvider` — alias (provisional)
- `avui::plugins::PluginCloseReport` — struct (provisional)
- `avui::plugins::PluginDiagnostic` — struct (provisional)
- `avui::plugins::PluginDiscoveryOptions` — struct (provisional)
- `avui::plugins::PluginDiscoveryReport` — struct (provisional)
- `avui::plugins::PluginManager` — class (provisional)
- `avui::plugins::RefusedEntry` — struct (provisional)
- `avui::plugins::RegistrationOutcome` — struct (provisional)
- `avui::plugins::kMaxDiscoveryDiagnostics` — value (provisional)
- `avui::plugins::kMaxDiscoveryFiles` — value (provisional)
- `avui::plugins::kMaxDiscoveryRoots` — value (provisional)
- `avui::plugins::kMaxEntryFileBytes` — value (provisional)
- `avui::plugins::kMaxOverrideRecords` — value (provisional)
- `avui::plugins::kMaxRefusedEntries` — value (provisional)
- `avui::plugins::kPluginEntryFileSuffix` — value (provisional)
- `avui::plugins::read_single_entry_file` — function (provisional)
- `avui::plugins::require_safe_plugin_root` — function (provisional)

## `avui/plugins/plugin_boundary.hpp`

[Open header](../../cpp/include/avui/plugins/plugin_boundary.hpp)

- `avui::plugins::FatalCondition` — class (provisional)
- `avui::plugins::PluginExceptionKind` — enum (provisional)
- `avui::plugins::PluginHookSite` — struct (provisional)
- `avui::plugins::invoke_plugin_hook` — function (provisional)
- `avui::plugins::is_fatal_condition` — function (provisional)
- `avui::plugins::kClassificationAvuiError` — value (provisional)
- `avui::plugins::kClassificationStdException` — value (provisional)
- `avui::plugins::kClassificationUnknown` — value (provisional)
- `avui::plugins::kFatalConditionCode` — value (provisional)
- `avui::plugins::kFatalConditionRemediation` — value (provisional)
- `avui::plugins::kHookCallback` — value (provisional)
- `avui::plugins::kHookFactory` — value (provisional)
- `avui::plugins::kHookOnAppStart` — value (provisional)
- `avui::plugins::kHookOnAppStop` — value (provisional)
- `avui::plugins::kHookOnCompatCheck` — value (provisional)
- `avui::plugins::kHookOnRegister` — value (provisional)
- `avui::plugins::kHookOnReload` — value (provisional)
- `avui::plugins::kHookOnValidate` — value (provisional)
- `avui::plugins::kMaxHookNameBytes` — value (provisional)
- `avui::plugins::kMaxOriginBytes` — value (provisional)
- `avui::plugins::kMaxPluginNameBytes` — value (provisional)
- `avui::plugins::kPluginErrorCode` — value (provisional)
- `avui::plugins::kPluginErrorRemediation` — value (provisional)
- `avui::plugins::make_hook_site` — function (provisional)
- `avui::plugins::plugin_exception_kind_from_string` — function (provisional)
- `avui::plugins::plugin_exception_kind_name` — function (provisional)
- `avui::plugins::propagate_fatal_condition` — function (provisional)
- `avui::plugins::wrap_plugin_exception` — function (provisional)

## `avui/plugins/registry.hpp`

[Open header](../../cpp/include/avui/plugins/registry.hpp)

- `avui::plugins::EntryRuntimeState` — enum (provisional)
- `avui::plugins::OverrideRecord` — struct (provisional)
- `avui::plugins::PluginContribution` — struct (provisional)
- `avui::plugins::PluginRegistry` — class (provisional)
- `avui::plugins::PluginRegistrySet` — class (provisional)
- `avui::plugins::RegisteredEntry` — struct (provisional)
- `avui::plugins::RegistrationResult` — struct (provisional)
- `avui::plugins::entry_runtime_state_spelling` — function (provisional)
- `avui::plugins::kDefaultMaxEntriesPerRegistry` — value (provisional)
- `avui::plugins::release_contribution` — function (provisional)

## `avui/plugins/semver.hpp`

[Open header](../../cpp/include/avui/plugins/semver.hpp)

- `avui::plugins::Semver` — struct (provisional)
- `avui::plugins::compare_semver` — function (provisional)
- `avui::plugins::framework_range_valid` — function (provisional)
- `avui::plugins::framework_version_satisfies` — function (provisional)
- `avui::plugins::try_parse_semver` — function (provisional)

## `avui/render/canvas.hpp`

[Open header](../../cpp/include/avui/render/canvas.hpp)

- `avui::Canvas` — class (stable)
- `avui::PaintError` — class (stable)
- `avui::Painter` — class (stable)
- `avui::PainterMode` — enum (stable)

## `avui/render/cell.hpp`

[Open header](../../cpp/include/avui/render/cell.hpp)

- `avui::Cell` — struct (stable)
- `avui::operator!=` — function (stable)
- `avui::operator==` — function (stable)

## `avui/render/damage.hpp`

[Open header](../../cpp/include/avui/render/damage.hpp)

- `avui::DamageSet` — class (stable)

## `avui/render/diff.hpp`

[Open header](../../cpp/include/avui/render/diff.hpp)

- `avui::DiffRun` — struct (stable)
- `avui::DiffTransaction` — struct (stable)
- `avui::apply_transaction` — function (stable)
- `avui::diff_frames` — function (stable)
- `avui::kDiffGapTolerance` — value (stable)

## `avui/render/display_list.hpp`

[Open header](../../cpp/include/avui/render/display_list.hpp)

- `avui::ClearOp` — struct (stable)
- `avui::Cursor` — struct (stable)
- `avui::CursorShape` — enum (stable)
- `avui::DisplayList` — struct (stable)
- `avui::Op` — alias (stable)
- `avui::RunOp` — struct (stable)
- `avui::cell_to_json` — function (stable)
- `avui::color_from_json` — function (stable)
- `avui::color_to_json` — function (stable)
- `avui::display_list_from_canvas` — function (stable)
- `avui::operator!=` — function (stable)
- `avui::operator==` — function (stable)
- `avui::style_from_json` — function (stable)
- `avui::style_to_json` — function (stable)

## `avui/render/pipeline.hpp`

[Open header](../../cpp/include/avui/render/pipeline.hpp)

- `avui::layout::LayoutEngine` — class (stable)
- `avui::layout::LayoutNode` — class (stable)
- `avui::render::FrameMetrics` — struct (stable)
- `avui::render::FramePipeline` — class (stable)
- `avui::render::OverlayOptions` — struct (stable)
- `avui::render::Paintable` — class (stable)
- `avui::render::PipelineConfig` — struct (stable)
- `avui::render::StageTimings` — struct (stable)
- `avui::style::StyleEngine` — class (stable)
- `avui::tags::TaggableNode` — class (stable)

## `avui/render/style.hpp`

[Open header](../../cpp/include/avui/render/style.hpp)

- `avui::Attr` — enum (stable)
- `avui::Attrs` — struct (stable)
- `avui::Color` — struct (stable)
- `avui::ColorLevel` — enum (stable)
- `avui::Hyperlink` — struct (provisional)
- `avui::Style` — struct (stable)
- `avui::degrade_attrs` — function (stable)
- `avui::degrade_color` — function (stable)
- `avui::degrade_style` — function (stable)
- `avui::nearest_system_16` — function (stable)
- `avui::nearest_xterm_256` — function (stable)
- `avui::operator!=` — function (stable)
- `avui::operator==` — function (stable)
- `avui::operator|` — function (stable)
- `avui::xterm_256_rgb` — function (stable)

## `avui/runtime/application.hpp`

[Open header](../../cpp/include/avui/runtime/application.hpp)

- `avui::AppState` — enum (stable)
- `avui::Application` — class (stable)
- `avui::LifecycleError` — class (stable)
- `avui::LifecycleNotification` — struct (stable)
- `avui::RuntimeSession` — class (stable)
- `avui::tags::SelectionManager` — class (stable)
- `avui::to_string` — function (stable)

## `avui/runtime/boundary.hpp`

[Open header](../../cpp/include/avui/runtime/boundary.hpp)

- `avui::runtime::BoundaryKind` — enum (provisional)
- `avui::runtime::BoundaryPolicy` — enum (provisional)
- `avui::runtime::BoundaryResult` — struct (provisional)
- `avui::runtime::BoundarySite` — struct (provisional)
- `avui::runtime::BoundaryStatus` — enum (provisional)
- `avui::runtime::CircuitState` — enum (provisional)
- `avui::runtime::ErrorBoundary` — class (provisional)
- `avui::runtime::EscalationChain` — class (provisional)
- `avui::runtime::EscalationOutcome` — struct (provisional)
- `avui::runtime::QuarantineGuard` — class (provisional)
- `avui::runtime::QuarantinePolicy` — struct (provisional)
- `avui::runtime::SiblingOperation` — struct (provisional)
- `avui::runtime::SiblingOutcome` — struct (provisional)
- `avui::runtime::SiblingRunResult` — struct (provisional)
- `avui::runtime::boundary_kind_from_string` — function (provisional)
- `avui::runtime::boundary_kind_name` — function (provisional)
- `avui::runtime::boundary_policy_from_string` — function (provisional)
- `avui::runtime::boundary_policy_name` — function (provisional)
- `avui::runtime::circuit_state_from_string` — function (provisional)
- `avui::runtime::circuit_state_name` — function (provisional)
- `avui::runtime::kBoundaryDisabledCode` — value (provisional)
- `avui::runtime::kBoundaryDisabledRemediation` — value (provisional)
- `avui::runtime::kBoundaryErrorCode` — value (provisional)
- `avui::runtime::kBoundaryErrorRemediation` — value (provisional)
- `avui::runtime::kBoundaryQuarantinedCode` — value (provisional)
- `avui::runtime::kBoundaryQuarantinedRemediation` — value (provisional)
- `avui::runtime::kFatalConditionCode` — value (provisional)
- `avui::runtime::kFatalConditionRemediation` — value (provisional)
- `avui::runtime::kMaxBoundaryNameBytes` — value (provisional)
- `avui::runtime::make_boundary_site` — function (provisional)
- `avui::runtime::propagate_fatal_condition` — function (provisional)
- `avui::runtime::run_sibling_group` — function (provisional)
- `avui::runtime::wrap_boundary_failure` — function (provisional)

## `avui/runtime/diagnostics.hpp`

[Open header](../../cpp/include/avui/runtime/diagnostics.hpp)

- `avui::observability::ObservabilitySession` — class (stable)
- `avui::runtime::InvalidationDiagnostics` — class (stable)
- `avui::runtime::RuntimeDiagnostics` — class (stable)
- `avui::runtime::bounded_diagnostics_text` — function (stable)
- `avui::runtime::invalidation_classes` — function (stable)
- `avui::runtime::kMaxCallSiteBytes` — value (stable)
- `avui::runtime::kMaxDiagnosticsTextBytes` — value (stable)
- `avui::runtime::kMaxInvalidationHistory` — value (stable)
- `avui::runtime::kMaxLifecycleHistory` — value (stable)
- `avui::runtime::kRuntimeDiagnosticsSchema` — value (stable)
- `avui::runtime::kScopeWalkMaxDepth` — value (stable)
- `avui::runtime::kScopeWalkMaxNodes` — value (stable)

## `avui/runtime/easing.hpp`

[Open header](../../cpp/include/avui/runtime/easing.hpp)

- `avui::Easing` — enum (stable)
- `avui::apply_easing` — function (stable)
- `avui::easing_from_string` — function (stable)
- `avui::kDefaultEasing` — value (stable)
- `avui::kEasingCount` — value (stable)
- `avui::to_string` — function (stable)

## `avui/runtime/embedding.hpp`

[Open header](../../cpp/include/avui/runtime/embedding.hpp)

- `avui::BackendFactory` — alias (provisional)
- `avui::LogSink` — alias (provisional)
- `avui::Runtime` — class (provisional)
- `avui::RuntimeOptions` — struct (provisional)
- `avui::TerminalSession` — class (provisional)
- `avui::WorkerHandle` — class (provisional)
- `avui::WorkerOutcome` — struct (provisional)
- `avui::detail::WorkerState` — struct (internal)

## `avui/runtime/event.hpp`

[Open header](../../cpp/include/avui/runtime/event.hpp)

- `avui::Event` — struct (stable)
- `avui::EventEmitter` — class (stable)
- `avui::EventEmitterOrigin` — enum (stable)
- `avui::EventError` — class (stable)
- `avui::EventErrorKind` — enum (stable)
- `avui::EventPhase` — enum (stable)
- `avui::event_phase_from_string` — function (stable)
- `avui::is_user_event_type` — function (stable)
- `avui::normalize_modifiers` — function (stable)
- `avui::to_string` — function (stable)
- `avui::valid_event_type` — function (stable)

## `avui/runtime/executor.hpp`

[Open header](../../cpp/include/avui/runtime/executor.hpp)

- `avui::ThreadExecutor` — class (stable)
- `avui::ThreadExecutorSubmission` — class (provisional)
- `avui::ThreadExecutorWork` — struct (provisional)
- `avui::ThreadWorkState` — enum (provisional)
- `avui::default_executor_pool_size` — function (stable)

## `avui/runtime/interrupt.hpp`

[Open header](../../cpp/include/avui/runtime/interrupt.hpp)

- `avui::InterruptController` — class (stable)
- `avui::InterruptCounters` — struct (stable)
- `avui::InterruptHooks` — struct (stable)
- `avui::InterruptOutcome` — enum (stable)
- `avui::InterruptPolicyConfig` — struct (stable)
- `avui::to_string` — function (stable)

## `avui/runtime/ipc.hpp`

[Open header](../../cpp/include/avui/runtime/ipc.hpp)

- `avui::IpcCoalescing` — enum (stable)
- `avui::IpcCodecError` — class (stable)
- `avui::IpcDecodeBatch` — struct (stable)
- `avui::IpcDecodeError` — struct (stable)
- `avui::IpcDecoderCounters` — struct (stable)
- `avui::IpcDeliveryQueue` — class (stable)
- `avui::IpcEnqueueResult` — enum (stable)
- `avui::IpcErrorCode` — enum (stable)
- `avui::IpcFrame` — struct (stable)
- `avui::IpcFrameDecoder` — class (stable)
- `avui::IpcHandshakeConfig` — struct (stable)
- `avui::IpcHandshakeError` — class (stable)
- `avui::IpcHandshakeErrorCode` — enum (stable)
- `avui::IpcHello` — struct (stable)
- `avui::IpcMessageType` — enum (stable)
- `avui::IpcPayloadCodec` — enum (stable)
- `avui::IpcPeerRole` — enum (stable)
- `avui::IpcProtocolVersion` — struct (stable)
- `avui::IpcQueueCounters` — struct (stable)
- `avui::IpcQueuedFrame` — struct (stable)
- `avui::IpcVmDelta` — struct (stable)
- `avui::IpcVmFull` — struct (stable)
- `avui::IpcVmRequest` — struct (stable)
- `avui::IpcVmRequestReason` — enum (stable)
- `avui::IpcWelcome` — struct (stable)
- `avui::decode_ipc_json` — function (stable)
- `avui::encode_ipc_frame` — function (stable)
- `avui::encode_ipc_json` — function (stable)
- `avui::ipc_hello_from_json` — function (stable)
- `avui::ipc_hello_to_json` — function (stable)
- `avui::ipc_message_type_from_code` — function (stable)
- `avui::ipc_payload_codec_from_string` — function (stable)
- `avui::ipc_peer_role_from_string` — function (stable)
- `avui::ipc_protocol_version_from_string` — function (stable)
- `avui::ipc_view_model_crc32` — function (stable)
- `avui::ipc_vm_delta_from_json` — function (stable)
- `avui::ipc_vm_delta_to_json` — function (stable)
- `avui::ipc_vm_full_from_json` — function (stable)
- `avui::ipc_vm_full_to_json` — function (stable)
- `avui::ipc_vm_request_from_json` — function (stable)
- `avui::ipc_vm_request_reason_from_string` — function (stable)
- `avui::ipc_vm_request_to_json` — function (stable)
- `avui::ipc_welcome_from_json` — function (stable)
- `avui::ipc_welcome_to_json` — function (stable)
- `avui::make_ipc_error_frame` — function (stable)
- `avui::make_ipc_vm_full` — function (stable)
- `avui::negotiate_ipc_hello` — function (stable)
- `avui::to_string` — function (stable)

## `avui/runtime/print_above.hpp`

[Open header](../../cpp/include/avui/runtime/print_above.hpp)

- `avui::runtime::PrintAboveFailureSink` — alias (provisional)
- `avui::runtime::PrintAboveWriteSink` — alias (provisional)
- `avui::runtime::kMaxPrintAboveLineBytes` — value (provisional)
- `avui::runtime::kMaxPrintAboveQueue` — value (provisional)
- `avui::runtime::kPrintAboveOverBudgetCode` — value (provisional)
- `avui::runtime::kPrintAboveQueueOverflowCode` — value (provisional)
- `avui::runtime::kPrintAboveWrongContextCode` — value (provisional)
- `avui::runtime::print_above_over_budget_failure` — function (provisional)
- `avui::runtime::print_above_queue_overflow_failure` — function (provisional)
- `avui::runtime::print_above_t` — class (provisional)
- `avui::runtime::print_above_wrong_context_failure` — function (provisional)

## `avui/runtime/queue.hpp`

[Open header](../../cpp/include/avui/runtime/queue.hpp)

- `avui::Lane` — enum (stable)
- `avui::Message` — struct (stable)
- `avui::PostResult` — enum (stable)
- `avui::Queue` — class (stable)
- `avui::QueueCounters` — struct (stable)
- `avui::QueueOverflowDiagnostic` — struct (stable)
- `avui::kDrainCycleBudget` — value (stable)
- `avui::kLaneCount` — value (stable)
- `avui::lane_batch_cap` — function (stable)
- `avui::lane_capacity` — function (stable)

## `avui/runtime/retry.hpp`

[Open header](../../cpp/include/avui/runtime/retry.hpp)

- `avui::runtime::RetryAttempt` — struct (provisional)
- `avui::runtime::RetryBudget` — class (provisional)
- `avui::runtime::RetryClock` — class (provisional)
- `avui::runtime::RetryPolicy` — struct (provisional)
- `avui::runtime::VirtualRetryClock` — class (provisional)
- `avui::runtime::kMaxBackoffMs` — value (provisional)
- `avui::runtime::kMaxJitterFraction` — value (provisional)
- `avui::runtime::kMaxResetAfterMs` — value (provisional)
- `avui::runtime::kMaxRetryAttempts` — value (provisional)
- `avui::runtime::kMaxRetryMultiplier` — value (provisional)
- `avui::runtime::kMaxRetrySeed` — value (provisional)
- `avui::runtime::kRetryExhaustedCode` — value (provisional)
- `avui::runtime::kRetryExhaustedRemediation` — value (provisional)
- `avui::runtime::kRetryIneligibleCode` — value (provisional)
- `avui::runtime::kRetryIneligibleRemediation` — value (provisional)
- `avui::runtime::retry_backoff_base_ms` — function (provisional)
- `avui::runtime::retry_delay_ms` — function (provisional)
- `avui::runtime::run_with_retry` — function (provisional)
- `avui::runtime::splitmix64` — function (provisional)

## `avui/runtime/scheduler.hpp`

[Open header](../../cpp/include/avui/runtime/scheduler.hpp)

- `avui::Clock` — class (stable)
- `avui::Debouncer` — class (stable)
- `avui::EdgePolicy` — enum (stable)
- `avui::MotionLevel` — enum (stable)
- `avui::Scheduler` — class (stable)
- `avui::SystemClock` — class (stable)
- `avui::Throttler` — class (stable)
- `avui::TimerFacade` — class (stable)
- `avui::TimerHandle` — class (stable)
- `avui::TimerScopeCapacityError` — class (stable)
- `avui::VirtualClock` — class (stable)
- `avui::kMaxTimersPerScope` — value (stable)
- `avui::kResizeDebounceMs` — value (stable)

## `avui/runtime/scope.hpp`

[Open header](../../cpp/include/avui/runtime/scope.hpp)

- `avui::Scope` — class (stable)
- `avui::ScopeCleanupError` — class (stable)
- `avui::ScopeKind` — enum (stable)

## `avui/runtime/session.hpp`

[Open header](../../cpp/include/avui/runtime/session.hpp)

- `avui::RuntimeCycle` — struct (stable)
- `avui::RuntimeSession` — class (stable)
- `avui::RuntimeSessionConfig` — struct (stable)
- `avui::RuntimeSessionError` — class (stable)
- `avui::RuntimeSuspensionHooks` — struct (stable)
- `avui::SuspendFramePolicy` — enum (stable)

## `avui/runtime/stdio.hpp`

[Open header](../../cpp/include/avui/runtime/stdio.hpp)

- `avui::runtime::StdioCaptureRecord` — struct (provisional)
- `avui::runtime::StdioOrigin` — enum (provisional)
- `avui::runtime::StdioStream` — enum (provisional)
- `avui::runtime::TerminalStdioCapture` — class (provisional)
- `avui::runtime::kDefaultMaxStdioRecords` — value (provisional)
- `avui::runtime::kDefaultMaxStdioViolations` — value (provisional)
- `avui::runtime::kMaxAttributionBytes` — value (provisional)
- `avui::runtime::kMaxStdioRecordBytes` — value (provisional)
- `avui::runtime::kStdioCaptureConflictCode` — value (provisional)
- `avui::runtime::kStdioCaptureFailedCode` — value (provisional)
- `avui::runtime::kStrictStdioWriteCode` — value (provisional)
- `avui::runtime::kUnattributedSource` — value (provisional)
- `avui::runtime::stdio_origin_from_string` — function (provisional)
- `avui::runtime::stdio_origin_name` — function (provisional)
- `avui::runtime::stdio_stream_from_string` — function (provisional)
- `avui::runtime::stdio_stream_name` — function (provisional)

## `avui/runtime/terminal_session.hpp`

[Open header](../../cpp/include/avui/runtime/terminal_session.hpp)

- `avui::TerminalOptions` — struct (provisional)
- `avui::TerminalSession` — class (provisional)

## `avui/runtime/transition.hpp`

[Open header](../../cpp/include/avui/runtime/transition.hpp)

- `avui::TransitionCapacityError` — class (stable)
- `avui::TransitionEngine` — class (stable)
- `avui::TransitionHandle` — class (stable)
- `avui::TransitionSpec` — class (stable)
- `avui::TransitionTarget` — class (stable)
- `avui::kMaxAttributeBytes` — value (stable)
- `avui::kMaxConcurrentTransitions` — value (stable)
- `avui::kTransitionTickMs` — value (stable)

## `avui/runtime/view.hpp`

[Open header](../../cpp/include/avui/runtime/view.hpp)

- `avui::ViewLifecycleError` — class (stable)
- `avui::ViewLifecycleMode` — enum (stable)
- `avui::ViewModeError` — class (stable)
- `avui::ViewRegistry` — class (stable)
- `avui::ViewRegistryError` — class (stable)
- `avui::ViewState` — enum (stable)
- `avui::ViewTransition` — struct (stable)
- `avui::to_string` — function (stable)

## `avui/runtime/widget_worker.hpp`

[Open header](../../cpp/include/avui/runtime/widget_worker.hpp)

- `avui::WidgetWorkerCompletion` — struct (stable)
- `avui::WidgetWorkerCounters` — struct (stable)
- `avui::WidgetWorkerErrorCode` — enum (stable)
- `avui::WidgetWorkerFacility` — class (stable)
- `avui::WidgetWorkerFunction` — alias (stable)
- `avui::WidgetWorkerRegistration` — class (stable)
- `avui::WidgetWorkerRegistrationResult` — struct (stable)
- `avui::WidgetWorkerRegistry` — class (stable)
- `avui::WidgetWorkerSubmission` — struct (stable)
- `avui::WorkerEventCounters` — struct (provisional)
- `avui::WorkerEventObserver` — alias (provisional)
- `avui::WorkerLifecycleRecord` — struct (provisional)
- `avui::WorkerProgressCounters` — struct (provisional)
- `avui::WorkerProgressObserver` — alias (provisional)
- `avui::WorkerProgressRecord` — struct (provisional)
- `avui::WorkerProgressReporter` — alias (provisional)
- `avui::WorkerSnapshot` — struct (provisional)
- `avui::WorkerState` — enum (provisional)
- `avui::canonical_worker_event` — function (provisional)
- `avui::canonical_worker_progress` — function (provisional)
- `avui::current_worker_progress` — function (provisional)
- `avui::kMaxWorkerDeadlineMs` — value (provisional)
- `avui::kMaxWorkerGroupChars` — value (provisional)
- `avui::kMaxWorkerNameChars` — value (provisional)
- `avui::kMaxWorkerObservers` — value (provisional)
- `avui::kWidgetWorkerDefaultCompletionTimeoutMs` — value (stable)
- `avui::kWidgetWorkerMaxDepth` — value (stable)
- `avui::kWidgetWorkerMaxNodes` — value (stable)
- `avui::kWidgetWorkerMaxValueBytes` — value (stable)
- `avui::kWorkerCensusBound` — value (provisional)
- `avui::to_string` — function (stable)
- `avui::truncated_worker_text` — function (provisional)
- `avui::valid_widget_worker_qualified_name` — function (stable)
- `avui::worker_event_document` — function (provisional)
- `avui::worker_progress_document` — function (provisional)
- `avui::worker_state_terminal` — function (provisional)
- `avui::worker_transition_allowed` — function (provisional)

## `avui/runtime/worker_process.hpp`

[Open header](../../cpp/include/avui/runtime/worker_process.hpp)

- `avui::ViewWorkerChildConnection` — class (stable)
- `avui::ViewWorkerProcessError` — class (stable)
- `avui::ViewWorkerProcessOptions` — struct (stable)
- `avui::WindowsViewWorkerChildConnection` — class (stable)
- `avui::WindowsViewWorkerLauncher` — alias (stable)
- `avui::WindowsViewWorkerOwnedProcess` — class (stable)
- `avui::WindowsWorkerRead` — struct (stable)
- `avui::WindowsWorkerReadStatus` — enum (stable)
- `avui::kViewWorkerIpcFd` — value (stable)
- `avui::kViewWorkerIpcFdEnv` — value (stable)
- `avui::kViewWorkerParentPidEnv` — value (stable)
- `avui::kViewWorkerPeerIdEnv` — value (stable)
- `avui::kViewWorkerViewIdEnv` — value (stable)
- `avui::kWindowsViewWorkerIpcReadHandleEnv` — value (stable)
- `avui::kWindowsViewWorkerIpcWriteHandleEnv` — value (stable)
- `avui::kWindowsViewWorkerParentPidEnv` — value (stable)
- `avui::kWindowsViewWorkerPeerIdEnv` — value (stable)
- `avui::kWindowsViewWorkerViewIdEnv` — value (stable)
- `avui::make_posix_view_worker_spawner` — function (stable)
- `avui::make_windows_view_worker_spawner` — function (stable)

## `avui/runtime/worker_supervisor.hpp`

[Open header](../../cpp/include/avui/runtime/worker_supervisor.hpp)

- `avui::ViewWorkerConfig` — struct (stable)
- `avui::ViewWorkerExit` — struct (stable)
- `avui::ViewWorkerStatus` — enum (stable)
- `avui::ViewWorkerSupervisor` — class (stable)
- `avui::ViewWorkerSupervisorError` — class (stable)
- `avui::ViewWorkerTransport` — class (stable)
- `avui::ViewWorkerTransportCallbacks` — struct (stable)
- `avui::to_string` — function (stable)

## `avui/secrets/provider.hpp`

[Open header](../../cpp/include/avui/secrets/provider.hpp)

- `avui::secrets::SecretError` — enum (stable)
- `avui::secrets::SecretProbeResult` — struct (stable)
- `avui::secrets::SecretProvider` — class (stable)
- `avui::secrets::SecretResolutionError` — struct (stable)
- `avui::secrets::SecretResolutionLimits` — struct (stable)
- `avui::secrets::SecretResolver` — class (stable)
- `avui::secrets::SecretResult` — class (stable)
- `avui::secrets::resolution_error_message` — function (stable)
- `avui::secrets::to_string` — function (stable)

## `avui/secrets/value.hpp`

[Open header](../../cpp/include/avui/secrets/value.hpp)

- `avui::secrets::SecretResolutionError` — struct (provisional)
- `avui::secrets::SecretResolver` — class (provisional)
- `avui::secrets::SecretRevealAuditSink` — class (provisional)
- `avui::secrets::SecretRevealAuthority` — class (provisional)
- `avui::secrets::SecretRevealError` — enum (provisional)
- `avui::secrets::SecretRevealEvent` — struct (provisional)
- `avui::secrets::SecretRevealLimits` — struct (provisional)
- `avui::secrets::SecretRevealScope` — class (provisional)
- `avui::secrets::SecretRevealToken` — class (provisional)
- `avui::secrets::SecretValue` — class (provisional)
- `avui::secrets::detail::ScopeCore` — struct (internal)
- `avui::secrets::from_json` — function (provisional)
- `avui::secrets::kSecretMask` — value (provisional)
- `avui::secrets::operator!=` — function (provisional)
- `avui::secrets::operator<<` — function (provisional)
- `avui::secrets::operator==` — function (provisional)
- `avui::secrets::resolve_masked_reference` — function (provisional)
- `avui::secrets::to_json` — function (provisional)
- `avui::secrets::to_string` — function (provisional)

## `avui/style/engine.hpp`

[Open header](../../cpp/include/avui/style/engine.hpp)

- `avui::style::StyleEngine` — class (stable)
- `avui::style::kMaxScopeOverflowDiagnostics` — value (provisional)
- `avui::style::kMaxThemeScopeDepth` — value (provisional)
- `avui::style::kMaxThemeScopes` — value (provisional)

## `avui/style/markup.hpp`

[Open header](../../cpp/include/avui/style/markup.hpp)

- `avui::style::MarkupResult` — struct (stable)
- `avui::style::MarkupSpan` — struct (stable)
- `avui::style::kMaxMarkupDepth` — value (stable)
- `avui::style::kMaxMarkupDiagnostics` — value (stable)
- `avui::style::parse_markup` — function (stable)

## `avui/style/resolve.hpp`

[Open header](../../cpp/include/avui/style/resolve.hpp)

- `avui::style::overlay_holds` — function (stable)
- `avui::style::resolve_base` — function (stable)
- `avui::style::resolve_part` — function (stable)

## `avui/style/selector.hpp`

[Open header](../../cpp/include/avui/style/selector.hpp)

- `avui::style::SelectorResult` — struct (stable)
- `avui::style::StyleSelector` — class (stable)
- `avui::style::compile_selector` — function (stable)
- `avui::style::kMaxSelectorCompounds` — value (stable)
- `avui::style::kMaxSelectorLength` — value (stable)

## `avui/style/theme.hpp`

[Open header](../../cpp/include/avui/style/theme.hpp)

- `avui::style::BorderWeight` — enum (stable)
- `avui::style::ClassRule` — struct (stable)
- `avui::style::CompiledTheme` — struct (stable)
- `avui::style::GlyphSet` — struct (stable)
- `avui::style::GlyphSetKind` — enum (stable)
- `avui::style::StateIndicator` — struct (stable)
- `avui::style::StateOverlay` — enum (stable)
- `avui::style::TagRule` — struct (stable)
- `avui::style::Theme` — struct (stable)
- `avui::style::ThemeCompileResult` — struct (stable)
- `avui::style::border_weight_from_name` — function (stable)
- `avui::style::border_weight_name` — function (stable)
- `avui::style::builtin_theme_names` — function (stable)
- `avui::style::compile_theme` — function (stable)
- `avui::style::derive_theme` — function (provisional)
- `avui::style::glyph_set_kind_from_name` — function (stable)
- `avui::style::glyph_set_kind_name` — function (stable)
- `avui::style::kLuminositySpread` — value (provisional)
- `avui::style::kStateOverlayCount` — value (stable)
- `avui::style::load_builtin_theme` — function (stable)
- `avui::style::select_glyph_set` — function (stable)
- `avui::style::state_overlay_from_name` — function (stable)
- `avui::style::state_overlay_name` — function (stable)

## `avui/style/tokens.hpp`

[Open header](../../cpp/include/avui/style/tokens.hpp)

- `avui::style::ColorRef` — struct (stable)
- `avui::style::DiagSeverity` — enum (stable)
- `avui::style::Diagnostic` — struct (stable)
- `avui::style::StylePatch` — struct (stable)
- `avui::style::TokenTable` — class (stable)
- `avui::style::kMaxStyleDiagnosticBytes` — value (stable)
- `avui::style::kMaxStyleDiagnostics` — value (stable)
- `avui::style::kMaxStyleTokens` — value (stable)
- `avui::style::kTokenFocusBorder` — value (stable)
- `avui::style::kTokenStatusError` — value (stable)
- `avui::style::kTokenSurfaceDefault` — value (stable)
- `avui::style::kTokenTextPrimary` — value (stable)
- `avui::style::normalize_token_name` — function (stable)
- `avui::style::resolve_patch` — function (stable)
- `avui::style::valid_token_name` — function (stable)

## `avui/tags/group_operations.hpp`

[Open header](../../cpp/include/avui/tags/group_operations.hpp)

- `avui::Widget` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::commands::CommandRegistry` — class (stable)
- `avui::tags::GroupAuthorityCheck` — alias (stable)
- `avui::tags::GroupAuthorityVerdict` — enum (stable)
- `avui::tags::GroupAuthorizationDecision` — struct (stable)
- `avui::tags::GroupCommandAuthority` — struct (stable)
- `avui::tags::GroupOperationError` — class (stable)
- `avui::tags::GroupOperations` — class (stable)
- `avui::tags::GroupResult` — struct (stable)
- `avui::tags::GroupSnapshotResult` — struct (stable)
- `avui::tags::GroupTargetRecord` — struct (stable)
- `avui::tags::GroupTargetStatus` — enum (stable)
- `avui::tags::ScopedGroupAuthority` — class (stable)
- `avui::tags::SelectionSet` — class (stable)
- `avui::tags::Tag` — class (stable)
- `avui::tags::kGrantCommandInvoke` — value (stable)
- `avui::tags::kGrantProviderExec` — value (stable)
- `avui::tags::kGroupExportCommand` — value (stable)
- `avui::tags::kGroupSnapshotSectionSchema` — value (stable)
- `avui::tags::kGroupSnapshotSectionVersion` — value (stable)
- `avui::tags::kMaxGroupCommandTargets` — value (stable)
- `avui::tags::required_group_grant` — function (stable)
- `avui::tags::to_string` — function (stable)

## `avui/tags/index.hpp`

[Open header](../../cpp/include/avui/tags/index.hpp)

- `avui::tags::QueryPlan` — struct (stable)
- `avui::tags::QueryResult` — struct (stable)
- `avui::tags::TagIndex` — class (stable)

## `avui/tags/predicate.hpp`

[Open header](../../cpp/include/avui/tags/predicate.hpp)

- `avui::tags::Atom` — struct (stable)
- `avui::tags::AtomKind` — enum (stable)
- `avui::tags::CombinedResult` — struct (stable)
- `avui::tags::CombinedSelector` — struct (stable)
- `avui::tags::CompileResult` — struct (stable)
- `avui::tags::DiagSeverity` — enum (stable)
- `avui::tags::Diagnostic` — struct (stable)
- `avui::tags::EventPattern` — struct (stable)
- `avui::tags::Expr` — struct (stable)
- `avui::tags::Matcher` — class (stable)
- `avui::tags::TaggableNode` — class (stable)
- `avui::tags::TypeRegistry` — class (stable)
- `avui::tags::compile_combined` — function (stable)
- `avui::tags::compile_query` — function (stable)
- `avui::tags::compile_widget_targeting` — function (stable)
- `avui::tags::describe` — function (stable)
- `avui::tags::is_known_pseudo_state` — function (stable)
- `avui::tags::kMaxOrAlternatives` — value (stable)
- `avui::tags::kMaxQueryAtoms` — value (stable)
- `avui::tags::kMaxQueryDepth` — value (stable)
- `avui::tags::kMaxQueryLength` — value (stable)
- `avui::tags::kNoPosition` — value (stable)
- `avui::tags::kPseudoStates` — value (stable)

## `avui/tags/selection.hpp`

[Open header](../../cpp/include/avui/tags/selection.hpp)

- `avui::Application` — class (stable)
- `avui::tags::SelectionAddressResolver` — alias (stable)
- `avui::tags::SelectionError` — class (stable)
- `avui::tags::SelectionManager` — class (stable)
- `avui::tags::SelectionMember` — struct (stable)
- `avui::tags::SelectionMode` — enum (stable)
- `avui::tags::SelectionSet` — class (stable)
- `avui::tags::SelectionStats` — struct (stable)
- `avui::tags::to_string` — function (stable)

## `avui/tags/tag.hpp`

[Open header](../../cpp/include/avui/tags/tag.hpp)

- `avui::tags::Provenance` — enum (stable)
- `avui::tags::Tag` — class (stable)
- `avui::tags::TagAssignment` — struct (stable)
- `avui::tags::TagError` — class (stable)
- `avui::tags::is_framework_namespace` — function (stable)
- `avui::tags::is_reserved_namespace` — function (stable)
- `avui::tags::kMaxSegmentLength` — value (stable)
- `avui::tags::kMaxTagLength` — value (stable)
- `avui::tags::normalize_tag` — function (stable)
- `avui::tags::provenance_from_string` — function (stable)
- `avui::tags::to_string` — function (stable)
- `avui::tags::validate_assignment` — function (stable)

## `avui/testing/clock.hpp`

[Open header](../../cpp/include/avui/testing/clock.hpp)

- `avui::testing::ClockNonMonotonicError` — class (provisional)
- `avui::testing::advance_to` — function (provisional)

## `avui/testing/golden.hpp`

[Open header](../../cpp/include/avui/testing/golden.hpp)

- `avui::testing::GoldenDiffError` — class (provisional)
- `avui::testing::TrailingSpacePolicy` — alias (provisional)
- `avui::testing::assert_display_list` — function (provisional)
- `avui::testing::assert_frame_sequence` — function (provisional)
- `avui::testing::assert_plain_text` — function (provisional)

## `avui/testing/harness.hpp`

[Open header](../../cpp/include/avui/testing/harness.hpp)

- `avui::testing::HarnessPointerOutOfBoundsError` — class (provisional)
- `avui::testing::HarnessSettleTimeoutError` — class (provisional)
- `avui::testing::HeadlessConfig` — alias (provisional)
- `avui::testing::HeadlessHarness` — class (provisional)
- `avui::testing::HeadlessHarnessConfig` — struct (provisional)
- `avui::testing::PointerReport` — struct (provisional)
- `avui::testing::PointerVerb` — enum (provisional)
- `avui::testing::TrailingSpacePolicy` — alias (provisional)
- `avui::testing::to_string` — function (provisional)

## `avui/testing/observe.hpp`

[Open header](../../cpp/include/avui/testing/observe.hpp)

- `avui::testing::EventTap` — class (provisional)
- `avui::testing::observe_events` — function (provisional)

## `avui/testing/testing.hpp`

[Open header](../../cpp/include/avui/testing/testing.hpp)

- `avui::testing::Event` — alias (provisional)
- `avui::testing::HeadlessBackend` — alias (provisional)
- `avui::testing::TestProvider` — alias (provisional)
- `avui::testing::TestStep` — alias (provisional)
- `avui::testing::TestStepKind` — alias (provisional)
- `avui::testing::VirtualClock` — alias (provisional)

## `avui/testing/vt_screen.hpp`

[Open header](../../cpp/include/avui/testing/vt_screen.hpp)

- `avui::testing::VtScreen` — class (provisional)

## `avui/text/grapheme.hpp`

[Open header](../../cpp/include/avui/text/grapheme.hpp)

- `avui::text::GraphemeCluster` — struct (stable)
- `avui::text::grapheme_clusters` — function (stable)
- `avui::text::grapheme_count` — function (stable)
- `avui::text::graphemes` — function (stable)

## `avui/text/positions.hpp`

[Open header](../../cpp/include/avui/text/positions.hpp)

- `avui::text::ByteDomain` — struct (stable)
- `avui::text::ByteIndex` — alias (stable)
- `avui::text::CellDomain` — struct (stable)
- `avui::text::CellIndex` — alias (stable)
- `avui::text::CodePointDomain` — struct (stable)
- `avui::text::CodePointIndex` — alias (stable)
- `avui::text::GraphemeDomain` — struct (stable)
- `avui::text::GraphemeIndex` — alias (stable)
- `avui::text::PositionError` — enum (stable)
- `avui::text::PositionResult` — struct (stable)
- `avui::text::TextIndex` — class (stable)
- `avui::text::byte_to_cell` — function (stable)
- `avui::text::byte_to_code_point` — function (stable)
- `avui::text::byte_to_grapheme` — function (stable)
- `avui::text::cell_to_byte` — function (stable)
- `avui::text::cell_to_grapheme` — function (stable)
- `avui::text::code_point_to_byte` — function (stable)
- `avui::text::code_point_to_grapheme` — function (stable)
- `avui::text::detail::ClusterMapEntry` — struct (internal)
- `avui::text::detail::cluster_map` — function (internal)
- `avui::text::detail::fail` — function (internal)
- `avui::text::grapheme_to_byte` — function (stable)
- `avui::text::grapheme_to_cell` — function (stable)
- `avui::text::grapheme_to_code_point` — function (stable)

## `avui/text/sanitize.hpp`

[Open header](../../cpp/include/avui/text/sanitize.hpp)

- `avui::text::ControlPolicy` — enum (stable)
- `avui::text::SanitizeOptions` — struct (stable)
- `avui::text::sanitize` — function (stable)

## `avui/text/styled_sanitize.hpp`

[Open header](../../cpp/include/avui/text/styled_sanitize.hpp)

- `avui::text::StyledText` — struct (stable)
- `avui::text::StyledTextSpan` — struct (stable)
- `avui::text::apply_sgr` — function (provisional)
- `avui::text::sanitize_sgr` — function (stable)

## `avui/text/unicode_impl.hpp`

[Open header](../../cpp/include/avui/text/unicode_impl.hpp)

- `avui::text::UnicodeImplementation` — enum (provisional)
- `avui::text::UnicodeImplementationInfo` — struct (provisional)
- `avui::text::kPinnedUnicodeVersion` — value (provisional)
- `avui::text::unicode_implementation_info` — function (provisional)
- `avui::text::verify_unicode_runtime` — function (provisional)

## `avui/text/utf8.hpp`

[Open header](../../cpp/include/avui/text/utf8.hpp)

- `avui::text::DecodeResult` — struct (stable)
- `avui::text::DecodeStatus` — enum (stable)
- `avui::text::Utf8Decoder` — class (stable)
- `avui::text::decode_one` — function (stable)
- `avui::text::decode_to_utf32` — function (stable)
- `avui::text::encode_one` — function (stable)
- `avui::text::is_valid_utf8` — function (stable)
- `avui::text::kReplacementChar` — value (stable)

## `avui/text/width.hpp`

[Open header](../../cpp/include/avui/text/width.hpp)

- `avui::text::GraphemeSpan` — struct (provisional)
- `avui::text::TextPolicy` — struct (stable)
- `avui::text::code_point_width` — function (stable)
- `avui::text::grapheme_spans` — function (provisional)
- `avui::text::grapheme_width` — function (stable)
- `avui::text::text_width` — function (stable)

## `avui/widget/presentation.hpp`

[Open header](../../cpp/include/avui/widget/presentation.hpp)

- `avui::DataWidget` — class (stable)
- `avui::Freshness` — enum (stable)
- `avui::PresentationState` — enum (stable)
- `avui::PresentationStateMachine` — class (stable)
- `avui::kDegradedMarker` — value (stable)
- `avui::kDeniedMarker` — value (stable)
- `avui::kEmptyPlaceholder` — value (stable)
- `avui::kErrorMarker` — value (stable)
- `avui::kLoadingPlaceholder` — value (stable)
- `avui::kSpinnerTickMs` — value (stable)
- `avui::kStaleMarker` — value (stable)
- `avui::kUnavailableMarker` — value (stable)
- `avui::presentation_for_freshness` — function (stable)
- `avui::to_string` — function (stable)

## `avui/widget/property.hpp`

[Open header](../../cpp/include/avui/widget/property.hpp)

- `avui::InvalidationClass` — enum (stable)
- `avui::Property` — class (stable)
- `avui::PropertyAssignStatus` — enum (stable)
- `avui::PropertyBase` — class (stable)
- `avui::PropertyCoordinator` — class (stable)
- `avui::PropertyDeclaration` — struct (stable)
- `avui::PropertyError` — class (stable)
- `avui::PropertyTransaction` — class (stable)
- `avui::kMaxObserverChainDepth` — value (stable)
- `avui::to_string` — function (stable)

## `avui/widget/registry.hpp`

[Open header](../../cpp/include/avui/widget/registry.hpp)

- `avui::RegistrationResult` — struct (stable)
- `avui::WidgetRegistration` — struct (stable)
- `avui::WidgetRegistry` — class (stable)
- `avui::registered_type_spelling` — function (stable)
- `avui::registry::default_widget_registry` — function (stable)
- `avui::registry::register_widget` — function (stable)
- `avui::valid_widget_name` — function (stable)

## `avui/widget/semantic_tree.hpp`

[Open header](../../cpp/include/avui/widget/semantic_tree.hpp)

- `avui::SemanticTree` — class (stable)
- `avui::Widget` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::kSemanticTreeSchema` — value (stable)

## `avui/widget/widget.hpp`

[Open header](../../cpp/include/avui/widget/widget.hpp)

- `avui::DuplicateIdError` — class (stable)
- `avui::Scope` — class (stable)
- `avui::Widget` — class (stable)
- `avui::WidgetConfig` — struct (stable)
- `avui::WidgetError` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::style::CompiledTheme` — struct (stable)

## `avui/widget/widget_tree.hpp`

[Open header](../../cpp/include/avui/widget/widget_tree.hpp)

- `avui::WidgetRegistry` — class (stable)
- `avui::WidgetTree` — class (stable)
- `avui::WidgetWorkerFacility` — class (stable)
- `avui::control::ApprovalRegistry` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::data::BindingEngine` — class (stable)
- `avui::data::ProviderManager` — class (stable)
- `avui::data::TransformRegistry` — class (stable)
- `avui::input::CompletionService` — class (stable)
- `avui::kWidgetHookRecoveryBacklog` — value (stable)
- `avui::kWidgetHookRecoveryMs` — value (stable)
- `avui::persistence::ExportService` — class (stable)
- `avui::widgets::AgentCompletionRegistry` — class (stable)
- `avui::widgets::AgentTaskActionService` — class (stable)
- `avui::widgets::ApprovalPreviewService` — class (stable)
- `avui::widgets::CanvasRendererRegistry` — class (stable)
- `avui::widgets::ClipboardService` — class (stable)
- `avui::widgets::ComposerExternalEditorService` — class (stable)
- `avui::widgets::DiffReviewActionService` — class (stable)
- `avui::widgets::ItemRendererRegistry` — class (stable)
- `avui::widgets::ModalConfirmationService` — class (stable)
- `avui::widgets::PromptTemplateRegistry` — class (stable)
- `avui::widgets::TextValidatorRegistry` — class (stable)
- `avui::widgets::ToolActionService` — class (stable)

## `avui/widgets/agent_approval.hpp`

[Open header](../../cpp/include/avui/widgets/agent_approval.hpp)

- `avui::widgets::AgentApproval` — class (provisional)
- `avui::widgets::AgentDiffView` — class (provisional)
- `avui::widgets::ApprovalPreview` — struct (provisional)
- `avui::widgets::ApprovalPreviewKind` — enum (provisional)
- `avui::widgets::ApprovalPreviewService` — class (provisional)
- `avui::widgets::Button` — class (provisional)
- `avui::widgets::TextView` — class (provisional)

## `avui/widgets/agent_composer.hpp`

[Open header](../../cpp/include/avui/widgets/agent_composer.hpp)

- `avui::RuntimeSession` — class (provisional)
- `avui::widgets::AgentCompletionCandidate` — struct (provisional)
- `avui::widgets::AgentCompletionRegistry` — class (provisional)
- `avui::widgets::AgentCompletionRequest` — struct (provisional)
- `avui::widgets::AgentCompletionResult` — struct (provisional)
- `avui::widgets::AgentComposer` — class (provisional)
- `avui::widgets::AgentComposerConfig` — struct (provisional)
- `avui::widgets::CallbackComposerExternalEditor` — class (provisional)
- `avui::widgets::ComposerExternalEditorService` — class (provisional)
- `avui::widgets::ComposerPasteRegion` — struct (provisional)
- `avui::widgets::ManagedComposerExternalEditor` — class (provisional)
- `avui::widgets::PromptTemplateAsset` — struct (provisional)
- `avui::widgets::PromptTemplateRegistry` — class (provisional)
- `avui::widgets::kDefaultComposerCompletionBudgetMs` — value (provisional)
- `avui::widgets::kDefaultComposerCompletionCandidates` — value (provisional)
- `avui::widgets::kDefaultComposerHistoryCapacity` — value (provisional)
- `avui::widgets::kDefaultComposerPasteBytes` — value (provisional)
- `avui::widgets::kDefaultComposerSubmissionTimeoutMs` — value (provisional)
- `avui::widgets::kDefaultComposerUndoBytes` — value (provisional)
- `avui::widgets::kDefaultComposerUndoCapacity` — value (provisional)
- `avui::widgets::kMaximumComposerPasteBytes` — value (provisional)

## `avui/widgets/agent_diff_view.hpp`

[Open header](../../cpp/include/avui/widgets/agent_diff_view.hpp)

- `avui::widgets::AgentDiffModel` — class (provisional)
- `avui::widgets::AgentDiffView` — class (provisional)
- `avui::widgets::AgentDiffViewConfig` — struct (provisional)
- `avui::widgets::DiffChangedSpan` — struct (provisional)
- `avui::widgets::DiffHunk` — struct (provisional)
- `avui::widgets::DiffLine` — struct (provisional)
- `avui::widgets::DiffLineKind` — enum (provisional)
- `avui::widgets::DiffReviewActionService` — class (provisional)
- `avui::widgets::DiffReviewRequest` — struct (provisional)
- `avui::widgets::DiffViewMode` — enum (provisional)
- `avui::widgets::diff_view_mode_from_string` — function (provisional)
- `avui::widgets::kDefaultDiffContextLines` — value (provisional)
- `avui::widgets::kDefaultDiffMaxBytes` — value (provisional)
- `avui::widgets::kDefaultDiffMaxHunks` — value (provisional)
- `avui::widgets::kDefaultDiffMaxLineBytes` — value (provisional)
- `avui::widgets::kDefaultDiffMaxLines` — value (provisional)
- `avui::widgets::kDefaultDiffProjectionHunks` — value (provisional)
- `avui::widgets::kDefaultDiffProjectionLines` — value (provisional)
- `avui::widgets::to_string` — function (provisional)

## `avui/widgets/agent_graph.hpp`

[Open header](../../cpp/include/avui/widgets/agent_graph.hpp)

- `avui::events::Router` — class (provisional)
- `avui::focus::FocusManager` — class (provisional)
- `avui::widgets::AgentGraph` — class (provisional)
- `avui::widgets::AgentGraphConfig` — struct (provisional)
- `avui::widgets::AgentGraphModel` — class (provisional)
- `avui::widgets::AgentGraphNode` — struct (provisional)
- `avui::widgets::AgentGraphNodeKind` — enum (provisional)
- `avui::widgets::AgentTaskActionService` — class (provisional)
- `avui::widgets::AgentTaskState` — enum (provisional)
- `avui::widgets::agent_task_state_from_string` — function (provisional)
- `avui::widgets::agent_task_state_marker` — function (provisional)
- `avui::widgets::kAgentGraphDetailMaxLines` — value (provisional)
- `avui::widgets::kAgentGraphDetailMinLineBytes` — value (provisional)
- `avui::widgets::kDefaultAgentGraphMaxEdges` — value (provisional)
- `avui::widgets::kDefaultAgentGraphMaxNodeBytes` — value (provisional)
- `avui::widgets::kDefaultAgentGraphMaxNodes` — value (provisional)
- `avui::widgets::kDefaultAgentGraphMaxTotalBytes` — value (provisional)
- `avui::widgets::kMaxAgentGraphEdges` — value (provisional)
- `avui::widgets::kMaxAgentGraphIdentityBytes` — value (provisional)
- `avui::widgets::kMaxAgentGraphNodeBytes` — value (provisional)
- `avui::widgets::kMaxAgentGraphNodes` — value (provisional)
- `avui::widgets::kMaxAgentGraphObservers` — value (provisional)
- `avui::widgets::kMaxAgentGraphTagsPerNode` — value (provisional)
- `avui::widgets::kMaxAgentGraphTotalBytes` — value (provisional)
- `avui::widgets::to_string` — function (provisional)

## `avui/widgets/agent_participants.hpp`

[Open header](../../cpp/include/avui/widgets/agent_participants.hpp)

- `avui::events::Router` — class (provisional)
- `avui::focus::FocusManager` — class (provisional)
- `avui::widgets::ParticipantDirectory` — class (provisional)
- `avui::widgets::ParticipantEntry` — struct (provisional)
- `avui::widgets::ParticipantPane` — class (provisional)
- `avui::widgets::kDefaultParticipantCapacity` — value (provisional)
- `avui::widgets::kMaxParticipantCapacity` — value (provisional)
- `avui::widgets::kMaxParticipantContextNoteBytes` — value (provisional)
- `avui::widgets::kMaxParticipantFieldBytes` — value (provisional)
- `avui::widgets::kMaxParticipantLabelBytes` — value (provisional)
- `avui::widgets::kMaxParticipantObservers` — value (provisional)
- `avui::widgets::kMaxSpeakerIdBytes` — value (provisional)
- `avui::widgets::kParticipantDetailMaxLines` — value (provisional)
- `avui::widgets::kParticipantDetailMinLineBytes` — value (provisional)

## `avui/widgets/agent_tool_inspector.hpp`

[Open header](../../cpp/include/avui/widgets/agent_tool_inspector.hpp)

- `avui::widgets::AgentToolInspector` — class (provisional)
- `avui::widgets::AgentToolInspectorConfig` — struct (provisional)
- `avui::widgets::AgentToolInspectorModel` — class (provisional)
- `avui::widgets::AgentToolInspectorStream` — class (provisional)
- `avui::widgets::ToolActionService` — class (provisional)
- `avui::widgets::ToolCallRecord` — struct (provisional)
- `avui::widgets::ToolCallStatus` — enum (provisional)
- `avui::widgets::kDefaultToolCallCapacity` — value (provisional)
- `avui::widgets::kDefaultToolDetailBytes` — value (provisional)
- `avui::widgets::kDefaultToolPreviewBytes` — value (provisional)
- `avui::widgets::kDefaultToolTotalBytes` — value (provisional)
- `avui::widgets::to_string` — function (provisional)
- `avui::widgets::tool_call_status_from_string` — function (provisional)

## `avui/widgets/agent_transcript.hpp`

[Open header](../../cpp/include/avui/widgets/agent_transcript.hpp)

- `avui::widgets::AgentTranscript` — class (provisional)
- `avui::widgets::AgentTranscriptConfig` — struct (provisional)
- `avui::widgets::AgentTranscriptModel` — class (provisional)
- `avui::widgets::AgentTranscriptStream` — class (provisional)
- `avui::widgets::SpeakerKind` — enum (provisional)
- `avui::widgets::TranscriptBlock` — struct (provisional)
- `avui::widgets::TranscriptChange` — struct (provisional)
- `avui::widgets::TranscriptChangeKind` — enum (provisional)
- `avui::widgets::TranscriptRole` — enum (provisional)
- `avui::widgets::TranscriptSpeaker` — struct (provisional)
- `avui::widgets::TranscriptStatus` — enum (provisional)
- `avui::widgets::TranscriptTimestampMode` — enum (provisional)
- `avui::widgets::kDefaultTranscriptBlockBytes` — value (provisional)
- `avui::widgets::kDefaultTranscriptBlocks` — value (provisional)
- `avui::widgets::kDefaultTranscriptTotalBytes` — value (provisional)
- `avui::widgets::kDefaultTranscriptTotalLines` — value (provisional)
- `avui::widgets::speaker_kind_from_string` — function (provisional)
- `avui::widgets::speaker_kind_marker` — function (provisional)
- `avui::widgets::to_string` — function (provisional)
- `avui::widgets::transcript_role_from_string` — function (provisional)
- `avui::widgets::transcript_status_from_string` — function (provisional)
- `avui::widgets::transcript_timestamp_mode_from_string` — function (provisional)

## `avui/widgets/builtins.hpp`

[Open header](../../cpp/include/avui/widgets/builtins.hpp)

- `avui::widgets::builtin_widget_config_schemas` — function (provisional)
- `avui::widgets::builtin_widget_names` — function (provisional)
- `avui::widgets::register_builtin_widgets` — function (provisional)

## `avui/widgets/button.hpp`

[Open header](../../cpp/include/avui/widgets/button.hpp)

- `avui::widgets::Button` — class (stable)
- `avui::widgets::ButtonVariant` — enum (stable)
- `avui::widgets::ConfirmationRequest` — struct (stable)
- `avui::widgets::ModalConfirmationService` — class (stable)
- `avui::widgets::kButtonConfirmationDeliveryPollMs` — value (stable)

## `avui/widgets/canvas_widget.hpp`

[Open header](../../cpp/include/avui/widgets/canvas_widget.hpp)

- `avui::widgets::CanvasMeasureCallback` — alias (provisional)
- `avui::widgets::CanvasPaintCallback` — alias (provisional)
- `avui::widgets::CanvasRenderContext` — struct (provisional)
- `avui::widgets::CanvasRendererMetadata` — struct (provisional)
- `avui::widgets::CanvasRendererRegistration` — struct (provisional)
- `avui::widgets::CanvasRendererRegistrationResult` — struct (provisional)
- `avui::widgets::CanvasRendererRegistry` — class (provisional)
- `avui::widgets::CanvasWidget` — class (provisional)
- `avui::widgets::kMaxCanvasAccessibilityBytes` — value (provisional)
- `avui::widgets::kMaxCanvasOriginBytes` — value (provisional)
- `avui::widgets::kMaxCanvasRendererName` — value (provisional)
- `avui::widgets::kMaxCanvasRenderers` — value (provisional)
- `avui::widgets::kMaxCanvasStyleParts` — value (provisional)

## `avui/widgets/choice_surfaces.hpp`

[Open header](../../cpp/include/avui/widgets/choice_surfaces.hpp)

- `avui::widgets::ChoicePopupLayer` — class (provisional)
- `avui::widgets::ChoicePopupPanel` — class (provisional)
- `avui::widgets::ChoiceSurface` — class (provisional)
- `avui::widgets::ChoiceSurfaceKind` — enum (provisional)
- `avui::widgets::CommandPalette` — class (provisional)
- `avui::widgets::Menu` — class (provisional)
- `avui::widgets::OperationsPaletteBinding` — class (provisional)
- `avui::widgets::Select` — class (provisional)
- `avui::widgets::kMaxPaletteArgumentFields` — value (provisional)
- `avui::widgets::kMaxPaletteArgumentTotalBytes` — value (provisional)
- `avui::widgets::kMaxPaletteArgumentValueBytes` — value (provisional)
- `avui::widgets::kMaxPopupRows` — value (provisional)

## `avui/widgets/completion_menu.hpp`

[Open header](../../cpp/include/avui/widgets/completion_menu.hpp)

- `avui::widgets::CompletionMenu` — class (stable)
- `avui::widgets::CompletionMenuConfig` — struct (stable)

## `avui/widgets/containers.hpp`

[Open header](../../cpp/include/avui/widgets/containers.hpp)

- `avui::commands::CommandRegistry` — class (provisional)
- `avui::events::Router` — class (provisional)
- `avui::widgets::ClippedContainer` — class (provisional)
- `avui::widgets::Dock` — class (stable)
- `avui::widgets::Flex` — class (provisional)
- `avui::widgets::Frame` — class (provisional)
- `avui::widgets::Grid` — class (provisional)
- `avui::widgets::Overlay` — class (stable)
- `avui::widgets::ScrollView` — class (stable)
- `avui::widgets::SplitPane` — class (provisional)
- `avui::widgets::Stack` — class (stable)
- `avui::widgets::Tabs` — class (provisional)
- `avui::widgets::detail::container_config` — function (internal)
- `avui::widgets::kMaxFrameDecorationBytes` — value (provisional)
- `avui::widgets::kMaxFramePadding` — value (provisional)
- `avui::widgets::kMaxSplitChildren` — value (provisional)
- `avui::widgets::kMaxTabChildren` — value (provisional)

## `avui/widgets/dev_inspector.hpp`

[Open header](../../cpp/include/avui/widgets/dev_inspector.hpp)

- `avui::widgets::DevInspectorWidget` — class (provisional)

## `avui/widgets/dialog.hpp`

[Open header](../../cpp/include/avui/widgets/dialog.hpp)

- `avui::widgets::Dialog` — class (provisional)
- `avui::widgets::DialogAction` — struct (provisional)
- `avui::widgets::DialogActionRole` — enum (provisional)
- `avui::widgets::DialogActionVariant` — enum (provisional)
- `avui::widgets::DialogActionWidget` — class (provisional)
- `avui::widgets::DialogBodyViewport` — class (provisional)
- `avui::widgets::DialogCloseResult` — struct (provisional)
- `avui::widgets::DialogConfirmationService` — class (provisional)
- `avui::widgets::DialogLayer` — class (provisional)
- `avui::widgets::DialogPanel` — class (provisional)
- `avui::widgets::DialogShowHandle` — class (provisional)

## `avui/widgets/form_controls.hpp`

[Open header](../../cpp/include/avui/widgets/form_controls.hpp)

- `avui::widgets::BooleanControl` — class (provisional)
- `avui::widgets::BooleanControlKind` — enum (provisional)
- `avui::widgets::Checkbox` — class (provisional)
- `avui::widgets::RadioGroup` — class (provisional)
- `avui::widgets::RadioOption` — struct (provisional)
- `avui::widgets::RadioSelectionModel` — class (provisional)
- `avui::widgets::Toggle` — class (provisional)
- `avui::widgets::kMaxFormLabelBytes` — value (provisional)
- `avui::widgets::kMaxRadioOptions` — value (provisional)
- `avui::widgets::kMaxRadioValueBytes` — value (provisional)

## `avui/widgets/label.hpp`

[Open header](../../cpp/include/avui/widgets/label.hpp)

- `avui::widgets::Label` — class (stable)
- `avui::widgets::LabelAlign` — enum (stable)
- `avui::widgets::MarqueeMode` — enum (stable)

## `avui/widgets/list_view.hpp`

[Open header](../../cpp/include/avui/widgets/list_view.hpp)

- `avui::widgets::ItemRendererRegistry` — class (stable)
- `avui::widgets::ListFilterCase` — enum (stable)
- `avui::widgets::ListFilterMode` — enum (stable)
- `avui::widgets::ListSelectionMode` — enum (stable)
- `avui::widgets::ListSortMode` — enum (stable)
- `avui::widgets::ListView` — class (stable)
- `avui::widgets::kMaxItemRendererNameBytes` — value (stable)
- `avui::widgets::kMaxItemRenderers` — value (stable)
- `avui::widgets::kMaxListDiagnosticBytes` — value (stable)
- `avui::widgets::kMaxListFilterBytes` — value (stable)
- `avui::widgets::kMaxListIndexRows` — value (stable)
- `avui::widgets::kMaxListIndexTextBytes` — value (stable)
- `avui::widgets::kMaxListRenderedItemBytes` — value (stable)
- `avui::widgets::kMaxListTypeaheadBytes` — value (stable)

## `avui/widgets/markdown_view.hpp`

[Open header](../../cpp/include/avui/widgets/markdown_view.hpp)

- `avui::widgets::default_markdown_registry` — function (provisional)
- `avui::widgets::kDefaultMarkdownBlockBytes` — value (provisional)
- `avui::widgets::kDefaultMarkdownBlocks` — value (provisional)
- `avui::widgets::kMarkdownHeadTruncatedMarker` — value (provisional)
- `avui::widgets::kMarkdownUnhighlightedSuffix` — value (provisional)
- `avui::widgets::kMarkdownUnknownPrefix` — value (provisional)
- `avui::widgets::kMaxMarkdownBlockBytes` — value (provisional)
- `avui::widgets::kMaxMarkdownBlockLines` — value (provisional)
- `avui::widgets::kMaxMarkdownBlocks` — value (provisional)
- `avui::widgets::kMaxMarkdownDiagnostics` — value (provisional)
- `avui::widgets::kMaxMarkdownHeadingLevel` — value (provisional)
- `avui::widgets::kMaxMarkdownHighlightAdapters` — value (provisional)
- `avui::widgets::kMaxMarkdownHighlightThemeBytes` — value (provisional)
- `avui::widgets::kMaxMarkdownInlineDepth` — value (provisional)
- `avui::widgets::kMaxMarkdownLanguageBytes` — value (provisional)
- `avui::widgets::kMaxMarkdownLinks` — value (provisional)
- `avui::widgets::kMaxMarkdownListDepth` — value (provisional)
- `avui::widgets::kMaxMarkdownOccupiedSlugs` — value (provisional)
- `avui::widgets::kMaxMarkdownPendingBytes` — value (provisional)
- `avui::widgets::kMaxMarkdownQuoteDepth` — value (provisional)
- `avui::widgets::kMaxMarkdownRenderers` — value (provisional)
- `avui::widgets::kMaxMarkdownSlugBytes` — value (provisional)
- `avui::widgets::kMaxMarkdownTocEntries` — value (provisional)
- `avui::widgets::kMinMarkdownBlockBytes` — value (provisional)
- `avui::widgets::kMinMarkdownBlocks` — value (provisional)
- `avui::widgets::markdown_binding_entry` — struct (provisional)
- `avui::widgets::markdown_block` — struct (provisional)
- `avui::widgets::markdown_block_kind` — enum (provisional)
- `avui::widgets::markdown_block_kind_from_string` — function (provisional)
- `avui::widgets::markdown_block_registry` — class (provisional)
- `avui::widgets::markdown_link` — struct (provisional)
- `avui::widgets::markdown_list_item` — struct (provisional)
- `avui::widgets::markdown_parser` — class (provisional)
- `avui::widgets::markdown_registry_result` — struct (provisional)
- `avui::widgets::markdown_rendered_line` — struct (provisional)
- `avui::widgets::markdown_renderer` — alias (provisional)
- `avui::widgets::markdown_renderer_entry` — struct (provisional)
- `avui::widgets::markdown_renderer_name` — function (provisional)
- `avui::widgets::markdown_toc_entry` — struct (provisional)
- `avui::widgets::markdown_view` — class (provisional)
- `avui::widgets::register_markdown_block` — function (provisional)
- `avui::widgets::register_markdown_highlight_adapter` — function (provisional)
- `avui::widgets::register_markdown_renderer` — function (provisional)
- `avui::widgets::to_string` — function (provisional)

## `avui/widgets/model_export.hpp`

[Open header](../../cpp/include/avui/widgets/model_export.hpp)

- `avui::Queue` — class (stable)
- `avui::Scheduler` — class (stable)
- `avui::Scope` — class (stable)
- `avui::control::AuditLog` — class (stable)
- `avui::widgets::WidgetExportController` — class (stable)
- `avui::widgets::model_export_command_schema` — function (stable)

## `avui/widgets/operations_palette.hpp`

[Open header](../../cpp/include/avui/widgets/operations_palette.hpp)

- `avui::WidgetTree` — class (provisional)
- `avui::control::ApprovalRegistry` — class (provisional)
- `avui::control::AuditLog` — class (provisional)
- `avui::data::ProviderManager` — class (provisional)
- `avui::widgets::CommandPalette` — class (provisional)
- `avui::widgets::OperationObjectKind` — enum (provisional)
- `avui::widgets::OperationsCapabilityStatus` — struct (provisional)
- `avui::widgets::OperationsPaletteBinding` — class (provisional)
- `avui::widgets::OperationsPaletteCatalog` — class (provisional)
- `avui::widgets::OperationsPaletteCommandPolicy` — class (provisional)
- `avui::widgets::OperationsPaletteCommandPolicyState` — struct (provisional)
- `avui::widgets::OperationsPaletteOptions` — struct (provisional)
- `avui::widgets::OperationsPaletteProjection` — struct (provisional)
- `avui::widgets::kDefaultOperationsCatalogItems` — value (provisional)
- `avui::widgets::kDefaultOperationsRecentCapacity` — value (provisional)
- `avui::widgets::kMaxOperationsCatalogItems` — value (provisional)
- `avui::widgets::kMaxOperationsRecentCapacity` — value (provisional)
- `avui::widgets::to_string` — function (provisional)

## `avui/widgets/progress_bar.hpp`

[Open header](../../cpp/include/avui/widgets/progress_bar.hpp)

- `avui::widgets::ProgressBar` — class (stable)
- `avui::widgets::ProgressClampPolicy` — enum (stable)
- `avui::widgets::ProgressOrientation` — enum (stable)

## `avui/widgets/spinner_catalog.hpp`

[Open header](../../cpp/include/avui/widgets/spinner_catalog.hpp)

- `avui::widgets::SpinnerRegistrationResult` — struct (stable)
- `avui::widgets::SpinnerRegistry` — class (stable)
- `avui::widgets::SpinnerSpec` — struct (stable)
- `avui::widgets::default_spinner_registry` — function (stable)
- `avui::widgets::kDefaultSpinnerName` — value (stable)
- `avui::widgets::kMaxSpinnerFrameBytes` — value (stable)
- `avui::widgets::kMaxSpinnerFrames` — value (stable)
- `avui::widgets::kMaxSpinnerIntervalFrames` — value (stable)
- `avui::widgets::kMaxSpinnerNameBytes` — value (stable)
- `avui::widgets::kMaxSpinnerNames` — value (stable)

## `avui/widgets/status_surfaces.hpp`

[Open header](../../cpp/include/avui/widgets/status_surfaces.hpp)

- `avui::widgets::NotificationCard` — class (provisional)
- `avui::widgets::NotificationCenter` — class (provisional)
- `avui::widgets::NotificationLayer` — class (provisional)
- `avui::widgets::NotificationPostResult` — struct (provisional)
- `avui::widgets::NotificationPostStatus` — enum (provisional)
- `avui::widgets::NotificationRequest` — struct (provisional)
- `avui::widgets::NotificationSeverity` — enum (provisional)
- `avui::widgets::StatusBar` — class (provisional)
- `avui::widgets::StatusField` — struct (provisional)
- `avui::widgets::StatusFieldWidth` — enum (provisional)
- `avui::widgets::kMaxNotificationHistory` — value (provisional)
- `avui::widgets::kMaxNotificationMessageBytes` — value (provisional)
- `avui::widgets::kMaxNotificationTitleBytes` — value (provisional)
- `avui::widgets::kMaxNotificationsVisible` — value (provisional)
- `avui::widgets::kMaxStatusFields` — value (provisional)
- `avui::widgets::kMaxStatusTextBytes` — value (provisional)
- `avui::widgets::notification_severity_from_string` — function (provisional)
- `avui::widgets::to_string` — function (provisional)

## `avui/widgets/table.hpp`

[Open header](../../cpp/include/avui/widgets/table.hpp)

- `avui::widgets::ItemRendererRegistry` — class (stable)
- `avui::widgets::LazyTableModel` — class (provisional)
- `avui::widgets::Table` — class (stable)
- `avui::widgets::TableCellKey` — struct (stable)
- `avui::widgets::TableColumnSpec` — struct (stable)
- `avui::widgets::TableConditionalStyle` — struct (stable)
- `avui::widgets::TableExtraCellPolicy` — enum (stable)
- `avui::widgets::TableFilterMode` — enum (stable)
- `avui::widgets::TableNulls` — enum (stable)
- `avui::widgets::TablePredicateOp` — enum (stable)
- `avui::widgets::TableSelectionMode` — enum (stable)
- `avui::widgets::TableSortDescriptor` — struct (stable)
- `avui::widgets::TableSortDirection` — enum (stable)

## `avui/widgets/text_area.hpp`

[Open header](../../cpp/include/avui/widgets/text_area.hpp)

- `avui::widgets::TextArea` — class (stable)

## `avui/widgets/text_buffer.hpp`

[Open header](../../cpp/include/avui/widgets/text_buffer.hpp)

- `avui::widgets::TextAlign` — enum (stable)
- `avui::widgets::TextBuffer` — class (stable)
- `avui::widgets::TextBufferChange` — struct (stable)
- `avui::widgets::TextBufferChangeKind` — enum (stable)
- `avui::widgets::TextBufferPoint` — struct (stable)
- `avui::widgets::TextLine` — struct (stable)
- `avui::widgets::TextWrap` — enum (stable)
- `avui::widgets::TextWrapCache` — class (stable)
- `avui::widgets::WrappedTextRow` — struct (stable)
- `avui::widgets::kDefaultTextLineBytes` — value (stable)
- `avui::widgets::kMaxTextBufferLines` — value (stable)
- `avui::widgets::kMaxTextBufferObservers` — value (stable)
- `avui::widgets::kMaxTextLineBytes` — value (stable)
- `avui::widgets::kMaxTextWrapCacheEntries` — value (stable)
- `avui::widgets::kTextLineTruncated` — value (stable)
- `avui::widgets::text_align_from_string` — function (stable)
- `avui::widgets::text_wrap_from_string` — function (stable)
- `avui::widgets::to_string` — function (stable)

## `avui/widgets/text_input.hpp`

[Open header](../../cpp/include/avui/widgets/text_input.hpp)

- `avui::widgets::ClipboardService` — class (stable)
- `avui::widgets::TextInput` — class (stable)
- `avui::widgets::TextInputMode` — enum (stable)
- `avui::widgets::TextValidatorRegistry` — class (stable)

## `avui/widgets/text_util.hpp`

[Open header](../../cpp/include/avui/widgets/text_util.hpp)

- `avui::widgets::ClusterSpan` — struct (stable)
- `avui::widgets::cluster_spans` — function (stable)
- `avui::widgets::ellipsize` — function (stable)
- `avui::widgets::first_line` — function (stable)
- `avui::widgets::kEllipsis` — value (stable)
- `avui::widgets::spans_cells` — function (stable)
- `avui::widgets::truncate_clusters` — function (stable)

## `avui/widgets/text_view.hpp`

[Open header](../../cpp/include/avui/widgets/text_view.hpp)

- `avui::widgets::TextDecorationSpan` — struct (stable)
- `avui::widgets::TextHighlightRule` — struct (stable)
- `avui::widgets::TextLineDecoration` — struct (stable)
- `avui::widgets::TextLocation` — struct (stable)
- `avui::widgets::TextSearchMatch` — struct (stable)
- `avui::widgets::TextView` — class (stable)
- `avui::widgets::operator!=` — function (stable)
- `avui::widgets::operator==` — function (stable)

## `avui/widgets/tree_view.hpp`

[Open header](../../cpp/include/avui/widgets/tree_view.hpp)

- `avui::widgets::TreeBranchState` — enum (provisional)
- `avui::widgets::TreeView` — class (provisional)

## `avui/widgets/virtualization.hpp`

[Open header](../../cpp/include/avui/widgets/virtualization.hpp)

- `avui::widgets::EvictionMarker` — class (stable)
- `avui::widgets::KeyedCursor` — alias (stable)
- `avui::widgets::KeyedScrollAnchor` — class (stable)
- `avui::widgets::RowIndex` — alias (stable)
- `avui::widgets::SelectionSet` — class (stable)
- `avui::widgets::VisibleRange` — struct (stable)
- `avui::widgets::compute_visible_range` — function (stable)
- `avui::widgets::for_each_visible_row` — function (stable)
- `avui::widgets::kEvictionMarkerText` — value (stable)
