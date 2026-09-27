# AVUI reference application — Log viewer (C++ realization).
#
# Standalone consumer project against the installed AVUI CMake package
# (AVUI::core), so the example proves the public/installed API boundary
# instead of reaching into the source tree. Configure with:
#
#   cmake -S examples/reference/log_viewer/cpp -B build-r1/ref-log-viewer \
#         -DCMAKE_BUILD_TYPE=Debug \
#         -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
#
# The integrator may later register the same target inside the superbuild;
# this file keeps the leaf branch free of shared CMakeLists edits.
cmake_minimum_required(VERSION 3.20)
project(avui-reference-log-viewer LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI 0.0.0 CONFIG REQUIRED COMPONENTS core)

add_executable(log_viewer log_viewer.cpp)
target_link_libraries(log_viewer PRIVATE AVUI::core)

# Headless deterministic tours: the scripted scenario is the app's own test.
enable_testing()
add_test(
    NAME reference_log_viewer_tour
    COMMAND log_viewer --format json)
add_test(
    NAME reference_log_viewer_fixture
    COMMAND log_viewer --check ${CMAKE_CURRENT_SOURCE_DIR}/../fixtures/log-viewer-tour-stages.json)
