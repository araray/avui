# AVUI/C++ tests — GoogleTest, ctest-registered.

add_executable(avui_tests
    test_geometry.cpp
    test_address.cpp
    test_queue.cpp
    test_scope.cpp
    test_scheduler.cpp
    test_application.cpp
    test_render_style.cpp
    test_render_cell_canvas.cpp
    test_render_display_list.cpp
    test_render_damage.cpp
    test_render_diff.cpp
)
target_link_libraries(avui_tests PRIVATE avui_core GTest::gtest_main)
avui_set_warnings(avui_tests)

if(AVUI_ENABLE_CONFY)
    target_sources(avui_tests PRIVATE test_confy_smoke.cpp)
endif()

include(GoogleTest)
gtest_discover_tests(avui_tests)

# Optional MCP adapter link smoke test (D-27: independently removable).
if(AVUI_ENABLE_MCP)
    add_executable(avui_mcp_smoke test_cmcp_smoke.cpp)
    target_link_libraries(avui_mcp_smoke PRIVATE avui_mcp GTest::gtest_main)
    avui_set_warnings(avui_mcp_smoke)
    gtest_discover_tests(avui_mcp_smoke)
endif()
