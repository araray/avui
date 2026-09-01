cmake_minimum_required(VERSION 3.20)
project(avui-installed-consumer LANGUAGES CXX)

find_package(AVUI CONFIG REQUIRED COMPONENTS core render config)

foreach(required_target IN ITEMS AVUI::core AVUI::render AVUI::config)
    if(NOT TARGET "${required_target}")
        message(FATAL_ERROR "Installed AVUI package omitted ${required_target}")
    endif()
endforeach()

add_executable(avui-installed-consumer main.cpp)
target_compile_features(avui-installed-consumer PRIVATE cxx_std_17)
target_link_libraries(avui-installed-consumer
    PRIVATE AVUI::core AVUI::render AVUI::config)
