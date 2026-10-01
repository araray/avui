foreach(required_variable IN ITEMS
        AVUI_BUILD_DIR AVUI_CONSUMER_SOURCE AVUI_PACKAGE_SCRATCH)
    if(NOT DEFINED ${required_variable} OR "${${required_variable}}" STREQUAL "")
        message(FATAL_ERROR "${required_variable} is required")
    endif()
endforeach()

set(install_prefix "${AVUI_PACKAGE_SCRATCH}/install")
set(consumer_build "${AVUI_PACKAGE_SCRATCH}/build")
file(REMOVE_RECURSE "${AVUI_PACKAGE_SCRATCH}")
file(MAKE_DIRECTORY "${AVUI_PACKAGE_SCRATCH}")

set(install_command
    "${CMAKE_COMMAND}" --install "${AVUI_BUILD_DIR}" --prefix "${install_prefix}")
if(DEFINED AVUI_INSTALL_CONFIG AND NOT "${AVUI_INSTALL_CONFIG}" STREQUAL "")
    list(APPEND install_command --config "${AVUI_INSTALL_CONFIG}")
endif()
execute_process(
    COMMAND ${install_command}
    RESULT_VARIABLE install_result
    OUTPUT_VARIABLE install_output
    ERROR_VARIABLE install_error)
if(NOT install_result EQUAL 0)
    message(FATAL_ERROR
        "AVUI install failed (${install_result})\n${install_output}\n${install_error}")
endif()

# MSVC cannot mix runtime/iterator-debug levels: the consumer must build
# the same configuration that was installed (Debug installs -> Debug
# consumer; single-config generators fall back to the build type).
if(DEFINED AVUI_INSTALL_CONFIG AND NOT "${AVUI_INSTALL_CONFIG}" STREQUAL "")
    set(consumer_config "${AVUI_INSTALL_CONFIG}")
else()
    set(consumer_config "Release")
endif()
set(consumer_args
    "-DCMAKE_PREFIX_PATH=${install_prefix}"
    "-DCMAKE_BUILD_TYPE=${consumer_config}")
# Dependency package directories resolved by the producing build (vcpkg
# keeps them outside default search paths on Windows).
foreach(forwarded IN ITEMS nlohmann_json_DIR yaml-cpp_DIR)
    if(DEFINED ${forwarded} AND NOT "${${forwarded}}" STREQUAL "")
        list(APPEND consumer_args "-D${forwarded}=${${forwarded}}")
    endif()
endforeach()
execute_process(
    COMMAND "${CMAKE_COMMAND}"
        -S "${AVUI_CONSUMER_SOURCE}"
        -B "${consumer_build}"
        ${consumer_args}
    RESULT_VARIABLE configure_result
    OUTPUT_VARIABLE configure_output
    ERROR_VARIABLE configure_error)
if(NOT configure_result EQUAL 0)
    message(FATAL_ERROR
        "Installed AVUI consumer configure failed (${configure_result})\n"
        "${configure_output}\n${configure_error}")
endif()

execute_process(
    COMMAND "${CMAKE_COMMAND}" --build "${consumer_build}"
            --config "${consumer_config}"
    RESULT_VARIABLE build_result
    OUTPUT_VARIABLE build_output
    ERROR_VARIABLE build_error)
if(NOT build_result EQUAL 0)
    message(FATAL_ERROR
        "Installed AVUI consumer build failed (${build_result})\n"
        "${build_output}\n${build_error}")
endif()

set(consumer_executable "${consumer_build}/avui-installed-consumer")
if(WIN32)
    # Multi-config generators put the binary under the built configuration
    # (Debug installs build a Debug consumer; MSVC cannot mix levels).
    set(consumer_executable
        "${consumer_build}/${consumer_config}/avui-installed-consumer.exe")
endif()
# The consumer links the same shared dependencies (vcpkg DLLs) as the
# producing build; on Windows those DLLs are deployed beside the build's
# binaries, so the consumer runs with that directory on PATH.
if(WIN32)
    # yaml-cppd.dll and peers deploy beside the producing build's binaries.
    set(_avui_runtime_dir "${AVUI_BUILD_DIR}/cpp/${consumer_config}")
    if(NOT EXISTS "${_avui_runtime_dir}")
        get_filename_component(_avui_runtime_dir
            "${AVUI_BUILD_DIR}/bin/${consumer_config}" ABSOLUTE)
    endif()
    if(EXISTS "${_avui_runtime_dir}")
        set(ENV{PATH} "${_avui_runtime_dir};$ENV{PATH}")
    endif()
endif()
execute_process(
    COMMAND "${consumer_executable}"
    RESULT_VARIABLE run_result
    OUTPUT_VARIABLE run_output
    ERROR_VARIABLE run_error)
if(NOT run_result EQUAL 0)
    message(FATAL_ERROR
        "Installed AVUI consumer failed (${run_result})\n${run_output}\n${run_error}")
endif()

find_program(PKG_CONFIG_EXECUTABLE pkg-config)
if(PKG_CONFIG_EXECUTABLE)
    set(ENV{PKG_CONFIG_PATH} "${install_prefix}/lib/pkgconfig")
    execute_process(
        COMMAND "${PKG_CONFIG_EXECUTABLE}" --exists
            avui-core avui-render avui-config
        RESULT_VARIABLE pkg_config_result)
    if(NOT pkg_config_result EQUAL 0)
        message(FATAL_ERROR "Installed AVUI pkg-config metadata is incomplete")
    endif()
endif()
