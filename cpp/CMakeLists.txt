# AVUI/C++ — C++17 realization of the AVUI runtime (docs/specs, files 02-04).
cmake_minimum_required(VERSION 3.20)
project(avui-cpp VERSION 0.0.0 LANGUAGES CXX)

# C++17 core floor; C++20/23 only behind feature macros (D-04, AVUI-CPP-001).
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(warnings)

option(AVUI_BUILD_TESTS "Build AVUI/C++ tests" ON)
option(AVUI_BUILD_EXAMPLES "Build AVUI/C++ library examples" ON)
option(AVUI_BUILD_ANSI_VT "Build the direct native ANSI/VT backend" ON)

# The protocol-neutral control contract is now defined by specification file
# 10. Do not expose a link-only target as an AVUI adapter before implementing
# that contract.
if(AVUI_ENABLE_MCP)
    message(FATAL_ERROR
        "AVUI_ENABLE_MCP is unavailable: the AVUI control adapter is not implemented")
endif()
unset(AVUI_ENABLE_MCP CACHE)

if(AVUI_ENABLE_CONFY)
    message(FATAL_ERROR
        "AVUI_ENABLE_CONFY is unavailable: AVUI uses its own canonical configuration pipeline")
endif()
unset(AVUI_ENABLE_CONFY CACHE)

# Safe YAML 1.2 syntax front end for the declarative source model
# (AVUI-CFG-003/005). AVUI performs its own closed-tag/core-schema conversion;
# yaml-cpp is used only for syntax and source marks.
find_package(yaml-cpp 0.7 REQUIRED)
find_package(nlohmann_json 3.11 REQUIRED)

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
file(MAKE_DIRECTORY
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/control")
configure_file(
    src/control/control_artifacts.generated.hpp.in
    "${CMAKE_CURRENT_BINARY_DIR}/generated/avui/control/control_artifacts.generated.hpp"
    @ONLY)

# --- avui_core: no terminal dependency allowed in this target (Table 2.8) ---
add_library(avui_core
    src/core/address.cpp
    src/core/persistence.cpp
    src/control/audit.cpp
    src/control/capability_profile.cpp
  src/control/approval.cpp
  src/control/session.cpp
  src/control/policy.cpp
  src/control/remembered_policy.cpp
    src/control/operation_catalog.cpp
    src/control/envelope.cpp
    src/control/runtime_objects.cpp
    src/control/snapshot_service.cpp
    src/control/dispatcher.cpp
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
    src/runtime/application.cpp
    src/runtime/interrupt.cpp
    src/runtime/session.cpp
    src/runtime/event.cpp
    src/runtime/ipc.cpp
    src/runtime/view.cpp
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
    src/events/node.cpp
    src/events/router.cpp
    src/events/channels.cpp
    src/input/keys.cpp
    src/input/normalizer.cpp
    src/focus/focus_manager.cpp
    src/commands/commands.cpp
    src/commands/keymap.cpp
    src/style/tokens.cpp
    src/style/selector.cpp
    src/style/theme.cpp
    src/style/resolve.cpp
    src/style/engine.cpp
    src/layout/units.cpp
    src/layout/distribute.cpp
    src/layout/overflow.cpp
    src/layout/inspect.cpp
    src/layout/containers.cpp
    src/layout/engine.cpp
    src/text/utf8.cpp
    src/text/grapheme.cpp
    src/text/width.cpp
    src/text/sanitize.cpp
    src/text/styled_sanitize.cpp
    src/secrets/provider.cpp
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
    src/widgets/dialog.cpp
    src/widgets/form_controls.cpp
    src/widgets/choice_surfaces.cpp
    src/widgets/operations_palette.cpp
    src/widgets/model_export.cpp
    src/widgets/progress_bar.cpp
    src/widgets/status_surfaces.cpp
    src/widgets/canvas_widget.cpp
    src/widgets/text_input.cpp
    src/widgets/text_buffer.cpp
    src/widgets/text_view.cpp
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
    src/persistence/audit_storage.cpp
    src/persistence/export.cpp
)
add_library(avui::core ALIAS avui_core)
target_include_directories(avui_core
    PUBLIC  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated"
)
avui_set_warnings(avui_core)
target_link_libraries(avui_core PRIVATE yaml-cpp)
if(WIN32)
    target_link_libraries(avui_core PRIVATE iphlpapi psapi)
endif()
if(APPLE)
    target_link_libraries(avui_core PRIVATE proc)
endif()

# --- Direct ANSI/VT backend: separate terminal-dependent target ---
if(AVUI_BUILD_ANSI_VT AND (UNIX OR WIN32))
    set(AVUI_ANSI_VT_SOURCES
        backends/ansi_vt/src/ansi_vt.cpp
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
    add_library(avui_backend_ansi_vt ${AVUI_ANSI_VT_SOURCES})
    add_library(avui::ansi_vt ALIAS avui_backend_ansi_vt)
    target_include_directories(avui_backend_ansi_vt
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/backends/ansi_vt/include>
        PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/backends/ansi_vt/src
    )
    target_link_libraries(avui_backend_ansi_vt PUBLIC avui_core)
    avui_set_warnings(avui_backend_ansi_vt)

    if(UNIX)
        find_package(Curses QUIET)
        if(CURSES_FOUND)
            target_compile_definitions(avui_backend_ansi_vt
                PRIVATE AVUI_ANSI_VT_HAS_TERMINFO=1)
            target_include_directories(avui_backend_ansi_vt
                PRIVATE ${CURSES_INCLUDE_DIRS})
            target_link_libraries(avui_backend_ansi_vt PRIVATE ${CURSES_LIBRARIES})
        else()
            target_compile_definitions(avui_backend_ansi_vt
                PRIVATE AVUI_ANSI_VT_HAS_TERMINFO=0)
        endif()
    endif()

endif()

# The declarative runner's validation, safe-mode, layout-inspection, doctor,
# and render-once paths are backend-neutral. Only interactive acquisition is
# conditional on the separately removable ANSI/VT target.
add_executable(avui-run apps/avui_run.cpp apps/avui_doctor.cpp)
if(TARGET avui_backend_ansi_vt)
    target_link_libraries(avui-run PRIVATE avui_backend_ansi_vt)
    target_compile_definitions(avui-run PRIVATE AVUI_RUN_HAS_ANSI_VT=1)
else()
    target_link_libraries(avui-run PRIVATE avui_core)
    target_compile_definitions(avui-run PRIVATE AVUI_RUN_HAS_ANSI_VT=0)
endif()
avui_set_warnings(avui-run)

if(AVUI_BUILD_TESTS AND TARGET avui_backend_ansi_vt)
    add_executable(avui-run-core-only
        apps/avui_run.cpp apps/avui_doctor.cpp)
    target_link_libraries(avui-run-core-only PRIVATE avui_core)
    target_compile_definitions(avui-run-core-only
        PRIVATE AVUI_RUN_HAS_ANSI_VT=0)
    avui_set_warnings(avui-run-core-only)
endif()

target_link_libraries(avui_core PUBLIC nlohmann_json::nlohmann_json)

# --- Small, compiled consumer examples for the public C++ library API ---
if(AVUI_BUILD_EXAMPLES)
    add_executable(avui-example-headless
        ../examples/cpp/headless_backend.cpp)
    target_link_libraries(avui-example-headless PRIVATE avui_core)
    avui_set_warnings(avui-example-headless)

    add_executable(avui-example-declarative-host
        ../examples/cpp/declarative_host.cpp)
    target_link_libraries(avui-example-declarative-host PRIVATE avui_core)
    avui_set_warnings(avui-example-declarative-host)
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
        if(TARGET avui-run)
            foreach(example_name IN ITEMS
                    process_monitor
                    disk_usage
                    git_activity
                    environment_browser
                    user_accounts
                    live_stream)
                add_test(
                    NAME example_declarative_${example_name}
                    COMMAND avui-run
                        "${CMAKE_CURRENT_SOURCE_DIR}/../examples/declarative/${example_name}.yaml"
                        --explain-layout
                        --format json)
            endforeach()
        endif()
    endif()
endif()
