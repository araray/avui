# Diff review reference application — C++ consumer of the built AVUI
# package. Build from the repository root with the AVUI build tree:
#   cmake -S examples/reference/diff_review -B build-diff-review \
#         -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-build>/cpp
#   cmake --build build-diff-review -j4
#   ./build-diff-review/diff_review
# (An installed package works the same way via CMAKE_PREFIX_PATH.)
cmake_minimum_required(VERSION 3.20)
project(avui-example-diff-review LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI CONFIG REQUIRED COMPONENTS core)

add_executable(diff_review diff_review.cpp)
target_link_libraries(diff_review PRIVATE AVUI::core)
