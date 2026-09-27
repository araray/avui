# Custom widget/plugin reference application — C++ consumer of the
# installed AVUI C++ package. Build with:
#   cmake -S examples/reference/custom_widget_plugin \
#         -B build-custom-widget -DCMAKE_PREFIX_PATH=<installed-avui-prefix>
#   cmake --build build-custom-widget
#   ./build-custom-widget/custom_widget_plugin
cmake_minimum_required(VERSION 3.20)
project(avui-example-custom-widget LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(AVUI CONFIG REQUIRED COMPONENTS core config)

add_executable(custom_widget_plugin custom_widget_plugin.cpp)
target_link_libraries(custom_widget_plugin PRIVATE AVUI::core AVUI::config)
