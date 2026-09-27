# Admin console reference application — C++ consumer of the installed AVUI
# package. Build from the repository root (or anywhere) with the prefix of an
# installed AVUI C++ package:
#   cmake -S examples/reference/admin_console -B build-admin-console \
#         -DCMAKE_PREFIX_PATH=<prefix>
#   cmake --build build-admin-console
#   ./build-admin-console/admin_console
cmake_minimum_required(VERSION 3.20)
project(avui-example-admin-console LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI CONFIG REQUIRED COMPONENTS core)

add_executable(admin_console admin_console.cpp)
target_link_libraries(admin_console PRIVATE AVUI::core)
