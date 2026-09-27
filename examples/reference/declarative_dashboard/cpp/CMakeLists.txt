# AVUI reference application — Declarative dashboard (C++ harness).
#
# The application itself is ../dashboard.yaml (avui.app/v1, zero code);
# the native runner command is `avui-run run <dashboard.yaml>`. This
# harness drives the same document through the public library host on a
# VirtualClock for a deterministic tour + recording, which the
# interactive runners cannot provide headlessly.
#
# Standalone consumer project against the installed AVUI CMake package
# (AVUI::core + AVUI::config). Configure with:
#
#   cmake -S examples/reference/declarative_dashboard/cpp -B build-r1/ref-declarative \
#         -DCMAKE_BUILD_TYPE=Debug \
#         -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
#
# The integrator may later register the same target inside the superbuild;
# this file keeps the leaf branch free of shared CMakeLists edits.
cmake_minimum_required(VERSION 3.20)
project(avui-reference-declarative-dashboard LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI 0.0.0 CONFIG REQUIRED COMPONENTS core config)

add_executable(record_tour record_tour.cpp)
target_link_libraries(record_tour PRIVATE AVUI::core AVUI::config)

enable_testing()
add_test(
    NAME reference_declarative_tour
    COMMAND record_tour ${CMAKE_CURRENT_SOURCE_DIR}/../dashboard.yaml --format json)
add_test(
    NAME reference_declarative_fixture
    COMMAND record_tour ${CMAKE_CURRENT_SOURCE_DIR}/../dashboard.yaml --check ${CMAKE_CURRENT_SOURCE_DIR}/../fixtures/declarative-tour-stages.json)
