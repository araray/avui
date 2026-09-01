// Durable atomic snapshot storage, locking, and save coalescing.
// AVUI-SER-009…013/027.
#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/persistence/snapshot.hpp>

namespace avui::persistence {

inline constexpr std::uint64_t kDefaultWriteIntervalMs = 5'000;
inline constexpr std::uint64_t kMinimumWriteIntervalMs = 1'000;
inline constexpr std::size_t kMinimumMaxSnapshotBytes = 1'024;

enum class StoragePlatform : std::uint8_t { Xdg, Macos, Windows };
enum class MultiInstancePolicy : std::uint8_t { Disable, PerInstance };

struct StorageEnvironment {
  std::filesystem::path home;
  std::optional<std::filesystem::path> xdg_state_home;
  std::optional<std::filesystem::path> local_app_data;
};

struct SnapshotPaths {
  std::filesystem::path directory;
  std::filesystem::path primary;
  std::filesystem::path backup;
  std::filesystem::path lock;

  SnapshotPaths for_instance(std::string_view app,
                             std::string_view instance_id) const;
};

SnapshotPaths resolve_snapshot_paths(
    std::string_view app,
    std::optional<std::filesystem::path> state_path = std::nullopt);
SnapshotPaths resolve_snapshot_paths(
    std::string_view app, StoragePlatform platform,
    const StorageEnvironment &environment,
    std::optional<std::filesystem::path> state_path = std::nullopt);

enum class StorageDiagnosticCode : std::uint8_t {
  PersistenceDisabled,
  LockContended,
  PerInstance,
  Oversize,
  InvalidSnapshot,
  IoError,
  PrimaryInvalid,
  BackupFallback,
  BackupInvalid,
  PermissionGap,
};

const char *to_string(StorageDiagnosticCode code) noexcept;

struct StorageDiagnostic {
  StorageDiagnosticCode code = StorageDiagnosticCode::IoError;
  std::string message;
  std::optional<std::filesystem::path> path;
};

enum class WriteStatus : std::uint8_t { Written, Oversize, Disabled, Failed };

struct WriteResult {
  WriteStatus status = WriteStatus::Failed;
  std::size_t serialized_size = 0;
  std::vector<StorageDiagnostic> diagnostics;

  bool written() const noexcept { return status == WriteStatus::Written; }
};

enum class LoadSource : std::uint8_t { None, Primary, Backup };

struct LoadResult {
  std::optional<SnapshotEnvelope> snapshot;
  LoadSource source = LoadSource::None;
  std::vector<StorageDiagnostic> diagnostics;
};

enum class StorageFaultStep : std::uint8_t {
  BackupTempSynced,
  BeforeBackupReplace,
  PrimaryTempSynced,
  BeforePrimaryReplace,
};

using StorageFaultInjector = std::function<void(StorageFaultStep)>;

struct SnapshotStorageConfig {
  std::string app;
  std::string instance_id;
  std::optional<std::filesystem::path> state_path;
  MultiInstancePolicy multi_instance = MultiInstancePolicy::Disable;
  std::size_t max_size_bytes = kDefaultMaxSnapshotBytes;
  StorageFaultInjector fault_injector;
};

class SnapshotStore final {
public:
  explicit SnapshotStore(SnapshotStorageConfig config,
                         std::optional<SnapshotPaths> paths = std::nullopt);
  ~SnapshotStore();

  SnapshotStore(const SnapshotStore &) = delete;
  SnapshotStore &operator=(const SnapshotStore &) = delete;
  SnapshotStore(SnapshotStore &&) noexcept;
  SnapshotStore &operator=(SnapshotStore &&) noexcept;

  const SnapshotPaths &paths() const noexcept;
  bool active() const noexcept;
  bool shared() const noexcept;
  const std::vector<StorageDiagnostic> &diagnostics() const noexcept;

  LoadResult load() const;
  WriteResult write(const SnapshotEnvelope &snapshot);
  void close() noexcept;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

using SnapshotWriteCallback =
    std::function<WriteResult(const SnapshotEnvelope &)>;

class SnapshotSaveCoalescer final {
public:
  explicit SnapshotSaveCoalescer(
      SnapshotWriteCallback callback,
      std::uint64_t interval_ms = kDefaultWriteIntervalMs);

  bool pending() const noexcept { return pending_.has_value(); }
  std::optional<std::uint64_t> due_ms() const noexcept { return due_ms_; }
  std::uint64_t attempts() const noexcept { return attempts_; }

  void notify(const SnapshotEnvelope &snapshot, std::uint64_t now_ms);
  std::optional<WriteResult> poll(std::uint64_t now_ms);
  std::optional<WriteResult>
  flush_clean_exit(std::uint64_t now_ms,
                   std::optional<SnapshotEnvelope> snapshot = std::nullopt);

private:
  void observe_time(std::uint64_t now_ms);

  SnapshotWriteCallback callback_;
  std::uint64_t interval_ms_ = kDefaultWriteIntervalMs;
  std::optional<SnapshotEnvelope> pending_;
  std::optional<std::uint64_t> due_ms_;
  std::uint64_t last_now_ms_ = 0;
  std::uint64_t attempts_ = 0;
};

} // namespace avui::persistence
