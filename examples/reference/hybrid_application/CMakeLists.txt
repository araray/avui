# Hybrid application reference application — C++ consumer of the installed
# AVUI C++ package. The shell document (shell.yaml) is loaded relative to
# the example directory by default; pass an explicit directory to run from
# elsewhere. Build with:
#   cmake -S examples/reference/hybrid_application \
#         -B build-hybrid -DCMAKE_PREFIX_PATH=<installed-avui-prefix>
#   cmake --build build-hybrid
#   ./build-hybrid/hybrid_application examples/reference/hybrid_application
cmake_minimum_required(VERSION 3.20)
project(avui-example-hybrid LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI CONFIG REQUIRED COMPONENTS core config)

add_executable(hybrid_application hybrid_application.cpp)
target_link_libraries(hybrid_application PRIVATE AVUI::core AVUI::config)
