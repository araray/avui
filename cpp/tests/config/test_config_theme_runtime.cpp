// Theme document loading and live-reload acceptance tests — AVUI-CFG-022.
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <avui/config/theme_runtime.hpp>

namespace avui::config::test {
namespace {

class TemporaryThemeFile {
  public:
    TemporaryThemeFile() {
        static std::atomic<std::uint64_t> sequence{0};
        const auto instant =
            std::chrono::steady_clock::now().time_since_epoch().count();
        const auto thread = std::hash<std::thread::id>{}(
            std::this_thread::get_id());
        path_ = std::filesystem::temp_directory_path() /
                ("avui-theme-runtime-" + std::to_string(instant) + "-" +
                 std::to_string(thread) + "-" +
                 std::to_string(++sequence) + ".yaml");
    }

    ~TemporaryThemeFile() {
        std::error_code ignored;
        (void)std::filesystem::remove(path_, ignored);
    }

    void write(const std::string& bytes) const {
        std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(stream.good());
        stream << bytes;
        stream.close();
        ASSERT_TRUE(stream.good());
    }

    const std::filesystem::path& path() const noexcept { return path_; }

  private:
    std::filesystem::path path_;
};

std::string theme_source(std::string name, int color) {
    return "schema: avui.theme/v1\nname: " + name +
           "\nversion: 1.0.0\ndefaults:\n  fg: {n: " +
           std::to_string(color) + "}\n";
}

void wait_for_completion(const std::shared_ptr<ThreadExecutor>& executor,
                         std::uint64_t completed) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(2);
    while (executor->counters().completed < completed &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::yield();
    }
    ASSERT_GE(executor->counters().completed, completed);
}

TEST(ConfigThemeRuntime, LoadsBoundedYamlAndHonorsAsciiOverride) {
    TemporaryThemeFile file;
    file.write(
        "schema: avui.theme/v1\n"
        "name: yaml-night\n"
        "version: 1.2.3\n"
        "glyphs: {requested: light, sets: [ascii, light]}\n");
    tags::TypeRegistry types;
    ThemeLoadOptions options;
    options.force_ascii = true;

    ThemeLoadResult result = load_theme_file(file.path(), types, options);

    ASSERT_TRUE(result.ok());
    EXPECT_EQ(result.theme->name, "yaml-night");
    EXPECT_EQ(result.theme->requested_glyph_set,
              style::GlyphSetKind::Ascii);
    EXPECT_NE(result.source_fingerprint, 0u);
}

TEST(ConfigThemeRuntime,
     InvalidReloadPreservesThemeAndWatcherRecoversWithoutLifecycleFailure) {
    TemporaryThemeFile file;
    file.write(theme_source("first", 1));
    tags::TypeRegistry types;
    ThemeLoadResult initial = load_theme_file(file.path(), types);
    ASSERT_TRUE(initial.ok());

    VirtualClock clock;
    Queue queue;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    std::vector<style::CompiledTheme> applied;
    std::vector<Diagnostic> diagnostics;
    ThemeFileWatcher::Config config;
    config.path = file.path();
    config.executor = executor;
    config.apply = [&applied](style::CompiledTheme theme) {
        applied.push_back(std::move(theme));
    };
    config.diagnostic = [&diagnostics](Diagnostic diagnostic) {
        diagnostics.push_back(std::move(diagnostic));
        if (diagnostics.back().code == "AVC-THEME-STRUCTURE") {
            throw std::runtime_error("hostile diagnostic observer");
        }
    };
    ThemeFileWatcher watcher(scheduler, queue, types, std::move(config));
    watcher.start(initial.source_fingerprint);

    file.write(theme_source("second", 2));
    watcher.poll_now();
    wait_for_completion(executor, 1);
    EXPECT_TRUE(applied.empty()); // worker completion is queue-delivered
    ASSERT_EQ(queue.drain(), 1u);
    ASSERT_EQ(applied.size(), 1u);
    EXPECT_EQ(applied.back().name, "second");

    file.write("schema: not-a-theme\nname: broken\nversion: 1\n");
    watcher.poll_now();
    wait_for_completion(executor, 2);
    ASSERT_EQ(queue.drain(), 1u);
    EXPECT_EQ(applied.size(), 1u); // previous compiled theme remains active
    ASSERT_FALSE(diagnostics.empty());
    EXPECT_EQ(diagnostics.back().code, "AVC-THEME-STRUCTURE");

    file.write(theme_source("recovered", 3));
    watcher.poll_now();
    wait_for_completion(executor, 3);
    ASSERT_EQ(queue.drain(), 1u);
    ASSERT_EQ(applied.size(), 2u);
    EXPECT_EQ(applied.back().name, "recovered");

    const ThemeFileWatcher::Counters counters = watcher.counters();
    EXPECT_EQ(counters.reloads_applied, 2u);
    EXPECT_EQ(counters.reload_failures, 1u);
    watcher.stop();
    EXPECT_FALSE(watcher.running());
}

TEST(ConfigThemeRuntime, UnchangedContentDoesNotReapplyTheme) {
    TemporaryThemeFile file;
    file.write(theme_source("stable", 4));
    tags::TypeRegistry types;
    ThemeLoadResult initial = load_theme_file(file.path(), types);
    ASSERT_TRUE(initial.ok());

    VirtualClock clock;
    Queue queue;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    std::size_t applications = 0;
    ThemeFileWatcher::Config config;
    config.path = file.path();
    config.executor = executor;
    config.apply = [&applications](style::CompiledTheme) { ++applications; };
    ThemeFileWatcher watcher(scheduler, queue, types, std::move(config));
    watcher.start(initial.source_fingerprint);

    watcher.poll_now();
    wait_for_completion(executor, 1);
    ASSERT_EQ(queue.drain(), 1u);
    EXPECT_EQ(applications, 0u);
    EXPECT_EQ(watcher.counters().unchanged, 1u);
}

} // namespace
} // namespace avui::config::test
