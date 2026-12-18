#include <gtest/gtest.h>

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <string>
#include <thread>

#include <avui/backend/windows_conpty.hpp>

#include "windows_conpty_state.hpp"

namespace avui::backend::ansi_vt {
namespace {

HostedTerminalSpec valid_spec() {
    HostedTerminalSpec spec;
    spec.argv = {"child", "argument"};
    spec.cwd = "working-directory";
    spec.env = {{"NAME", "value"}};
    spec.initial_size = Size{90, 30};
    spec.max_pending_input_bytes = 16;
    spec.max_pending_output_bytes = 32;
    return spec;
}

TEST(HostedTerminalState, ValidatesClosedBoundedUtf8ProcessContract) {
    EXPECT_NO_THROW(validate_hosted_terminal_spec(valid_spec()));

    HostedTerminalSpec spec = valid_spec();
    spec.argv.clear();
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.argv.front().clear();
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.initial_size = Size{0, 24};
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.initial_size = Size{32768, 24};
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.max_pending_output_bytes = 0;
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.argv.push_back(std::string("bad\0argument", 12));
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.cwd = "\xFF";
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);

    spec = valid_spec();
    spec.env = {{"BAD=NAME", "value"}};
    EXPECT_THROW(validate_hosted_terminal_spec(spec), HostedTerminalError);
}

TEST(HostedTerminalState, InputQueueRejectsAtomicallyAndClosesAfterDrain) {
    HostedTerminalBuffers buffers(5, 16);
    EXPECT_TRUE(buffers.enqueue_input("abc"));
    EXPECT_TRUE(buffers.enqueue_input("de"));
    EXPECT_FALSE(buffers.enqueue_input("f"));
    EXPECT_EQ(buffers.pending_input_bytes(), 5u);
    EXPECT_EQ(buffers.input_bytes_rejected(), 1u);

    buffers.close_input();
    EXPECT_EQ(buffers.wait_take_input(), std::optional<std::string>("abc"));
    EXPECT_EQ(buffers.wait_take_input(), std::optional<std::string>("de"));
    EXPECT_FALSE(buffers.wait_take_input().has_value());
    EXPECT_THROW(buffers.enqueue_input("x"), HostedTerminalError);
}

TEST(HostedTerminalState, OutputIsChunkedWaitableAndEndsOnlyAfterDrain) {
    HostedTerminalBuffers buffers(8, 6);
    EXPECT_FALSE(buffers.wait_for_activity(0));
    EXPECT_EQ(buffers.read_output(4).status,
              HostedTerminalReadStatus::WouldBlock);

    ASSERT_TRUE(buffers.append_output("abcdef"));
    EXPECT_TRUE(buffers.wait_for_activity(0));
    HostedTerminalRead first = buffers.read_output(2);
    EXPECT_EQ(first.status, HostedTerminalReadStatus::Data);
    EXPECT_EQ(first.bytes, "ab");
    EXPECT_EQ(buffers.pending_output_bytes(), 4u);

    ASSERT_TRUE(buffers.append_output("12"));
    HostedTerminalRead rest = buffers.read_output(16);
    EXPECT_EQ(rest.status, HostedTerminalReadStatus::Data);
    EXPECT_EQ(rest.bytes, "cdef12");
    buffers.mark_output_eof();
    EXPECT_EQ(buffers.read_output(1).status,
              HostedTerminalReadStatus::EndOfStream);
    EXPECT_THROW(buffers.read_output(0), HostedTerminalError);
    EXPECT_THROW(buffers.wait_for_activity(-1), HostedTerminalError);
}

TEST(HostedTerminalState, OutputOverflowIsStickyFatalInsteadOfCorruptingVt) {
    HostedTerminalBuffers buffers(8, 4);
    ASSERT_TRUE(buffers.append_output("abcd"));
    EXPECT_FALSE(buffers.append_output("e"));
    EXPECT_TRUE(buffers.wait_for_activity(0));
    const HostedTerminalRead failed = buffers.read_output(8);
    EXPECT_EQ(failed.status, HostedTerminalReadStatus::Failed);
    EXPECT_NE(failed.error.find("4 bytes"), std::string::npos);

    buffers.mark_output_eof();
    EXPECT_EQ(buffers.read_output(8).status, HostedTerminalReadStatus::Failed);
}

TEST(HostedTerminalState, ExplicitIoFailureIsStickyAndSafe) {
    HostedTerminalBuffers buffers(8, 8);
    buffers.mark_output_failure("injected I/O failure");
    EXPECT_TRUE(buffers.wait_for_activity(0));
    const HostedTerminalRead failed = buffers.read_output(8);
    EXPECT_EQ(failed.status, HostedTerminalReadStatus::Failed);
    EXPECT_EQ(failed.error, "injected I/O failure");
}

#ifdef _WIN32

std::string collect_until(HostedTerminalSession& session,
                          std::string_view expected,
                          std::chrono::milliseconds timeout) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    std::string output;
    while (std::chrono::steady_clock::now() < deadline) {
        (void)session.wait_for_activity(50);
        for (;;) {
            HostedTerminalRead read = session.read_output(65536);
            if (read.status == HostedTerminalReadStatus::Data) {
                output += read.bytes;
                if (output.find(expected) != std::string::npos) {
                    return output;
                }
                continue;
            }
            if (read.status == HostedTerminalReadStatus::Failed) {
                ADD_FAILURE() << read.error;
            }
            break;
        }
    }
    return output;
}

std::string collect_to_end(HostedTerminalSession& session,
                           std::chrono::milliseconds timeout) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    std::string output;
    while (std::chrono::steady_clock::now() < deadline) {
        (void)session.wait_for_activity(50);
        for (;;) {
            HostedTerminalRead read = session.read_output(65536);
            if (read.status == HostedTerminalReadStatus::Data) {
                output += read.bytes;
                continue;
            }
            if (read.status == HostedTerminalReadStatus::EndOfStream) {
                return output;
            }
            if (read.status == HostedTerminalReadStatus::Failed) {
                ADD_FAILURE() << read.error;
                return output;
            }
            break;
        }
    }
    return output;
}

TEST(WindowsConptyNative, PreservesDirectArgvAndExplicitEnvironment) {
    HostedTerminalSpec arguments;
    arguments.argv = {AVUI_EXEC_TEST_HELPER, "echo-args-framed", "a b",
                      "quote\"slash\\", ""};
    auto argv_session = make_conpty_hosted_terminal(std::move(arguments));
    const std::string argv_output =
        collect_to_end(*argv_session, std::chrono::seconds(5));
    argv_session->close();
    EXPECT_NE(argv_output.find("3:a b"), std::string::npos);
    EXPECT_NE(argv_output.find("12:quote\"slash\\"), std::string::npos);
    EXPECT_NE(argv_output.find("0:"), std::string::npos);
    ASSERT_TRUE(argv_session->exit_code().has_value());
    EXPECT_EQ(*argv_session->exit_code(), 0u);

    HostedTerminalSpec environment;
    environment.argv = {AVUI_EXEC_TEST_HELPER, "env", "AVUI_CONPTY_VALUE"};
    environment.env_clear = true;
    environment.env = {{"AVUI_CONPTY_VALUE", "exact-value"}};
    auto env_session = make_conpty_hosted_terminal(std::move(environment));
    const std::string env_output =
        collect_to_end(*env_session, std::chrono::seconds(5));
    env_session->close();
    EXPECT_NE(env_output.find("exact-value"), std::string::npos);
    ASSERT_TRUE(env_session->exit_code().has_value());
    EXPECT_EQ(*env_session->exit_code(), 0u);
}

// Covers AVUI-BCK-009: the hosted ConPTY child session carries
// input, output, resize, and exit with bounded I/O.
TEST(WindowsConptyNative, HostsVtChildInputResizeOutputAndExit) {
    HostedTerminalSpec spec;
    spec.argv = {AVUI_EXEC_TEST_HELPER, "conpty-dialog"};
    spec.initial_size = Size{41, 13};
    auto session = make_conpty_hosted_terminal(std::move(spec));

    EXPECT_NE(collect_until(*session, "ready:41x13", std::chrono::seconds(5))
                  .find("ready:41x13"),
              std::string::npos);
    ASSERT_TRUE(session->write_input("hello\r"));
    EXPECT_NE(collect_until(*session, "echo:hello", std::chrono::seconds(5))
                  .find("echo:hello"),
              std::string::npos);

    session->resize(Size{55, 17});
    ASSERT_TRUE(session->write_input("size\r"));
    EXPECT_NE(collect_until(*session, "size:55x17", std::chrono::seconds(5))
                  .find("size:55x17"),
              std::string::npos);

    ASSERT_TRUE(session->write_input("exit\r"));
    session->close_input();
    EXPECT_NE(
        collect_until(*session, "bye", std::chrono::seconds(5)).find("bye"),
        std::string::npos);
    const auto exit_deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (session->running() &&
           std::chrono::steady_clock::now() < exit_deadline) {
        (void)session->wait_for_activity(25);
        const HostedTerminalRead read = session->read_output(65536);
        ASSERT_NE(read.status, HostedTerminalReadStatus::Failed) << read.error;
    }
    EXPECT_FALSE(session->running());
    session->close();
    session->close();
    ASSERT_TRUE(session->exit_code().has_value());
    EXPECT_EQ(*session->exit_code(), 0u);
    EXPECT_FALSE(session->running());
}

TEST(WindowsConptyNative, OutputOverflowTerminatesInsteadOfDroppingVtBytes) {
    HostedTerminalSpec spec;
    spec.argv = {AVUI_EXEC_TEST_HELPER, "output", "1000000"};
    spec.max_pending_output_bytes = 1024;
    auto session = make_conpty_hosted_terminal(std::move(spec));

    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(5);
    HostedTerminalRead failed;
    while (std::chrono::steady_clock::now() < deadline) {
        (void)session->wait_for_activity(50);
        failed = session->read_output(65536);
        if (failed.status == HostedTerminalReadStatus::Failed) {
            break;
        }
    }
    EXPECT_EQ(failed.status, HostedTerminalReadStatus::Failed);
    EXPECT_NE(failed.error.find("1024 bytes"), std::string::npos);
    session->close();
    EXPECT_FALSE(session->running());
    EXPECT_TRUE(session->exit_code().has_value());
}

TEST(WindowsConptyNative, CloseTerminatesTheOwnedChildTree) {
    const std::filesystem::path sentinel =
        std::filesystem::temp_directory_path() /
        ("avui-conpty-tree-" +
         std::to_string(
             std::chrono::steady_clock::now().time_since_epoch().count()));
    std::error_code ignored;
    std::filesystem::remove(sentinel, ignored);

    HostedTerminalSpec spec;
    spec.argv = {AVUI_EXEC_TEST_HELPER, "spawn-sentinel", sentinel.u8string(),
                 "500"};
    auto session = make_conpty_hosted_terminal(std::move(spec));
    EXPECT_TRUE(session->running());
    EXPECT_NE(collect_until(*session, "spawned", std::chrono::seconds(5))
                  .find("spawned"),
              std::string::npos);
    session->close();
    EXPECT_FALSE(session->running());
    EXPECT_TRUE(session->exit_code().has_value());
    std::this_thread::sleep_for(std::chrono::milliseconds(700));
    EXPECT_FALSE(std::filesystem::exists(sentinel));
    std::filesystem::remove(sentinel, ignored);
}

#endif

} // namespace
} // namespace avui::backend::ansi_vt
