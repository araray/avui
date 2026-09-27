# AVUI reference application — System dashboard (C++ realization).
#
# Standalone consumer project against the installed AVUI CMake package
# (AVUI::core), so the example proves the public/installed API boundary
# instead of reaching into the source tree. Configure with:
#
#   cmake -S examples/reference/system_dashboard/cpp -B build-r1/ref-system-dashboard \
#         -DCMAKE_BUILD_TYPE=Debug \
#         -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
#
# The integrator may later register the same target inside the superbuild;
# this file keeps the leaf branch free of shared CMakeLists edits.
cmake_minimum_required(VERSION 3.20)
project(avui-reference-system-dashboard LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI 0.0.0 CONFIG REQUIRED COMPONENTS core)

add_executable(system_dashboard system_dashboard.cpp)
target_link_libraries(system_dashboard PRIVATE AVUI::core)

# Headless deterministic tours: the scripted scenario is the app's own test.
enable_testing()
add_test(
    NAME reference_system_dashboard_tour
    COMMAND system_dashboard --format json)
add_test(
    NAME reference_system_dashboard_fixture
    COMMAND system_dashboard --check ${CMAKE_CURRENT_SOURCE_DIR}/../fixtures/system-dashboard-tour-stages.json)
