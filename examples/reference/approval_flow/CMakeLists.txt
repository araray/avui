# Approval flow reference application — C++ consumer of the built AVUI
# package. Build from the repository root with the AVUI build tree:
#   cmake -S examples/reference/approval_flow -B build-approval-flow \
#         -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-build>/cpp
#   cmake --build build-approval-flow -j4
#   ./build-approval-flow/approval_flow
# (An installed package works the same way via CMAKE_PREFIX_PATH.)
cmake_minimum_required(VERSION 3.20)
project(avui-example-approval-flow LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI CONFIG REQUIRED COMPONENTS core)

add_executable(approval_flow approval_flow.cpp)
target_link_libraries(approval_flow PRIVATE AVUI::core)
