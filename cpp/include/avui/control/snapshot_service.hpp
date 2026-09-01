// Guarded control-plane snapshot capture and live restore.
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/persistence/snapshot.hpp>

namespace avui {
class Queue;
class ThreadExecutor;
namespace persistence {
class SnapshotStore;
}
} // namespace avui

namespace avui::control {

struct SnapshotReference {
  std::string snapshot_address;

  void validate() const;
  nlohmann::json to_json() const;
};

struct SnapshotRestoreResult {
  std::string snapshot_address;
  std::uint64_t generation = 0;

  void validate() const;
  nlohmann::json to_json() const;
};

struct SnapshotOperationResult {
  std::string status;
  std::string correlation_id;
  std::optional<nlohmann::json> result;
  std::optional<std::string> diagnostic;

  void validate() const;
};

struct SnapshotStart {
  std::string correlation_id;
  std::optional<SnapshotOperationResult> terminal;

  void validate() const;
};

struct SnapshotControlHooks {
  using Capture =
      std::function<persistence::SnapshotEnvelope(std::string_view)>;
  using Address =
      std::function<std::string(const persistence::SnapshotEnvelope &)>;
  using Remember = std::function<void(const persistence::SnapshotEnvelope &,
                                      std::string_view)>;
  using Resolve = std::function<std::optional<persistence::SnapshotEnvelope>(
      std::string_view, std::string_view)>;
  using Restore = std::function<SnapshotRestoreResult(
      std::string_view, std::string_view,
      const persistence::SnapshotEnvelope &)>;

  Capture capture;
  Address address;
  Remember remember;
  Resolve resolve;
  Restore restore;
};

class SnapshotControlService final {
public:
  using Completion = std::function<void(SnapshotOperationResult)>;

  struct SharedState;

  SnapshotControlService(Queue &queue, persistence::SnapshotStore *store,
                         SnapshotControlHooks hooks,
                         std::shared_ptr<ThreadExecutor> executor = nullptr);
  ~SnapshotControlService();

  SnapshotControlService(const SnapshotControlService &) = delete;
  SnapshotControlService &operator=(const SnapshotControlService &) = delete;

  SnapshotStart capture(std::string target, std::string correlation_id,
                        Completion completion);
  SnapshotStart restore(std::string target, std::string snapshot_address,
                        std::string correlation_id, Completion completion);
  bool cancel(std::string_view correlation_id, std::string reason = {});
  void close() noexcept;

private:
  std::shared_ptr<SharedState> state_;
  std::shared_ptr<ThreadExecutor> executor_;
  bool owns_executor_ = false;
};

} // namespace avui::control
