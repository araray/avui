# AVUI/C++ — C++17 realization of the AVUI runtime (docs/specs, files 02-04).
cmake_minimum_required(VERSION 3.20)
project(avui-cpp VERSION 0.0.0 LANGUAGES CXX)
# The C ABI (AVUI-CPP-007) ships a pure-C consumer test.
enable_language(C)

# C++17 core floor; C++20/23 only behind feature macros (D-04, AVUI-CPP-001).
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(warnings)
include(GNUInstallDirs)
include(CMakePackageConfigHelpers)

option(AVUI_BUILD_TESTS "Build AVUI/C++ tests" ON)
option(AVUI_BUILD_EXAMPLES "Build AVUI/C++ library examples" ON)
option(AVUI_BUILD_CONFIG "Build the declarative configuration component" ON)
option(AVUI_BUILD_ANSI_VT "Build the direct native ANSI/VT backend" ON)
option(AVUI_BUILD_CLI "Build the standalone AVUI runner" ON)
option(AVUI_INSTALL "Generate AVUI install and package metadata" ON)
option(AVUI_BUILD_SHARED "Build AVUI libraries as shared libraries" OFF)
option(AVUI_BUILD_STATIC "Build AVUI libraries as static libraries" ON)

if(AVUI_BUILD_SHARED AND AVUI_BUILD_STATIC)
    message(FATAL_ERROR
        "Select exactly one of AVUI_BUILD_SHARED or AVUI_BUILD_STATIC per build tree")
elseif(NOT AVUI_BUILD_SHARED AND NOT AVUI_BUILD_STATIC)
    message(FATAL_ERROR
        "One of AVUI_BUILD_SHARED or AVUI_BUILD_STATIC must be enabled")
elseif(AVUI_BUILD_SHARED)
    set(AVUI_LIBRARY_KIND SHARED)
else()
    set(AVUI_LIBRARY_KIND STATIC)
endif()

option(AVUI_BUILD_ADAPTERS "Build the MCP/AHP control adapters (spec 10/11)" OFF)
# B05 U1: Unicode provider selection (bundled default; K1 option).
set(AVUI_UNICODE "bundled" CACHE STRING "Unicode implementation: bundled or icu")
# B05 N1: independent ncurses backend (POSIX only; off by default).
option(AVUI_BACKEND_NCURSES "Build the independent ncurses/terminfo backend" OFF)

if(AVUI_ENABLE_CONFY)
    message(FATAL_ERROR
        "AVUI_ENABLE_CONFY is unavailable: AVUI uses its own canonical configuration pipeline")
endif()
unset(AVUI_ENABLE_CONFY CACHE)

# Safe YAML 1.2 syntax front end for the declarative source model
# (AVUI-CFG-003/005). AVUI performs its own closed-tag/core-schema conversion;
# yaml-cpp is used only for syntax and source marks.
find_package(nlohmann_json 3.11 REQUIRED)
if(NOT AVUI_UNICODE MATCHES "^(bundled|icu)$")
    message(FATAL_ERROR
        "AVUI_UNICODE must be 'bundled' or 'icu' (got '${AVUI_UNICODE}')")
endif()
if(AVUI_UNICODE STREQUAL "icu")
    find_package(ICU 63 REQUIRED COMPONENTS uc)
endif()
if(AVUI_BUILD_CONFIG)
    find_package(yaml-cpp 0.7 REQUIRED)
endif()
if(AVUI_BUILD_CLI AND NOT AVUI_BUILD_CONFIG)
    message(FATAL_ERROR "AVUI_BUILD_CLI requires AVUI_BUILD_CONFIG")
endif()
if(AVUI_BUILD_TESTS AND NOT AVUI_BUILD_CONFIG)
    message(FATAL_ERROR
        "The combined AVUI test binary requires AVUI_BUILD_CONFIG; use AVUI_BUILD_TESTS=OFF for a core-only build")
endif()

# Embed the single generated schema artifact in the library so installed and
# embedded consumers do not depend on a source-tree data path (AVUI-CFG-003).
set(AVUI_APP_SCHEMA_PATH
    "${CMAKE_CURRENT_SOURCE_DIR}/../schemas/avui.app.v1.schema.json")
set(AVUI_PROFILE_MATRIX_PATH
    "${CMAKE_CURRENT_SOURCE_DIR}/../schemas/avui.profiles.v1.json")
set(AVUI_LINT_CATALOG_PATH
    "${CMAKE_CURRENT_SOURCE_DIR}/../schemas/avui.lints.v1.json")
set(AVUI_CONTROL_OPERATION_CATALOG_PATH
    "${CMAKE_CURRENT_SOURCE_DIR}/../schemas/avui.control.operations.v1.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${AVUI_APP_SCHEMA_PATH}" "${AVUI_PROFILE_MATRIX_PATH}"
    "${AVUI_LINT_CATALOG_PATH}" "${AVUI_CONTROL_OPERATION_CATALOG_PATH}")
file(READ "${AVUI_APP_SCHEMA_PATH}" AVUI_APP_SCHEMA_JSON)
file(READ "${AVUI_PROFILE_MATRIX_PATH}" AVUI_PROFILE_MATRIX_JSON)
file(READ "${AVUI_LINT_CATALOG_PATH}" AVUI_LINT_CATALOG_JSON)
file(READ "${AVUI_CONTROL_OPERATION_CATALOG_PATH}"
    AVUI_CONTROL_OPERATION_CATALOG_JSON)
file(MAKE_DIRECTORY
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/config")
configure_file(
    src/config/config_artifacts.generated.hpp.in
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/config/config_artifacts.generated.hpp"
    @ONLY)
set(AVUI_I18N_CATALOG_PATH
    "${CMAKE_CURRENT_SOURCE_DIR}/../resources/i18n/avui.catalog.en.v1.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${AVUI_I18N_CATALOG_PATH}")
file(READ "${AVUI_I18N_CATALOG_PATH}" AVUI_I18N_CATALOG_JSON)
file(MAKE_DIRECTORY
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/i18n")
configure_file(
    src/i18n/i18n_artifacts.generated.hpp.in
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/i18n/i18n_artifacts.generated.hpp"
    @ONLY)
file(MAKE_DIRECTORY
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/control")
configure_file(
    src/control/control_artifacts.generated.hpp.in
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/control/control_artifacts.generated.hpp"
    @ONLY)
# --- Bundled theme catalog artifacts (AVUI-STY-010; file 11 §F4) ---
# The ten curated theme documents shared byte-for-byte with the Python
# realization (resources/themes/ in both trees). Any edit to a catalog file
# or the hash-pin manifest reconfigures the build tree and re-emits the
# embedded artifacts.
set(AVUI_THEME_CATALOG_DIR
    "${CMAKE_CURRENT_SOURCE_DIR}/../resources/themes")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${AVUI_THEME_CATALOG_DIR}/avui.themes.v1.json")
set(AVUI_THEME_CATALOG_IDS
    DEFAULT LIGHT HIGH_CONTRAST SOLARIZED_DARK SOLARIZED_LIGHT
    GRUVBOX_DARK NORD DRACULA MONOKAI FLEXOKI)
set(AVUI_THEME_CATALOG_FILES
    avui-default.json avui-light.json avui-high-contrast.json
    solarized-dark.json solarized-light.json gruvbox-dark.json
    nord.json dracula.json monokai.json flexoki.json)
foreach(_theme_id _theme_file IN ZIP_LISTS
    AVUI_THEME_CATALOG_IDS AVUI_THEME_CATALOG_FILES)
    set(_theme_path "${AVUI_THEME_CATALOG_DIR}/${_theme_file}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${_theme_path}")
    file(READ "${_theme_path}" AVUI_THEME_${_theme_id}_JSON)
    file(SHA256 "${_theme_path}" AVUI_THEME_${_theme_id}_SHA256)
    file(SIZE "${_theme_path}" AVUI_THEME_${_theme_id}_BYTES)
endforeach()
file(MAKE_DIRECTORY
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/style")
configure_file(
    src/style/theme_catalog_artifacts.generated.hpp.in
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/style/theme_catalog_artifacts.generated.hpp"
    @ONLY)

# --- avui_core: no terminal/config dependency allowed in this target ---
# Rendering is intentionally folded into core, as Table 12.1 permits. The
# exported AVUI::render target below records that merged component boundary.
add_library(avui_core ${AVUI_LIBRARY_KIND}
    src/core/address.cpp
    src/core/error.cpp
    src/core/persistence.cpp
    src/control/audit.cpp
    src/control/capability_profile.cpp
    src/control/reload_operation.cpp
    src/control/reload_client.cpp
    src/control/inspector.cpp
    src/control/approval.cpp
    src/control/session.cpp
    src/control/policy.cpp
    src/control/remembered_policy.cpp
    src/control/operation_catalog.cpp
    src/control/recording.cpp
    src/control/envelope.cpp
    src/control/runtime_objects.cpp
    src/control/snapshot_service.cpp
    src/control/dispatcher.cpp
    src/render/style.cpp
    src/render/canvas.cpp
    src/render/display_list.cpp
    src/render/damage.cpp
    src/render/diff.cpp
    src/render/pipeline.cpp
    src/backend/capabilities.cpp
    src/backend/headless.cpp
    src/runtime/queue.cpp
    src/runtime/scope.cpp
    src/runtime/scheduler.cpp
    src/runtime/easing.cpp
    src/runtime/transition.cpp
    src/runtime/application.cpp
    src/runtime/interrupt.cpp
    src/runtime/session.cpp
    src/runtime/print_above.cpp
    src/runtime/event.cpp
    src/runtime/ipc.cpp
    src/runtime/view.cpp
    src/runtime/retry.cpp
    src/runtime/boundary.cpp
    src/runtime/worker_supervisor.cpp
    src/runtime/worker_process.cpp
    src/runtime/worker_process_windows_core.cpp
    src/runtime/worker_process_windows.cpp
    src/runtime/widget_worker.cpp
    src/tags/tag.cpp
    src/tags/predicate.cpp
    src/tags/index.cpp
    src/tags/selection.cpp
    src/tags/group_operations.cpp
    src/observability/exporters.cpp
    src/observability/fields.cpp
    src/observability/frame_stats.cpp
    src/observability/logs.cpp
    src/observability/metrics.cpp
    src/observability/model_metrics.cpp
    src/observability/session.cpp
    src/observability/telemetry.cpp
    src/observability/traces.cpp
    src/observability/overlay.cpp
    src/observability/overlay_render.cpp
    src/observability/time_travel.cpp
    src/runtime/diagnostics.cpp
    src/events/node.cpp
    src/events/router.cpp
    src/events/channels.cpp
    src/input/keys.cpp
    src/input/normalizer.cpp
    src/input/completion.cpp
    src/focus/focus_manager.cpp
    src/commands/commands.cpp
    src/commands/keymap.cpp
    src/style/tokens.cpp
    src/style/selector.cpp
    src/style/theme.cpp
    src/style/resolve.cpp
    src/style/engine.cpp
    src/style/markup.cpp
    src/layout/units.cpp
    src/layout/distribute.cpp
    src/layout/overflow.cpp
    src/layout/inspect.cpp
    src/layout/containers.cpp
    src/layout/engine.cpp
    src/text/utf8.cpp
    # B05 U1: Unicode provider selection (guards pick bundled by
    # default; K1 owns the AVUI_UNICODE option and ICU wiring).
    src/i18n/messages.cpp
    src/text/ucd_bundled.cpp
    src/text/ucd_icu.cpp
    src/text/unicode_impl_bundled.cpp
    src/text/unicode_impl_icu.cpp
    src/text/grapheme.cpp
    src/text/width.cpp
    src/text/sanitize.cpp
    src/text/styled_sanitize.cpp
    # B06 I0: localization foundation (AVUI-I18N-001..004).
    src/i18n/catalog.cpp
    src/i18n/locale.cpp
    src/i18n/formatting.cpp
    src/i18n/format.cpp
    src/secrets/provider.cpp
    src/secrets/value.cpp
    src/widget/widget.cpp
    src/widget/semantic_tree.cpp
    src/widget/presentation.cpp
    src/widget/registry.cpp
    src/widget/widget_tree.cpp
    src/widgets/containers.cpp
    src/widgets/builtins.cpp
    src/widgets/config_schema.cpp
    src/widgets/label.cpp
    src/widgets/button.cpp
    src/widgets/agent_transcript.cpp
    src/widgets/agent_approval.cpp
    src/widgets/agent_composer.cpp
    src/widgets/agent_tool_inspector.cpp
    src/widgets/agent_diff_view.cpp
    src/widgets/agent_graph.cpp
    src/widgets/agent_participants.cpp
    src/widgets/dialog.cpp
    src/widgets/form_controls.cpp
    src/widgets/choice_surfaces.cpp
    src/widgets/completion_menu.cpp
    src/widgets/operations_palette.cpp
    src/widgets/model_export.cpp
    src/widgets/progress_bar.cpp
    src/widgets/status_surfaces.cpp
    src/widgets/spinner_catalog.cpp
    src/widgets/canvas_widget.cpp
    src/widgets/dev_inspector.cpp
    src/widgets/text_input.cpp
    src/widgets/text_buffer.cpp
    src/widgets/text_view.cpp
    src/widgets/markdown_view.cpp
    src/widgets/text_area.cpp
    src/widgets/list_view.cpp
    src/widgets/tree_view.cpp
    src/widgets/table.cpp
    src/widgets/virtualization.cpp
    src/data/sample.cpp
    src/data/provider.cpp
    src/data/manager.cpp
    src/data/registry.cpp
    src/data/providers.cpp
    src/data/freshness.cpp
    src/runtime/executor.cpp
    src/data/exec.cpp
    src/data/regex_lite.cpp
    src/data/parsers.cpp
    src/data/buffers.cpp
    src/data/backpressure.cpp
    src/data/streaming.cpp
    src/data/redaction.cpp
    src/data/command.cpp
    src/data/system.cpp
    src/data/models.cpp
    src/data/transforms.cpp
    src/data/binding.cpp
    src/persistence/snapshot.cpp
    src/persistence/capture.cpp
    src/persistence/migration.cpp
    src/persistence/restore.cpp
    src/persistence/storage.cpp
    src/persistence/crash_report.cpp
    src/persistence/audit_storage.cpp
    src/persistence/export.cpp
    src/persistence/recording.cpp
    src/plugins/entry.cpp
    src/plugins/semver.cpp
    src/plugins/registry.cpp
    src/plugins/manager.cpp
    src/plugins/plugin_boundary.cpp
    src/plugins/container.cpp
    src/plugins/lifecycle.cpp
    src/runtime/stdio.cpp
    src/runtime/embedding.cpp
    src/runtime/terminal_session.cpp
    src/host/protocol.cpp
    src/host/server.cpp
    src/host/client.cpp
    src/host/process_posix.cpp
)
add_library(avui::core ALIAS avui_core)
add_library(AVUI::core ALIAS avui_core)
set_target_properties(avui_core PROPERTIES EXPORT_NAME core)

# --- avui_c: canonical versioned C ABI (B05 A1) ---
add_library(avui_c ${AVUI_LIBRARY_KIND}
    src/c/error.cpp
    src/c/runtime.cpp
)
add_library(avui::c ALIAS avui_c)
add_library(AVUI::c ALIAS avui_c)
set_target_properties(avui_c PROPERTIES
    EXPORT_NAME c
    C_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN YES)
target_include_directories(avui_c
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
)
target_compile_definitions(avui_c PRIVATE AVUI_C_BUILDING_LIBRARY)
# Static builds publish AVUI_C_STATIC so every consumer of the facade
# (avui_c_consumer, the language bindings) declares the symbols without
# dllimport; shared builds keep PRIVATE dllexport + dllimport consumers.
if(NOT AVUI_BUILD_SHARED)
    target_compile_definitions(avui_c PUBLIC AVUI_C_STATIC)
endif()
target_link_libraries(avui_c PUBLIC avui_core)

# GNU symbol versioning from the checked-in ABI manifest (AVUI-CPP-007).
find_package(Python3 COMPONENTS Interpreter REQUIRED)
set(AVUI_C_VERSION_SCRIPT
    "${CMAKE_CURRENT_BINARY_DIR}/avui_c.map")
add_custom_command(
    OUTPUT "${AVUI_C_VERSION_SCRIPT}"
    COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/../scripts/generate_c_abi_manifest.py"
            --version-script "${AVUI_C_VERSION_SCRIPT}"
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/../scripts/generate_c_abi_manifest.py"
            "${CMAKE_CURRENT_SOURCE_DIR}/abi/avui_c_abi.json"
    COMMENT "Generating avui_c linker version script"
    VERBATIM)
add_custom_target(avui_c_version_script
    DEPENDS "${AVUI_C_VERSION_SCRIPT}")
add_dependencies(avui_c avui_c_version_script)
set_source_files_properties("${AVUI_C_VERSION_SCRIPT}" PROPERTIES
    GENERATED TRUE)
if(AVUI_BUILD_SHARED AND UNIX AND NOT APPLE)
    target_link_options(avui_c PRIVATE
        "-Wl,--version-script=${AVUI_C_VERSION_SCRIPT}")
endif()
avui_set_warnings(avui_c)
target_include_directories(avui_core
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
    PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated"
)
avui_set_warnings(avui_core)
if(WIN32)
    target_link_libraries(avui_core PRIVATE iphlpapi psapi advapi32)
endif()

# windows.h discipline for every target on Windows (the backend headers
# guard themselves locally too): no min/max macros, lean headers.
if(WIN32)
    add_compile_definitions(NOMINMAX WIN32_LEAN_AND_MEAN)
endif()

# --- avui_render: explicit exported component, merged into avui_core ---
add_library(avui_render INTERFACE)
add_library(avui::render ALIAS avui_render)
add_library(AVUI::render ALIAS avui_render)
set_target_properties(avui_render PROPERTIES EXPORT_NAME render)
target_link_libraries(avui_render INTERFACE avui_core)

# --- avui_config: declarative loader/builder/host, terminal-independent ---
if(AVUI_BUILD_CONFIG)
    add_library(avui_config ${AVUI_LIBRARY_KIND}
        src/config/source.cpp
        src/config/composition.cpp
        src/config/schema.cpp
        src/config/validation.cpp
        src/config/security.cpp
        src/config/construction.cpp
        src/config/persistence_runtime.cpp
        src/config/runtime.cpp
        src/config/model_runtime.cpp
        src/config/transform_runtime.cpp
        src/config/binding_runtime.cpp
        src/config/provider_runtime.cpp
        src/config/command_runtime.cpp
        src/config/theme_runtime.cpp
        src/config/runtime_host.cpp
        src/config/repl_adapter_plugins.cpp
        src/config/migration.cpp
        src/config/reload.cpp
        src/persistence/replay.cpp
    )
    add_library(avui::config ALIAS avui_config)
    add_library(AVUI::config ALIAS avui_config)
    set_target_properties(avui_config PROPERTIES EXPORT_NAME config)
    target_include_directories(avui_config
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
            $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
        PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated"
    )
    target_link_libraries(avui_config PUBLIC avui_core PRIVATE yaml-cpp ${CMAKE_DL_LIBS})
    avui_set_warnings(avui_config)
endif()
if(APPLE)
    target_link_libraries(avui_core PRIVATE proc)
endif()

# --- Direct ANSI/VT backend: separate terminal-dependent target ---
if(AVUI_BUILD_ANSI_VT AND (UNIX OR WIN32))
    set(AVUI_ANSI_VT_SOURCES
        backends/ansi_vt/src/ansi_vt.cpp
        backends/ansi_vt/src/memory_transport.cpp
        backends/ansi_vt/src/probe.cpp
        backends/ansi_vt/src/windows_conpty.cpp
        backends/ansi_vt/src/windows_input.cpp
        backends/ansi_vt/src/windows_legacy.cpp
        backends/ansi_vt/src/windows_tiered.cpp)
    if(UNIX)
        list(APPEND AVUI_ANSI_VT_SOURCES
            backends/ansi_vt/src/posix_terminal.cpp
            backends/ansi_vt/src/terminfo.cpp)
    elseif(WIN32)
        list(APPEND AVUI_ANSI_VT_SOURCES
            backends/ansi_vt/src/windows_console_input.cpp
            backends/ansi_vt/src/windows_conpty_native.cpp
            backends/ansi_vt/src/windows_legacy_terminal.cpp
            backends/ansi_vt/src/windows_native_backend.cpp
            backends/ansi_vt/src/windows_terminal.cpp)
    endif()
    add_library(avui_terminal ${AVUI_LIBRARY_KIND} ${AVUI_ANSI_VT_SOURCES})
    add_library(avui_backend_ansi_vt ALIAS avui_terminal)
    add_library(avui::ansi_vt ALIAS avui_terminal)
    add_library(avui::terminal ALIAS avui_terminal)
    add_library(AVUI::terminal ALIAS avui_terminal)
    set_target_properties(avui_terminal PROPERTIES EXPORT_NAME terminal)
    target_include_directories(avui_terminal
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/backends/ansi_vt/include>
            $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
        PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/backends/ansi_vt/src
    )
    target_link_libraries(avui_terminal PUBLIC avui_render)
    avui_set_warnings(avui_terminal)

    if(UNIX)
        find_package(Curses QUIET)
        if(CURSES_FOUND)
            target_compile_definitions(avui_terminal
                PRIVATE AVUI_ANSI_VT_HAS_TERMINFO=1)
            target_include_directories(avui_terminal
                PRIVATE ${CURSES_INCLUDE_DIRS})
            if(TARGET Curses::Curses)
                target_link_libraries(avui_terminal PRIVATE Curses::Curses)
            else()
                target_link_libraries(avui_terminal PRIVATE ${CURSES_LIBRARIES})
            endif()
        else()
            target_compile_definitions(avui_terminal
                PRIVATE AVUI_ANSI_VT_HAS_TERMINFO=0)
        endif()
    endif()

endif()

# --- B05 N1: independent ncurses/terminfo backend (POSIX, optional) ---
if(AVUI_BACKEND_NCURSES)
    if(NOT UNIX)
        message(FATAL_ERROR "AVUI_BACKEND_NCURSES requires a POSIX host")
    endif()
    find_package(PkgConfig REQUIRED)
    pkg_check_modules(NCURSESW IMPORTED_TARGET ncursesw)
    set(AVUI_NCURSES_SOURCES
        backends/ncurses/src/ncurses_backend.cpp)
    if(NCURSESW_FOUND)
        set(AVUI_NCURSES_SOURCES backends/ncurses/src/ncurses_backend.cpp)
    else()
        set(AVUI_NCURSES_SOURCES backends/ncurses/src/ncurses_stub.cpp)
    endif()
    add_library(avui_backend_ncurses ${AVUI_LIBRARY_KIND} ${AVUI_NCURSES_SOURCES})
    add_library(avui::backend_ncurses ALIAS avui_backend_ncurses)
    add_library(AVUI::backend_ncurses ALIAS avui_backend_ncurses)
    set_target_properties(avui_backend_ncurses PROPERTIES EXPORT_NAME backend_ncurses)
    target_include_directories(avui_backend_ncurses
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/backends/ncurses/include>
            $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
    )
    target_link_libraries(avui_backend_ncurses PUBLIC avui_render)
    if(NCURSESW_FOUND)
        target_link_libraries(avui_backend_ncurses PRIVATE PkgConfig::NCURSESW)
    else()
        target_compile_definitions(avui_backend_ncurses PRIVATE AVUI_NCURSES_UNAVAILABLE=1)
    endif()
    avui_set_warnings(avui_backend_ncurses)
endif()

# The declarative runner contains no private copy of library code and can be
# omitted entirely for embedded builds.
if(AVUI_BUILD_CLI)
    add_executable(avui_cli apps/avui_run.cpp apps/avui_doctor.cpp
        apps/terminal_recovery.cpp
        apps/cli/main.cpp apps/cli/dispatcher.cpp apps/cli/tooling.cpp
        apps/cli/normalize.cpp apps/cli/inspection.cpp
        src/cli/recording_adapter.cpp src/cli/reload_command.cpp
        src/cli/migrate_command.cpp)
    add_executable(avui-run ALIAS avui_cli)
    add_executable(AVUI::cli ALIAS avui_cli)
    set_target_properties(avui_cli PROPERTIES
        EXPORT_NAME cli
        OUTPUT_NAME avui-run)
    target_include_directories(avui_cli PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/apps)
    # Out-of-tree/dev builds resolve the repository i18n catalog through the
    # source root (installed builds embed it); without this the CLI prints
    # message-id sentinels when run from the build directory.
    target_compile_definitions(avui_cli PRIVATE
        AVUI_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/..")
    if(TARGET avui_terminal)
        target_link_libraries(avui_cli PRIVATE avui_config avui_terminal)
        target_compile_definitions(avui_cli PRIVATE AVUI_RUN_HAS_ANSI_VT=1)
    else()
        target_link_libraries(avui_cli PRIVATE avui_config)
        target_compile_definitions(avui_cli PRIVATE AVUI_RUN_HAS_ANSI_VT=0)
    endif()
    avui_set_warnings(avui_cli)
    if(UNIX AND TARGET avui_terminal)
        add_executable(avui_host apps/avui_host.cpp)
        set_target_properties(avui_host PROPERTIES OUTPUT_NAME avui-host)
        target_include_directories(avui_host PRIVATE backends/ansi_vt/src)
        target_link_libraries(avui_host PRIVATE avui_config avui_terminal)
        avui_set_warnings(avui_host)
    endif()
endif()

if(AVUI_BUILD_TESTS AND AVUI_BUILD_CLI AND TARGET avui_terminal)
    add_executable(avui-run-core-only
        apps/avui_run.cpp apps/avui_doctor.cpp apps/terminal_recovery.cpp
        apps/cli/main.cpp apps/cli/dispatcher.cpp apps/cli/tooling.cpp
        apps/cli/normalize.cpp apps/cli/inspection.cpp
        src/cli/recording_adapter.cpp src/cli/reload_command.cpp
        src/cli/migrate_command.cpp)
    target_include_directories(avui-run-core-only PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/apps)
    target_link_libraries(avui-run-core-only PRIVATE avui_config)
    target_compile_definitions(avui-run-core-only
        PRIVATE AVUI_RUN_HAS_ANSI_VT=0)
    avui_set_warnings(avui-run-core-only)
endif()

target_link_libraries(avui_core PUBLIC nlohmann_json::nlohmann_json)
if(AVUI_UNICODE STREQUAL "icu")
    target_compile_definitions(avui_core PRIVATE AVUI_UNICODE_ICU=1)
    target_link_libraries(avui_core PRIVATE ICU::uc)
endif()

# --- avui_adapters: MCP/AHP control adapters over the neutral host seam ---
# Independently removable (spec 10/11, B04): minimal core builds contain no
# adapter code; enabling is explicit and defaults OFF.
if(AVUI_BUILD_ADAPTERS)
    add_library(avui_adapters ${AVUI_LIBRARY_KIND}
        src/control/adapter_host.cpp
        src/mcp/protocol.cpp
        src/mcp/projection.cpp
        src/mcp/server.cpp
        src/mcp/client.cpp
        src/mcp/transport.cpp
        src/ahp/version.cpp
        src/ahp/reducer.cpp
        src/ahp/channel.cpp
        src/ahp/host.cpp
        src/ahp/client.cpp
        src/ahp/transport.cpp
    )
    add_library(avui::adapters ALIAS avui_adapters)
    add_library(AVUI::adapters ALIAS avui_adapters)
    set_target_properties(avui_adapters PROPERTIES EXPORT_NAME adapters)
    target_include_directories(avui_adapters
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
            $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
    )
    target_link_libraries(avui_adapters PUBLIC avui_core)
    avui_set_warnings(avui_adapters)
endif()

# --- Small, compiled consumer examples for the public C++ library API ---
if(AVUI_BUILD_EXAMPLES)
    add_executable(avui-example-headless
        ../examples/cpp/headless_backend.cpp)
    target_link_libraries(avui-example-headless PRIVATE avui_core)
    avui_set_warnings(avui-example-headless)

    if(TARGET avui_config)
        add_executable(avui-example-declarative-host
            ../examples/cpp/declarative_host.cpp)
        target_link_libraries(avui-example-declarative-host PRIVATE avui_config)
        avui_set_warnings(avui-example-declarative-host)
    endif()

    add_executable(avui-example-theme-parade
        ../examples/cpp/theme_parade.cpp)
    target_link_libraries(avui-example-theme-parade PRIVATE avui_core)
    target_compile_definitions(avui-example-theme-parade PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-theme-parade)

    add_executable(avui-example-color-roundtrip
        ../examples/cpp/color_roundtrip.cpp)
    target_link_libraries(avui-example-color-roundtrip PRIVATE
        avui_testing avui_core)
    target_compile_definitions(avui-example-color-roundtrip PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-color-roundtrip)

    add_executable(avui-example-boot-cinematic
        ../examples/cpp/boot_cinematic.cpp)
    target_link_libraries(avui-example-boot-cinematic PRIVATE avui_core)
    target_compile_definitions(avui-example-boot-cinematic PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-boot-cinematic)

    add_executable(avui-example-focus-timer
        ../examples/cpp/focus_timer.cpp)
    target_link_libraries(avui-example-focus-timer PRIVATE avui_core)
    target_compile_definitions(avui-example-focus-timer PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-focus-timer)

    add_executable(avui-example-kanban-deck
        ../examples/cpp/kanban_deck.cpp)
    target_link_libraries(avui-example-kanban-deck PRIVATE avui_core)
    target_compile_definitions(avui-example-kanban-deck PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-kanban-deck)

    add_executable(avui-example-million-rows
        ../examples/cpp/million_rows.cpp)
    target_link_libraries(avui-example-million-rows PRIVATE avui_core)
    target_compile_definitions(avui-example-million-rows PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-million-rows)

    add_executable(avui-example-worker-forge
        ../examples/cpp/worker_forge.cpp)
    target_link_libraries(avui-example-worker-forge PRIVATE avui_core)
    target_compile_definitions(avui-example-worker-forge PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-worker-forge)

    add_executable(avui-example-harness-theater
        ../examples/cpp/harness_theater.cpp)
    target_link_libraries(avui-example-harness-theater PRIVATE
        avui_testing avui_core)
    target_compile_definitions(avui-example-harness-theater PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-harness-theater)

    add_executable(avui-example-terminal-probe
        ../examples/cpp/terminal_probe.cpp)
    target_link_libraries(avui-example-terminal-probe PRIVATE avui_core)
    target_compile_definitions(avui-example-terminal-probe PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-terminal-probe)

    add_executable(avui-example-i18n-hello
        ../examples/cpp/i18n_hello.cpp)
    target_link_libraries(avui-example-i18n-hello PRIVATE avui_core)
    target_compile_definitions(avui-example-i18n-hello PRIVATE
        AVUI_EXAMPLES_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../examples/fixtures")
    avui_set_warnings(avui-example-i18n-hello)
endif()

# --- avui_testing: the deterministic test harness (AVUI-TEST-041/042) ---
# The public C++ mirror of Python's avui.testing: HeadlessHarness over the
# same runtime composition a real application uses, the VtScreen VT
# projection, the golden assertions, and the virtual clock/observe drivers.
add_library(avui_testing ${AVUI_LIBRARY_KIND}
    src/testing/harness.cpp
    src/testing/golden.cpp
    src/testing/vt_screen.cpp
    src/testing/clock.cpp
    src/testing/observe.cpp
)
add_library(avui::testing ALIAS avui_testing)
add_library(AVUI::testing ALIAS avui_testing)
set_target_properties(avui_testing PROPERTIES EXPORT_NAME testing)
target_include_directories(avui_testing
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
)
target_link_libraries(avui_testing PUBLIC avui_core)
avui_set_warnings(avui_testing)

# --- installable CMake and pkg-config package ---
if(AVUI_INSTALL)
    set(AVUI_INSTALL_CMAKEDIR
        "${CMAKE_INSTALL_LIBDIR}/cmake/AVUI"
        CACHE STRING "Install directory for AVUI CMake package files")

    install(TARGETS avui_core
        EXPORT AVUITargets
        ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
        INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    install(TARGETS avui_render EXPORT AVUITargets)
    install(TARGETS avui_c
        EXPORT AVUITargets
        ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
        INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    if(TARGET avui_backend_ncurses)
        install(TARGETS avui_backend_ncurses
            EXPORT AVUITargets
            ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
            INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
        install(DIRECTORY backends/ncurses/include/avui
            DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    endif()
    if(TARGET avui_adapters)
        install(TARGETS avui_adapters
            EXPORT AVUITargets
            ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
            INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    endif()
    if(TARGET avui_config)
        install(TARGETS avui_config
            EXPORT AVUITargets
            ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
            INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    endif()
    install(TARGETS avui_testing
        EXPORT AVUITargets
        ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
        RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
        INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    if(TARGET avui_terminal)
        install(TARGETS avui_terminal
            EXPORT AVUITargets
            ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
            RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
            INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    endif()
    if(TARGET avui_host)
        install(TARGETS avui_host RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
    endif()
    if(TARGET avui_cli)
        install(TARGETS avui_cli
            EXPORT AVUITargets
            RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
    endif()

    install(FILES "${CMAKE_CURRENT_SOURCE_DIR}/../LICENSE"
        DESTINATION "${CMAKE_INSTALL_DATADIR}/licenses/avui")
    install(DIRECTORY include/avui
        DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}"
        PATTERN "config" EXCLUDE)
    if(TARGET avui_config)
        install(DIRECTORY include/avui/config
            DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/avui")
    endif()
    if(TARGET avui_terminal)
        install(DIRECTORY backends/ansi_vt/include/avui
            DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    endif()

    set(AVUI_CONFIG_BUILT FALSE)
    if(TARGET avui_config)
        set(AVUI_CONFIG_BUILT TRUE)
    endif()
    set(AVUI_CONFIG_HAS_CURSES FALSE)
    set(AVUI_PC_TERMINFO_REQUIRES "")
    if(TARGET avui_terminal AND CURSES_FOUND)
        set(AVUI_CONFIG_HAS_CURSES TRUE)
        set(AVUI_PC_TERMINFO_REQUIRES "Requires.private: ncurses")
    endif()
    configure_package_config_file(
        cmake/AVUIConfig.cmake.in
        "${CMAKE_CURRENT_BINARY_DIR}/AVUIConfig.cmake"
        INSTALL_DESTINATION "${AVUI_INSTALL_CMAKEDIR}")
    write_basic_package_version_file(
        "${CMAKE_CURRENT_BINARY_DIR}/AVUIConfigVersion.cmake"
        VERSION "${PROJECT_VERSION}"
        COMPATIBILITY SameMajorVersion)
    install(FILES
        "${CMAKE_CURRENT_BINARY_DIR}/AVUIConfig.cmake"
        "${CMAKE_CURRENT_BINARY_DIR}/AVUIConfigVersion.cmake"
        DESTINATION "${AVUI_INSTALL_CMAKEDIR}")
    install(EXPORT AVUITargets
        FILE AVUITargets.cmake
        NAMESPACE AVUI::
        DESTINATION "${AVUI_INSTALL_CMAKEDIR}")

    set(AVUI_PC_VERSION "${PROJECT_VERSION}")
    set(AVUI_PC_LIBDIR "${CMAKE_INSTALL_LIBDIR}")
    foreach(component IN ITEMS core render)
        configure_file(
            "cmake/pkgconfig/avui-${component}.pc.in"
            "${CMAKE_CURRENT_BINARY_DIR}/avui-${component}.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-${component}.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endforeach()
    configure_file(
        cmake/pkgconfig/avui-c.pc.in
        "${CMAKE_CURRENT_BINARY_DIR}/avui-c.pc"
        @ONLY)
    install(FILES
        "${CMAKE_CURRENT_BINARY_DIR}/avui-c.pc"
        DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    if(TARGET avui_adapters)
        configure_file(
            cmake/pkgconfig/avui-adapters.pc.in
            "${CMAKE_CURRENT_BINARY_DIR}/avui-adapters.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-adapters.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endif()
    if(TARGET avui_config)
        configure_file(
            cmake/pkgconfig/avui-config.pc.in
            "${CMAKE_CURRENT_BINARY_DIR}/avui-config.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-config.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endif()
    if(TARGET avui_testing)
        configure_file(
            cmake/pkgconfig/avui-testing.pc.in
            "${CMAKE_CURRENT_BINARY_DIR}/avui-testing.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-testing.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endif()
    if(TARGET avui_terminal)
        configure_file(
            cmake/pkgconfig/avui-terminal.pc.in
            "${CMAKE_CURRENT_BINARY_DIR}/avui-terminal.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-terminal.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endif()
    if(TARGET avui_cli)
        configure_file(
            cmake/pkgconfig/avui-cli.pc.in
            "${CMAKE_CURRENT_BINARY_DIR}/avui-cli.pc"
            @ONLY)
        install(FILES
            "${CMAKE_CURRENT_BINARY_DIR}/avui-cli.pc"
            DESTINATION "${CMAKE_INSTALL_LIBDIR}/pkgconfig")
    endif()
endif()

# --- tests ---
if(AVUI_BUILD_TESTS)
    include(CTest)
    include(FetchContent)
    find_package(GTest 1.14 QUIET)
    if(NOT GTest_FOUND)
        FetchContent_Declare(
            googletest
            GIT_REPOSITORY https://github.com/google/googletest.git
            GIT_TAG v1.14.0
        )
        set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
        FetchContent_MakeAvailable(googletest)
    endif()
    enable_testing()
    add_subdirectory(tests)
    if(AVUI_BUILD_EXAMPLES)
        add_test(NAME example_cpp_headless COMMAND avui-example-headless)
        add_test(NAME example_cpp_declarative_host
                 COMMAND avui-example-declarative-host)
        add_test(NAME example_cpp_theme_parade COMMAND avui-example-theme-parade)
        add_test(NAME example_cpp_color_roundtrip
                 COMMAND avui-example-color-roundtrip)
        add_test(NAME example_cpp_boot_cinematic
                 COMMAND avui-example-boot-cinematic)
        add_test(NAME example_cpp_focus_timer
                 COMMAND avui-example-focus-timer)
        add_test(NAME example_cpp_kanban_deck
                 COMMAND avui-example-kanban-deck)
        add_test(NAME example_cpp_million_rows
                 COMMAND avui-example-million-rows)
        add_test(NAME example_cpp_worker_forge
                 COMMAND avui-example-worker-forge)
        add_test(NAME example_cpp_harness_theater
                 COMMAND avui-example-harness-theater)
        add_test(NAME example_cpp_terminal_probe
                 COMMAND avui-example-terminal-probe)
        add_test(NAME example_cpp_i18n_hello
                 COMMAND avui-example-i18n-hello)
        if(TARGET avui-run)
            foreach(example_name IN ITEMS
                    process_monitor
                    disk_usage
                    git_activity
                    environment_browser
                    user_accounts
                    live_stream
                    morning_briefing)
                add_test(
                    NAME example_declarative_${example_name}
                    COMMAND avui-run
                        explain-layout
                        "${CMAKE_CURRENT_SOURCE_DIR}/../examples/declarative/${example_name}.yaml"
                        --format json)
            endforeach()
        endif()
    endif()
    if(AVUI_INSTALL)
        # The installed AVUI config find_dependency()s nlohmann_json and
        # yaml-cpp; forward the resolved package directories so the consumer
        # configures against the same dependency instances (vcpkg builds
        # keep them outside any default search path).
        add_test(
            NAME package_cpp_install_consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DAVUI_BUILD_DIR=${CMAKE_BINARY_DIR}"
                "-DAVUI_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/tests/package/consumer"
                "-DAVUI_PACKAGE_SCRATCH=${CMAKE_CURRENT_BINARY_DIR}/package-consumer"
                "-DAVUI_INSTALL_CONFIG=$<CONFIG>"
                "-Dnlohmann_json_DIR=${nlohmann_json_DIR}"
                "-Dyaml-cpp_DIR=${yaml-cpp_DIR}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/package/test_install_package.cmake")
    endif()
endif()
