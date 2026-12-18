# AVUI/C++ tests — GoogleTest, ctest-registered.

add_executable(avui_tests
    test_error.cpp
    test_error_rerooting.cc
    test_geometry.cpp
    test_address.cpp
    control/test_audit.cpp
    control/test_capability_profile.cpp
  control/test_approval.cpp
  control/test_session.cpp
    control/test_remembered_policy.cpp
    control/test_operation_catalog.cpp
    control/test_envelope.cpp
    control/test_dispatcher.cpp
    control/test_snapshot_service.cpp
    config/test_config_source.cpp
    config/test_config_conformance.cpp
    config/test_config_composition.cpp
    config/test_config_schema.cpp
    config/test_config_validation.cpp
    config/test_config_semantic.cpp
    config/test_config_security.cpp
    config/test_config_construction.cpp
    config/test_config_persistence_runtime.cpp
    config/test_config_runtime.cpp
    config/test_config_model_runtime.cpp
    config/test_config_transform_runtime.cpp
    config/test_config_binding_runtime.cpp
    config/test_config_provider_runtime.cpp
    config/test_config_command_runtime.cpp
    config/test_config_theme_runtime.cpp
    config/test_config_runtime_host.cpp
    config/test_app_surface_facades.cpp
    config/test_repl_adapter_plugins.cpp
    test_queue.cpp
    test_scope.cpp
    runtime/test_interrupt.cpp
    test_scheduler.cpp
    runtime/test_timer_facade.cpp
    runtime/test_transition.cpp
    test_application.cpp
    test_runtime_ipc.cpp
    test_view_lifecycle.cpp
    test_worker_supervisor.cpp
    test_worker_process.cpp
    test_worker_process_windows.cpp
    test_runtime_session.cpp
    test_runtime_print_above.cpp
    test_render_style.cpp
    test_render_cell_canvas.cpp
    test_render_display_list.cpp
    test_render_damage.cpp
    test_render_diff.cpp
    test_render_pipeline.cpp
    test_backend_capabilities.cpp
    backend/test_portability_profile_fixtures.cpp
    test_backend_event.cpp
    test_backend_headless.cpp
    text/test_text_utf8.cpp
    text/test_text_grapheme.cpp
    text/test_text_width.cpp
    text/test_text_sanitize.cpp
    text/test_text_styled_sanitize.cpp
    text/test_text_positions.cpp
    secrets/test_secret_provider.cpp
    secrets/test_secret_value.cpp
    tags/test_tag_model.cpp
    tags/test_predicate.cpp
    tags/test_index.cpp
    tags/test_selection.cpp
    tags/test_group_operations.cpp
    tags/test_consumer_parity.cpp
    style/test_style_tokens.cpp
    style/test_style_selector.cpp
    style/test_style_resolve.cpp
    style/test_style_theme.cpp
    style/test_style_engine.cpp
    style/test_style_attributes.cpp
    style/test_style_markup.cpp
    style/test_style_catalog.cpp
    style/test_style_derivation.cpp
    style/test_style_scopes.cpp
    layout/test_layout_units.cpp
    layout/test_layout_distribute.cpp
    layout/test_layout_containers.cpp
    layout/test_layout_fallback.cpp
    layout/test_layout_oscillation.cpp
    layout/test_layout_inspect.cpp
    input/test_input_normalizer.cpp
    input/test_input_completion.cpp
    focus/test_focus_manager.cpp
    focus/test_focus_modal_trap.cpp
    commands/test_commands.cpp
    commands/test_keymap.cpp
    events/test_events_router.cpp
    events/test_events_channels.cpp
    test_pipeline_wiring.cpp
    widget/test_widget_property.cpp
    widget/test_widget_lifecycle.cpp
    widget/test_widget_presentation.cpp
    widget/test_widget_registry.cpp
    widget/test_widget_integration.cpp
    widget/test_semantic_tree.cpp
    widgets/test_containers.cpp
    widgets/test_label.cpp
    widgets/test_button.cpp
    widgets/test_form_controls.cpp
    widgets/test_choice_surfaces.cpp
    widgets/test_completion_menu.cpp
    widgets/test_operations_palette.cpp
    widgets/test_dialog.cpp
    widgets/test_progress_bar.cpp
    widgets/test_progress_engine.cpp
    widgets/test_live_region_contract.cpp
    widgets/test_spinner_catalog.cpp
    widgets/test_status_surfaces.cpp
    widgets/test_canvas_widget.cpp
    widgets/test_text_input.cpp
    widgets/test_text_buffer.cpp
    widgets/test_text_view.cpp
    widgets/test_agent_composer.cpp
    widgets/test_agent_approval.cpp
    widgets/test_agent_transcript.cpp
    widgets/test_agent_tool_inspector.cpp
    widgets/test_agent_diff_view.cpp
    widgets/test_agent_graph.cpp
    widgets/test_agent_participants.cpp
    widgets/test_text_area.cpp
    widgets/test_list_view.cpp
    widgets/test_markdown_view.cpp
    widgets/test_tree_view.cpp
    widgets/test_table.cpp
    widgets/test_virtualization.cpp
    data/test_data_sample.cpp
    data/test_data_provider_fsm.cpp
    data/test_data_manager.cpp
    data/test_data_providers.cpp
    data/test_data_freshness.cpp
    data/test_data_exec.cpp
    data/test_data_parsers.cpp
    data/test_data_regex.cpp
    data/test_data_buffers.cpp
    data/test_data_backpressure.cpp
    data/test_data_streaming.cpp
    data/test_data_redaction.cpp
    data/test_data_command.cpp
    data/test_data_models.cpp
    data/test_data_transforms.cpp
    data/test_render_transforms.cpp
    data/test_data_binding.cpp
    data/test_data_messages.cpp
    persistence/test_snapshot.cpp
    persistence/test_capture.cpp
    persistence/test_migration.cpp
    persistence/test_restore.cpp
    persistence/test_storage.cpp
    persistence/test_crash_report.cpp
    persistence/test_audit_storage.cpp
    persistence/test_export.cpp
    persistence/test_export_declines.cpp
    test_executor.cpp
    test_widget_worker.cpp
    golden/test_golden_scenarios.cpp
    golden/test_golden_m2d.cpp
    golden/test_golden_m3a.cpp
    golden/test_golden_m3d.cpp
    golden/test_golden_m3e.cpp
    golden/test_golden_overlays.cpp
    golden/test_golden_completion_menu.cpp
    golden/test_golden_r5_loading.cpp
    golden/test_golden_r6_worker_progress.cpp
    observability/test_observability.cpp
    observability/test_logging_bridge.cpp
    i18n/test_i18n_catalog.cpp
    i18n/test_i18n_locale.cpp
    i18n/test_i18n_format.cpp
    observability/test_o3_producers.cpp
    observability/test_exporters.cpp
    observability/test_overlay.cpp
    observability/test_time_travel.cpp
    runtime/test_runtime_diagnostics.cpp
    runtime/test_worker_events.cpp
    runtime/test_stdio_guard.cpp
    plugins/test_plugin_boundary.cpp
    plugins/test_plugin_registry_entry_corpus.cpp
    plugins/test_plugin_manager.cpp
    plugins/test_plugin_native_module.cpp
    plugins/test_plugin_container.cpp
    plugins/test_plugin_lifecycle.cpp
    widget/test_widget_conformance.cpp
    persistence/test_recording.cpp
    persistence/test_recording_replay.cpp
    config/test_config_migration.cpp
    config/test_reload.cpp
    control/test_inspector.cpp
    control/test_reload_operation.cpp
    control/test_reload_client.cpp
    cli/test_cli_dispatcher.cpp
    cli/test_cli_matrix.cpp
    cli/test_doctor.cpp
    cli/test_cli_recording_adapter.cpp
    cli/test_reload_command_e2e.cpp
    cli/test_cli_migrate_adapter.cpp
    config/test_migration_qualification.cpp
    ../src/cli/recording_adapter.cpp
    ../src/cli/reload_command.cpp
    ../src/cli/migrate_command.cpp
    ../apps/cli/dispatcher.cpp
    ../apps/cli/tooling.cpp
    ../apps/cli/normalize.cpp
    ../apps/cli/inspection.cpp
    ../apps/avui_doctor.cpp
    ../apps/avui_run.cpp
    ../apps/terminal_recovery.cpp
)
add_executable(avui_exec_test_helper data/exec_test_helper.cpp)
target_include_directories(avui_exec_test_helper PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../include)
avui_set_warnings(avui_exec_test_helper)
add_library(avui_repl_adapter_test_plugin MODULE
    config/repl_adapter_test_plugin.cpp)
target_include_directories(avui_repl_adapter_test_plugin PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../include)
target_link_libraries(avui_repl_adapter_test_plugin PRIVATE
    nlohmann_json::nlohmann_json)
set_target_properties(avui_repl_adapter_test_plugin PROPERTIES
    PREFIX ""
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN YES)
avui_set_warnings(avui_repl_adapter_test_plugin)
if(UNIX OR WIN32)
    add_executable(avui_view_worker_process_helper
        runtime/view_worker_process_helper.cpp)
    target_link_libraries(avui_view_worker_process_helper PRIVATE avui_core)
    avui_set_warnings(avui_view_worker_process_helper)
    add_dependencies(avui_tests avui_view_worker_process_helper)
    target_compile_definitions(avui_tests PRIVATE
        AVUI_VIEW_WORKER_PROCESS_HELPER="$<TARGET_FILE:avui_view_worker_process_helper>")
endif()
if(UNIX)
    add_executable(avui_view_worker_parent_harness
        runtime/view_worker_parent_harness.cpp)
    target_link_libraries(avui_view_worker_parent_harness PRIVATE avui_core)
    avui_set_warnings(avui_view_worker_parent_harness)
    add_dependencies(avui_tests avui_view_worker_parent_harness)
    target_compile_definitions(avui_tests PRIVATE
        AVUI_VIEW_WORKER_PARENT_HARNESS="$<TARGET_FILE:avui_view_worker_parent_harness>")
endif()
add_dependencies(avui_tests avui_exec_test_helper)

# B05 E1 embedding/terminal-session tests; the no-side-effect test runs the
# helper as a subprocess via AVUI_NO_SIDE_EFFECT_HELPER.
add_executable(avui_no_side_effect_helper embedding/no_side_effect_main.cpp)
target_include_directories(avui_no_side_effect_helper PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../include)
target_link_libraries(avui_no_side_effect_helper PRIVATE avui_core)
add_dependencies(avui_tests avui_no_side_effect_helper)
target_sources(avui_tests PRIVATE
    test_embedding_runtime.cpp
    test_terminal_session.cpp
    embedding/test_embedding_no_side_effects.cpp)
# Compile-only public-header TUs: each has its own main, built but not linked
# into the combined suite.
add_executable(avui_compile_embedding_header embedding/compile_embedding_header.cpp)
target_link_libraries(avui_compile_embedding_header PRIVATE avui_core)
add_executable(avui_compile_terminal_session_header embedding/compile_terminal_session_header.cpp)
target_link_libraries(avui_compile_terminal_session_header PRIVATE avui_core)
add_test(NAME embedding_header_compile_command_embedding
         COMMAND avui_compile_embedding_header)
add_test(NAME embedding_header_compile_command_terminal
         COMMAND avui_compile_terminal_session_header)
# The helper lands next to avui_tests in the build tree; the test's
# sibling-of-binary fallback locates it without environment plumbing.
add_dependencies(avui_tests avui_repl_adapter_test_plugin)
target_link_libraries(avui_tests PRIVATE avui_config GTest::gtest_main)
avui_set_warnings(avui_tests)
target_include_directories(avui_tests PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../apps
    ${CMAKE_CURRENT_SOURCE_DIR}/../apps/cli
    ${CMAKE_CURRENT_BINARY_DIR}/../generated)
# Native CLI published-artifact parity (AVUI-CLI-013) and observability
# cross-runtime corpora (AVUI-OBS-001; O3 tag telemetry; O2 runtime
# diagnostics; W2 widget conformance catalog).
target_compile_definitions(avui_tests
    PRIVATE AVUI_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../.."
    AVUI_RUN_HAS_ANSI_VT=0
    AVUI_OBSERVABILITY_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/observability"
    AVUI_TELEMETRY_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/telemetry"
    AVUI_RUNTIME_DIAGNOSTICS_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/observability"
    AVUI_CONFORMANCE_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/widget"
    AVUI_RECORDING_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/recording"
    AVUI_MIGRATION_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/migration"
    AVUI_PLUGINS_CORPUS_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/plugins"
    AVUI_TIMETRAVEL_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/timetravel"
    AVUI_I18N_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/i18n"
    AVUI_I18N_RESOURCES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../resources/i18n"
    AVUI_WORKER_EVENTS_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/workers")
# Golden DisplayList data directory (AVUI-REN-003 golden tests; regenerate
# with AVUI_UPDATE_GOLDEN=1).
target_compile_definitions(avui_tests
    PRIVATE AVUI_GOLDEN_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/golden/display-lists")
# Unicode 15.1.0 conformance corpus (GraphemeBreakTest.txt, AVUI-TXT-001).
target_compile_definitions(avui_tests
    PRIVATE AVUI_TEXT_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/text/data")
# Tag algebra conformance corpora (AVUI-TAG-003/007/011).
target_compile_definitions(avui_tests
    PRIVATE AVUI_TAGS_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/tags/data")
# Style conformance corpora (AVUI-STY-008/009; cross-runtime parity).
target_compile_definitions(avui_tests
    PRIVATE AVUI_STYLE_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/style/data")
# Shared markdown block corpus + module source scan (AVUI-WID-044/045).
target_compile_definitions(avui_tests
    PRIVATE
    AVUI_MARKDOWN_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/widgets/data")
target_compile_definitions(avui_tests
    PRIVATE
    AVUI_MARKDOWN_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/..")
# Bundled theme catalog (AVUI-STY-010; manifest + shared theme files).
target_compile_definitions(avui_tests
    PRIVATE AVUI_THEME_CATALOG_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../resources/themes")
# Parser conformance corpus (AVUI-DAT-023/024).
target_compile_definitions(avui_tests
    PRIVATE AVUI_PARSER_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/data/parsers")
# Shared generated declarative schema (AVUI-CFG-003/006).
target_compile_definitions(avui_tests
    PRIVATE AVUI_SCHEMA_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../schemas")
# Shared declarative conformance corpora (AVUI-CFG-006).
target_compile_definitions(avui_tests
    PRIVATE AVUI_CONFIG_CONFORMANCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/config/conformance")
# Transform grammar corpus (§7.6.3, AVUI-DAT-035/036; cross-language parity).
target_compile_definitions(avui_tests
    PRIVATE AVUI_TRANSFORM_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/data/transforms")
# Normalized event schema/taxonomy corpus (AVUI-EVT-001/002/003).
target_compile_definitions(avui_tests
    PRIVATE AVUI_EVENT_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/events")
# Shared snapshot schema/canonicalization corpus (AVUI-SER-001/005).
target_compile_definitions(avui_tests
    PRIVATE AVUI_PERSISTENCE_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/persistence")
# Shared implementation capability-profile parity corpus (Schema 11.3).
target_compile_definitions(avui_tests
    PRIVATE AVUI_CONTROL_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/control")
# Shared per-profile expected-capability fixtures (AVUI-PORT-013; the same
# corpus feeds the Python mirror test).
target_compile_definitions(avui_tests
    PRIVATE
    AVUI_PORTABILITY_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/portability/fixtures/profiles")
# Shared structured error conformance corpus (Schema 15.1 avui.error/v1).
target_compile_definitions(avui_tests
    PRIVATE AVUI_ERROR_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/errors")
# Suspend/resume print-above golden transcripts (AVUI-CMD-007, V6;
# regenerate with AVUI_UPDATE_GOLDEN=1).
target_compile_definitions(avui_tests
    PRIVATE AVUI_SUSPEND_RESUME_GOLDEN_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/golden/suspend-resume")
# Shared easing corpus (AVUI-RUN-045; cross-runtime byte parity) and
# transition golden traces (AVUI-RUN-045/046; regenerate with the
# Python generator).
target_compile_definitions(avui_tests
    PRIVATE
    AVUI_RUNTIME_EASING_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/runtime/data"
    AVUI_TRANSITION_GOLDEN_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/golden/transitions")
target_compile_definitions(avui_tests
    PRIVATE AVUI_EXEC_TEST_HELPER="$<TARGET_FILE:avui_exec_test_helper>")
target_compile_definitions(avui_tests PRIVATE
    AVUI_REPL_ADAPTER_TEST_PLUGIN="$<TARGET_FILE:avui_repl_adapter_test_plugin>")
# Native plugin-manager test module (AVUI-PLG-008/013 exact-build retention):
# a real shared object the manager loads, retains, and safely unloads.
add_library(avui_test_native_entry MODULE plugins/fixtures/test_native_entry.cpp)
target_include_directories(avui_test_native_entry PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../include)
target_link_libraries(avui_test_native_entry PRIVATE nlohmann_json::nlohmann_json)
# Default visibility is deliberate: the discovery seam locates the module's
# extern "C" entrypoint by name (a hidden-visibility build would hide it).
set_target_properties(avui_test_native_entry PROPERTIES
    PREFIX "")
avui_set_warnings(avui_test_native_entry)
add_dependencies(avui_tests avui_test_native_entry)
if(UNIX)
    target_compile_definitions(avui_tests PRIVATE
        AVUI_NATIVE_TEST_MODULE="$<TARGET_FILE:avui_test_native_entry>")
endif()

# B05 H1 host tests: the process tests spawn a child binary.
add_executable(avui_host_child_helper host/host_child_main.cpp)
target_include_directories(avui_host_child_helper PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../include)
target_link_libraries(avui_host_child_helper PRIVATE avui_core)
add_dependencies(avui_tests avui_host_child_helper)
target_sources(avui_tests PRIVATE
    host/test_host_protocol.cpp
    host/test_host_client.cpp
    host/test_host_server.cpp
    host/test_host_process.cpp)
target_compile_definitions(avui_tests PRIVATE
    AVUI_HOST_CHILD_PATH="$<TARGET_FILE:avui_host_child_helper>")
target_include_directories(avui_tests PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR})

# B05 A1 C-ABI tests: the pure-C consumer is compiled as its own executable
# and executed by test_abi.cpp; the manifest check is script-owned.
add_executable(avui_c_consumer abi/test_consumer.c)
target_link_libraries(avui_c_consumer PRIVATE avui_c)
target_sources(avui_tests PRIVATE abi/test_abi.cpp)
target_link_libraries(avui_tests PRIVATE avui_c)
target_compile_definitions(avui_tests PRIVATE
    AVUI_C_CONSUMER="$<TARGET_FILE:avui_c_consumer>")
add_dependencies(avui_tests avui_c_consumer)

# B05 U1 Unicode selection tests (bundled mode; ICU is K1's option).
target_sources(avui_tests PRIVATE text/test_unicode_selection.cpp)
target_compile_definitions(avui_tests PRIVATE AVUI_UNICODE_BUNDLED=1)

# AVUI-TEST-041..046: the public C++ testing surface (avui_testing) and
# its in-tree proof legs — the harness/surface and pointer/resize
# injection, the clock and observe drivers, and the golden manifest
# tooling mirror. The manifest test's quoted includes resolve relative
# to golden/, like every other golden leg.
target_sources(avui_tests PRIVATE
    test_testing_surface.cc
    test_testing_pointer.cc
    test_testing_clock.cc
    test_testing_observe.cc
    golden/test_golden_manifest.cc)
target_link_libraries(avui_tests PRIVATE avui_testing)

include(GoogleTest)
gtest_discover_tests(avui_tests)

# MCP/AHP adapter conformance + security + recording tests (spec 10/11, B04).
# Separate binary: the core test target must stay adapter-free.
if(TARGET avui_adapters)
    add_executable(avui_adapter_tests
        control/test_adapter_host.cpp
        control/test_adapter_security.cpp
        control/test_protocol_recording.cpp
        mcp/test_protocol.cpp
        mcp/test_projection.cpp
        mcp/test_server.cpp
        mcp/test_client.cpp
        mcp/test_transport.cpp
        ahp/test_ahp_reducer.cpp
        ahp/test_ahp_adapter.cpp
        ahp/test_transport.cpp)
    target_link_libraries(avui_adapter_tests PRIVATE
        avui_adapters avui_config GTest::gtest_main)
    target_compile_definitions(avui_adapter_tests
        PRIVATE AVUI_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../.."
        AVUI_CONTROL_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/control"
        AVUI_RECORDING_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/recording"
        AVUI_MCP_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/mcp"
        AVUI_AHP_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/ahp")
    avui_set_warnings(avui_adapter_tests)
    gtest_discover_tests(avui_adapter_tests)
endif()

if(TARGET avui_backend_ansi_vt)
    set(AVUI_ANSI_VT_TEST_SOURCES
        ../apps/avui_doctor.cpp
        ../apps/terminal_recovery.cpp
        backend/test_ansi_vt.cpp
        backend/test_doctor.cpp
        backend/test_terminal_recovery.cpp
        backend/test_exit_matrix.cpp
        backend/test_backend_performance_rows.cpp
        backend/test_windows_conpty.cpp
        backend/test_windows_input.cpp
        backend/test_windows_legacy.cpp
        backend/test_portability_records.cpp)
    if(UNIX)
        list(APPEND AVUI_ANSI_VT_TEST_SOURCES
            backend/test_posix_terminal.cpp)
    endif()
    add_executable(avui_ansi_vt_tests ${AVUI_ANSI_VT_TEST_SOURCES})
    add_dependencies(avui_ansi_vt_tests avui_exec_test_helper)
    # B06 R2 emergency-restoration helper: a separate binary the subprocess
    # tests exec against a PTY to prove the async-signal-safe emergency path.
    add_executable(avui_emergency_helper
        backend/emergency_helper_main.cpp
        ../apps/terminal_recovery.cpp)
    target_include_directories(avui_emergency_helper PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/../apps)
    avui_set_warnings(avui_emergency_helper)
    add_dependencies(avui_ansi_vt_tests avui_emergency_helper)
    target_include_directories(avui_ansi_vt_tests PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/../apps
        ${CMAKE_CURRENT_SOURCE_DIR}/../backends/ansi_vt/src)
    target_link_libraries(avui_ansi_vt_tests PRIVATE
        avui_backend_ansi_vt yaml-cpp GTest::gtest_main)
    target_compile_definitions(avui_ansi_vt_tests
        PRIVATE AVUI_RUN_HAS_ANSI_VT=1
        AVUI_EMERGENCY_HELPER="$<TARGET_FILE:avui_emergency_helper>")
    # PORT-010/PORT-014 shared fixtures (degradation ladder + recorded
    # declines) and the source-scan roots for the records mirror test.
    target_compile_definitions(avui_ansi_vt_tests
        PRIVATE
        AVUI_PORTABILITY_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../../tests/portability"
        AVUI_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../..")
    target_compile_definitions(avui_ansi_vt_tests
        PRIVATE AVUI_EXEC_TEST_HELPER="$<TARGET_FILE:avui_exec_test_helper>")
    # B06 R2 end-to-end runner evidence: the emergency handler must be
    # installed by the shipped runner, not only by the helper. avui_cli is
    # optional (embedded builds), so the test skips when it is absent.
    if(TARGET avui_cli)
        add_dependencies(avui_ansi_vt_tests avui_cli)
        target_compile_definitions(avui_ansi_vt_tests
            PRIVATE AVUI_RUNNER_BINARY="$<TARGET_FILE:avui_cli>")
    endif()
    if(UNIX)
        find_library(AVUI_UTIL_LIBRARY util)
        if(AVUI_UTIL_LIBRARY)
            target_link_libraries(avui_ansi_vt_tests PRIVATE ${AVUI_UTIL_LIBRARY})
        endif()
        if(CURSES_FOUND)
            target_compile_definitions(avui_ansi_vt_tests
                PRIVATE AVUI_TEST_HAS_TERMINFO=1)
        else()
            target_compile_definitions(avui_ansi_vt_tests
                PRIVATE AVUI_TEST_HAS_TERMINFO=0)
        endif()
    endif()
    avui_set_warnings(avui_ansi_vt_tests)
    gtest_discover_tests(avui_ansi_vt_tests)

    # BCK-022 per-backend performance rows: standalone native probe binary
    # (spawned by tests/portability/backend_performance.py, never ctest) +
    # the optional ncurses backend for both it and the gtest above.
    add_executable(avui_backend_perf_probe backend/perf_probe_main.cpp)
    target_link_libraries(avui_backend_perf_probe PRIVATE avui_backend_ansi_vt)
    avui_set_warnings(avui_backend_perf_probe)
    if(TARGET avui_backend_ncurses)
        target_link_libraries(avui_backend_perf_probe PRIVATE
            avui_backend_ncurses)
        target_compile_definitions(avui_backend_perf_probe PRIVATE
            AVUI_PERF_HAS_NCURSES_BACKEND=1)
        target_link_libraries(avui_ansi_vt_tests PRIVATE avui_backend_ncurses)
        target_compile_definitions(avui_ansi_vt_tests PRIVATE
            AVUI_PERF_HAS_NCURSES_BACKEND=1)
    endif()
endif()
