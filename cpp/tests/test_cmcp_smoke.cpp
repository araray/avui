// cmcp link smoke test (AVUI_ENABLE_MCP=ON only): create and destroy a
// cmcp_runtime.
#include <gtest/gtest.h>

#include <cmcp/cmcp.h>

namespace {

TEST(CmcpSmoke, RuntimeCreateAndDestroy) {
    cmcp_runtime_options options;
    cmcp_runtime_options_init(&options);
    cmcp_runtime* runtime = nullptr;
    cmcp_error* error = nullptr;
    ASSERT_EQ(cmcp_runtime_create(&options, &runtime, &error), CMCP_STATUS_OK)
        << "runtime creation failed";
    ASSERT_NE(runtime, nullptr);
    EXPECT_EQ(cmcp_runtime_destroy(runtime, &error), CMCP_STATUS_OK);
}

} // namespace
