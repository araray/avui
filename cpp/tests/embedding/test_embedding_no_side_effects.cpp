// Subprocess driver for the load/construction invariant harness
// (AVUI-CPP-016/017). The harness binary runs in a clean process so
// load-time and construction-time side effects cannot hide behind earlier
// test activity. Locate it with the AVUI_NO_SIDE_EFFECT_HELPER environment
// variable (set by the build), or place it next to this test binary.
#include <gtest/gtest.h>

#include <cstdlib>
#include <string>

#if defined(_WIN32)

TEST(EmbeddingNoSideEffects, SubprocessHarness) {
    GTEST_SKIP() << "POSIX subprocess harness";
}

#else

#include <cerrno>
#include <cstring>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vector>

namespace {

std::string helper_path(const char* argv0) {
    const char* from_env = std::getenv("AVUI_NO_SIDE_EFFECT_HELPER");
    if (from_env != nullptr && access(from_env, X_OK) == 0) {
        return from_env;
    }
    // Fall back to a sibling of this test binary.
    std::string path = argv0 != nullptr ? argv0 : "";
    const std::size_t slash = path.find_last_of('/');
    path = slash == std::string::npos ? "no_side_effect_helper"
                                      : path.substr(0, slash + 1) +
                                            "no_side_effect_helper";
    return path;
}

} // namespace

TEST(EmbeddingNoSideEffects, SubprocessHarness) {
    extern char** environ;
    const std::string helper = helper_path(nullptr);
    if (access(helper.c_str(), X_OK) != 0) {
        GTEST_SKIP() << "helper binary not found at " << helper
                     << "; set AVUI_NO_SIDE_EFFECT_HELPER";
    }

    const pid_t child = fork();
    ASSERT_NE(child, -1) << std::strerror(errno);
    if (child == 0) {
        std::vector<char*> argv;
        argv.push_back(const_cast<char*>(helper.c_str()));
        argv.push_back(nullptr);
        execve(helper.c_str(), argv.data(), environ);
        _exit(127);
    }
    int status = 0;
    ASSERT_EQ(waitpid(child, &status, 0), child);
    ASSERT_TRUE(WIFEXITED(status)) << "helper did not exit cleanly";
    EXPECT_EQ(WEXITSTATUS(status), 0) << "no-side-effect invariant violated";
}

#endif
