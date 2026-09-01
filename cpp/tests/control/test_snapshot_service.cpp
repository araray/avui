// Worker-backed snapshot control and cooperative cancellation.
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <system_error>
#include <thread>
#include <vector>

#include <avui/control/snapshot_service.hpp>
#include <avui/persistence/storage.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/queue.hpp>

namespace {

class TempTree final {
public:
  TempTree() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      const std::filesystem::path candidate =
          std::filesystem::temp_directory_path() /
          ("avui-snapshot-control-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        root_ = candidate;
        return;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create snapshot-control test directory", candidate, error);
      }
    }
  }

  ~TempTree() {
    std::error_code ignored;
    std::filesystem::remove_all(root_, ignored);
  }

  const std::filesystem::path &root() const noexcept { return root_; }

private:
  std::filesystem::path root_;
};

avui::persistence::SnapshotEnvelope snapshot() {
  avui::persistence::SnapshotEnvelope value;
  value.snapshot_id = "snap-cancelled";
  value.app = "demo";
  value.created_ms = 1;
  value.app_version = "1.0.0";
  value.sections.emplace(
      "widgets", avui::persistence::SnapshotSection{"avui.widgets/v1", 1, {}});
  return value;
}

TEST(SnapshotControlService, CancelsQueuedCaptureBeforePersistenceWrite) {
  TempTree temporary;
  avui::persistence::SnapshotStorageConfig config;
  config.app = "demo";
  config.instance_id = "snapshot-control-test";
  config.state_path = temporary.root() / "state.json";
  avui::persistence::SnapshotStore store(std::move(config));
  ASSERT_TRUE(store.active());

  auto executor = std::make_shared<avui::ThreadExecutor>(1, 4);
  std::mutex mutex;
  std::condition_variable condition;
  bool release = false;
  std::atomic_bool held{false};
  ASSERT_TRUE(executor->try_submit([&] {
    held.store(true);
    std::unique_lock<std::mutex> lock(mutex);
    condition.wait(lock, [&] { return release; });
  }));
  const auto deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while (!held.load() && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  ASSERT_TRUE(held.load());

  avui::Queue queue;
  avui::control::SnapshotControlHooks hooks;
  hooks.capture = [](std::string_view) { return snapshot(); };
  hooks.address = [](const avui::persistence::SnapshotEnvelope &value) {
    return "avui://app/demo/snapshot/" + value.snapshot_id;
  };
  hooks.remember = [](const avui::persistence::SnapshotEnvelope &,
                      std::string_view) {};
  hooks.resolve = [](std::string_view, std::string_view)
      -> std::optional<avui::persistence::SnapshotEnvelope> {
    return std::nullopt;
  };
  hooks.restore = [](std::string_view, std::string_view,
                     const avui::persistence::SnapshotEnvelope &) {
    return avui::control::SnapshotRestoreResult{
        "avui://app/demo/snapshot/snap-cancelled", 1};
  };
  avui::control::SnapshotControlService service(queue, &store, std::move(hooks),
                                                executor);
  std::vector<avui::control::SnapshotOperationResult> completions;
  const avui::control::SnapshotStart start = service.capture(
      "avui://app/demo", "capture-cancelled",
      [&completions](avui::control::SnapshotOperationResult result) {
        completions.push_back(std::move(result));
      });
  EXPECT_FALSE(start.terminal.has_value());
  EXPECT_TRUE(service.cancel("capture-cancelled", "test cancellation"));
  {
    std::lock_guard<std::mutex> lock(mutex);
    release = true;
  }
  condition.notify_all();
  executor->shutdown();

  ASSERT_EQ(completions.size(), 1u);
  EXPECT_EQ(completions.front().status, "cancelled");
  ASSERT_TRUE(completions.front().diagnostic.has_value());
  EXPECT_EQ(*completions.front().diagnostic, "test cancellation");
  EXPECT_FALSE(std::filesystem::exists(store.paths().primary));
  EXPECT_FALSE(service.cancel("capture-cancelled"));
}

} // namespace
